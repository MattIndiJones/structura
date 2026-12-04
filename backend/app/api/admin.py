"""Generic administration endpoints — admin-only. Covers the RFQ provider
catalog, the generic read-only+delete data browser (core/admin_registry.py),
and Users/Entities CRUD, all gated by get_current_admin."""
from __future__ import annotations
import bcrypt
from datetime import datetime, date
from typing import Annotated, Literal, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlmodel import Session, select
from ..db.database import get_session
from ..db.models import RfqProvider, RfqProviderContact, RfqOwnership, User, Entity, Counterparty, Underlying
from .auth import get_current_admin, revoke_user_sessions
from ..core.session_security import validate_password
from ..core.reference_data import ReferenceChange, text_value, currency_value, audit_reference, REFERENCE_CURRENCIES
from ..services.legal_identity import active_counterparty
from ..hybrid.config import current_config
from ..core.audit import record_audit_event
from ..core import admin_registry
from ..core.amc_prices import fetch_prices as _fetch_prices, price_status as _price_status, _slug
from ..services.market_data import probe_ticker, search_symbols
from ..services.uat_generation import (
    UatGenerationRequest, delete_batch as delete_uat_batch,
    generate_batch as generate_uat_batch, generator_config,
    list_batches as list_uat_batches, preview_generation,
    configure_uat_workflows,
)
from . import deals as deals_api, products as products_api, rfq as rfq_api

configure_uat_workflows(deals_api, rfq_api, products_api)

router = APIRouter(prefix="/api/admin", tags=["admin"])


def _hash_pw(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


# ── Pydantic schemas ──────────────────────────────────────────────────

class RfqProviderCreate(ReferenceChange):
    label: str
    mode: str = "manual"
    counterparty_id: Optional[int] = None


class RfqProviderUpdate(ReferenceChange):
    label: Optional[str] = None
    mode: Optional[str] = None
    active: Optional[bool] = None
    # Explicitly nullable: sending null unlinks the provider from its
    # counterparty (the update loop below sets whatever was sent, unset
    # fields excluded).
    counterparty_id: Optional[int] = None


class RfqContactCreate(BaseModel):
    name: str
    email: str = ""


class RfqContactUpdate(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    active: Optional[bool] = None


def _contact_row(contact: RfqProviderContact) -> dict:
    return {"id": contact.id, "provider_id": contact.provider_id,
            "name": contact.name, "email": contact.email, "active": contact.active}


# ── Helpers ───────────────────────────────────────────────────────────

def _row(p: RfqProvider, cpty_names: dict | None = None) -> dict:
    return {
        "id": p.id,
        "label": p.label,
        "mode": p.mode,
        "active": p.active,
        # The counterparty a deal booked out of this provider's quote faces —
        # see models.py:RfqProvider.counterparty_id. Name resolved here so the
        # admin screen doesn't have to join two catalogs itself.
        "counterparty_id": p.counterparty_id,
        "counterparty_name": (cpty_names or {}).get(p.counterparty_id),
        "created_at": p.created_at.isoformat(),
        "updated_at": p.updated_at.isoformat(),
    }


def _cpty_names(session: Session) -> dict:
    return {c.id: c.name for c in session.exec(select(Counterparty)).all()}


# ── Deterministic RFQ / booking UAT generator ─────────────────────────

@router.get("/uat-generator/config")
def uat_generator_config(
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    return generator_config(session)


@router.get("/uat-generator/batches")
def uat_generator_batches(
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    return list_uat_batches(session)


@router.post("/uat-generator/preview")
def uat_generator_preview(
    body: UatGenerationRequest,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    return preview_generation(body, session)


@router.post("/uat-generator/batches", status_code=201)
def uat_generator_create(
    body: UatGenerationRequest,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    return generate_uat_batch(body, admin, session)


@router.delete("/uat-generator/batches/{batch_id}")
def uat_generator_delete(
    batch_id: int,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    return delete_uat_batch(batch_id, admin, session)


# ── Endpoints ─────────────────────────────────────────────────────────

@router.get("/rfq-providers")
def list_rfq_providers(
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    providers = session.exec(select(RfqProvider).order_by(RfqProvider.label)).all()
    names = _cpty_names(session)
    return [_row(p, names) for p in providers]


@router.post("/rfq-providers", status_code=201)
def create_rfq_provider(
    body: RfqProviderCreate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    label = body.label.strip()
    if not label:
        raise HTTPException(422, "Le nom du fournisseur est requis")
    if session.exec(select(RfqProvider).where(RfqProvider.label == label)).first():
        raise HTTPException(409, "Ce fournisseur existe déjà ; réactivez son entrée si nécessaire.")
    if body.counterparty_id is not None:
        active_counterparty(session, body.counterparty_id)
    p = RfqProvider(label=label, mode=body.mode, counterparty_id=body.counterparty_id)
    session.add(p)
    session.flush()
    audit_reference(session, admin, "REFERENCE_CREATED", p, None, _row(p), body.reason)
    session.commit()
    session.refresh(p)
    return _row(p, _cpty_names(session))


@router.patch("/rfq-providers/{provider_id}")
def update_rfq_provider(
    provider_id: int,
    body: RfqProviderUpdate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    p = session.get(RfqProvider, provider_id)
    if not p:
        raise HTTPException(404, "Fournisseur introuvable")
    before = _row(p)
    values = body.model_dump(exclude_unset=True, exclude={"reason"})
    if "label" in values:
        values["label"] = text_value(values["label"], "Le nom du fournisseur")
        if session.exec(select(RfqProvider.id).where(RfqProvider.label == values["label"], RfqProvider.id != p.id)).first():
            raise HTTPException(409, "Ce fournisseur existe déjà.")
    if values.get("counterparty_id") is not None:
        active_counterparty(session, values["counterparty_id"])
    if "active" in values and values["active"] is None:
        raise HTTPException(422, "L'état actif doit être renseigné.")
    if "mode" in values:
        values["mode"] = text_value(values["mode"], "Le mode du fournisseur")
    for field, value in values.items():
        setattr(p, field, value)
    p.updated_at = datetime.utcnow()
    session.add(p)
    audit_reference(session, admin, "REFERENCE_UPDATED", p, before, _row(p), body.reason)
    session.commit()
    return _row(p, _cpty_names(session))


@router.delete("/rfq-providers/{provider_id}", status_code=204)
def delete_rfq_provider(
    provider_id: int,
    body: ReferenceChange,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    p = session.get(RfqProvider, provider_id)
    if not p:
        raise HTTPException(404, "Fournisseur introuvable")
    before = _row(p)
    p.active = False
    p.updated_at = datetime.utcnow()
    session.add(p)
    audit_reference(session, admin, "REFERENCE_DEACTIVATED", p, before, _row(p), body.reason)
    session.commit()


@router.get("/rfq-providers/{provider_id}/contacts")
def list_rfq_provider_contacts(
    provider_id: int,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    if not session.get(RfqProvider, provider_id):
        raise HTTPException(404, "Fournisseur introuvable")
    contacts = session.exec(select(RfqProviderContact).where(
        RfqProviderContact.provider_id == provider_id).order_by(RfqProviderContact.name)).all()
    return [_contact_row(c) for c in contacts]


@router.post("/rfq-providers/{provider_id}/contacts", status_code=201)
def create_rfq_provider_contact(
    provider_id: int,
    body: RfqContactCreate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    if not session.get(RfqProvider, provider_id):
        raise HTTPException(404, "Fournisseur introuvable")
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Le nom du contact est requis")
    existing = session.exec(select(RfqProviderContact).where(
        RfqProviderContact.provider_id == provider_id)).all()
    if any(c.name.casefold() == name.casefold() for c in existing):
        raise HTTPException(409, "Ce contact existe déjà pour ce fournisseur")
    contact = RfqProviderContact(provider_id=provider_id, name=name, email=body.email.strip())
    session.add(contact)
    session.commit()
    session.refresh(contact)
    return _contact_row(contact)


@router.patch("/rfq-providers/{provider_id}/contacts/{contact_id}")
def update_rfq_provider_contact(
    provider_id: int,
    contact_id: int,
    body: RfqContactUpdate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    contact = session.get(RfqProviderContact, contact_id)
    if not contact or contact.provider_id != provider_id:
        raise HTTPException(404, "Contact introuvable")
    if body.name is not None:
        contact.name = body.name.strip()
        if not contact.name:
            raise HTTPException(422, "Le nom du contact est requis")
        siblings = session.exec(select(RfqProviderContact).where(
            RfqProviderContact.provider_id == provider_id)).all()
        if any(c.id != contact_id and c.name.casefold() == contact.name.casefold()
               for c in siblings):
            raise HTTPException(409, "Ce contact existe déjà pour ce fournisseur")
    if body.email is not None:
        contact.email = body.email.strip()
    if body.active is not None:
        contact.active = body.active
    session.add(contact)
    session.commit()
    session.refresh(contact)
    return _contact_row(contact)


# ── Counterparties eligible to face a booked deal ─────────────────────

class CounterpartyCreate(ReferenceChange):
    name: str
    country: str = ""
    limit_eur: Optional[float] = None


class CounterpartyUpdate(ReferenceChange):
    name: Optional[str] = None
    country: Optional[str] = None
    active: Optional[bool] = None
    limit_eur: Optional[float] = None


def _validate_reference_limit(value):
    import math
    if value is not None and (not math.isfinite(value) or value < 0):
        raise HTTPException(422, "La limite doit être positive ou nulle et finie.")


def _cpty_row(c: Counterparty) -> dict:
    return {
        "id": c.id,
        "name": c.name,
        "country": c.country,
        "active": c.active,
        "limit_eur": c.limit_eur,
        "created_at": c.created_at.isoformat(),
        "updated_at": c.updated_at.isoformat(),
    }


@router.get("/counterparties")
def list_counterparties(
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    cptys = session.exec(select(Counterparty).order_by(Counterparty.name)).all()
    return [_cpty_row(c) for c in cptys]


@router.post("/counterparties", status_code=201)
def create_counterparty(
    body: CounterpartyCreate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Le nom de la contrepartie est requis")
    if session.exec(select(Counterparty).where(Counterparty.name == name)).first():
        raise HTTPException(400, "Cette contrepartie existe déjà")
    _validate_reference_limit(body.limit_eur)
    c = Counterparty(name=name, country=body.country.strip(), limit_eur=body.limit_eur)
    session.add(c)
    session.flush()
    audit_reference(session, admin, "REFERENCE_CREATED", c, None, _cpty_row(c), body.reason)
    session.commit()
    session.refresh(c)
    return _cpty_row(c)


@router.patch("/counterparties/{cpty_id}")
def update_counterparty(
    cpty_id: int,
    body: CounterpartyUpdate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    c = session.get(Counterparty, cpty_id)
    if not c:
        raise HTTPException(404, "Contrepartie introuvable")
    former_name = c.name
    before = _cpty_row(c)
    values = body.model_dump(exclude_unset=True, exclude={"reason"})
    if "name" in values:
        values["name"] = text_value(values["name"], "Le nom de la contrepartie")
        if session.exec(select(Counterparty.id).where(Counterparty.name == values["name"], Counterparty.id != c.id)).first():
            raise HTTPException(409, "Cette contrepartie existe déjà.")
    if "limit_eur" in values:
        _validate_reference_limit(values["limit_eur"])
    for field in ("active", "country"):
        if field in values and values[field] is None:
            raise HTTPException(422, "Les métadonnées requises ne peuvent pas être nulles.")
    for field, value in values.items():
        setattr(c, field, value)
    c.updated_at = datetime.utcnow()
    session.add(c)

    # Un renommage cassait en silence le rapprochement par nom identique :
    # « BNP Paribas » devenu « BNP Paribas SA » et le fournisseur RFQ du même
    # nom ne résolvait plus rien, découvert au booking suivant. Les
    # fournisseurs qui tenaient par ce nom sont rattachés par id avant que le
    # nom ne change — le lien explicite, lui, survit à tout renommage.
    if c.name != former_name:
        orphans = session.exec(
            select(RfqProvider).where(RfqProvider.label == former_name,
                                       RfqProvider.counterparty_id == None)  # noqa: E711
        ).all()
        for p in orphans:
            provider_before = _row(p)
            p.counterparty_id = c.id
            session.add(p)
            audit_reference(session, admin, "REFERENCE_LEGAL_LINK_FROZEN", p, provider_before, _row(p), body.reason)
    audit_reference(session, admin, "REFERENCE_UPDATED", c, before, _cpty_row(c), body.reason)
    session.commit()
    return _cpty_row(c)


@router.delete("/counterparties/{cpty_id}", status_code=204)
def delete_counterparty(
    cpty_id: int,
    body: ReferenceChange,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    c = session.get(Counterparty, cpty_id)
    if not c:
        raise HTTPException(404, "Contrepartie introuvable")
    before = _cpty_row(c)
    c.active = False
    c.updated_at = datetime.utcnow()
    session.add(c)
    audit_reference(session, admin, "REFERENCE_DEACTIVATED", c, before, _cpty_row(c), body.reason)
    session.commit()


# ── Audit trail integrity (P1-8, S6) ───────────────────────────────

@router.get("/audit/integrity")
def audit_integrity(admin: Annotated[User, Depends(get_current_admin)],
                    session: Annotated[Session, Depends(get_session)]):
    """Recompute the hash chain of the business audit trail."""
    from ..db.audit_integrity import verify_chain
    return verify_chain(session.connection())


# ── Data browser (read-only + delete, see core/admin_registry.py) ─────

@router.get("/browse")
def browse_tables(admin: Annotated[User, Depends(get_current_admin)]):
    return admin_registry.registry_meta()


@router.get("/browse/{table_key}")
def browse_table_rows(
    table_key: str,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    rows = admin_registry.list_rows(table_key, session)
    if table_key == "rfq_requests":
        rows = [row for row in rows if session.get(RfqOwnership, row["id"]) is None]
    return rows


def _refuse_scoped_rfq_admin(table_key: str, row_id: int, session: Session) -> None:
    if table_key == "rfq_requests" and session.get(RfqOwnership, row_id) is not None:
        raise HTTPException(404, "Enregistrement introuvable")


@router.get("/browse/{table_key}/{row_id}")
def browse_get_row(
    table_key: str,
    row_id: int,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    _refuse_scoped_rfq_admin(table_key, row_id, session)
    return admin_registry.get_row(table_key, row_id, session)


@router.delete("/browse/{table_key}/{row_id}", status_code=204)
def browse_delete_row(
    table_key: str,
    row_id: int,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    _refuse_scoped_rfq_admin(table_key, row_id, session)
    admin_registry.delete_row(table_key, row_id, session)


class BrowseDelete(BaseModel):
    ids: list[int]


@router.post("/browse/{table_key}/delete")
def browse_delete_rows(
    table_key: str,
    body: BrowseDelete,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    """Suppression en lot. POST et non DELETE : la liste d'ids voyage dans le
    corps, qu'un DELETE ne transporte pas de façon fiable. Renvoie le détail
    par ligne — supprimées d'un côté, bloquées avec leur raison de l'autre."""
    if not body.ids:
        raise HTTPException(422, "Aucun enregistrement sélectionné.")
    if table_key == "rfq_requests":
        blocked = [row_id for row_id in body.ids if session.get(RfqOwnership, row_id) is not None]
        result = admin_registry.delete_rows(table_key,
            [row_id for row_id in body.ids if row_id not in blocked], session)
        result["blocked"].extend({"id": row_id, "reason": "Enregistrement introuvable"}
                                 for row_id in blocked)
        return result
    return admin_registry.delete_rows(table_key, body.ids, session)


@router.patch("/browse/{table_key}/{row_id}")
def browse_update_row(
    table_key: str,
    row_id: int,
    patch: dict,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    _refuse_scoped_rfq_admin(table_key, row_id, session)
    return admin_registry.update_row(table_key, row_id, patch, session, actor_id=admin.id)


# ── Users (full CRUD except delete — soft-delete via is_active) ───────

class UserCreate(BaseModel):
    username: str
    email: str
    password: str
    role: Literal["user", "ops_maker", "checker", "admin", "organization_admin"] = "user"
    entity_id: Optional[int] = None
    _validate = field_validator("password")(validate_password)


class UserUpdate(BaseModel):
    email: Optional[str] = None
    role: Optional[Literal["user", "ops_maker", "checker", "admin", "organization_admin"]] = None
    entity_id: Optional[int] = None
    is_active: Optional[bool] = None


def _user_row(u: User) -> dict:
    return {
        "id": u.id, "username": u.username, "email": u.email, "role": u.role,
        "entity_id": u.entity_id, "is_active": u.is_active,
        "password_change_required": u.password_change_required,
        "created_at": u.created_at.isoformat(),
    }


@router.get("/users")
def list_users(
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    query = select(User).order_by(User.username)
    if current_config():
        query = query.where(User.entity_id == admin.entity_id)
    users = session.exec(query).all()
    return [_user_row(u) for u in users]


@router.post("/users", status_code=201)
def create_user(
    body: UserCreate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    if current_config() and (body.entity_id != admin.entity_id or body.role == "admin"):
        raise HTTPException(403, "Création limitée aux profils métier de votre organisation.")
    if session.exec(select(User).where(User.username == body.username)).first():
        raise HTTPException(400, "Cet identifiant est déjà utilisé")
    if session.exec(select(User).where(User.email == body.email)).first():
        raise HTTPException(400, "Cet e-mail est déjà utilisé")
    u = User(
        username=body.username, email=body.email,
        password_hash=_hash_pw(body.password),
        role=body.role, entity_id=body.entity_id,
        password_change_required=True,
    )
    session.add(u)
    session.flush()
    if current_config():
        record_audit_event(session, action="LOCAL_USER_CREATED", object_type="USER", object_id=u.id,
            actor_user_id=admin.id, result="SUCCESS", after=_user_row(u))
    session.commit()
    session.refresh(u)
    return _user_row(u)


@router.patch("/users/{user_id}")
def update_user(
    user_id: int,
    body: UserUpdate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    u = session.get(User, user_id)
    if not u:
        raise HTTPException(404, "Utilisateur introuvable")
    config = current_config()
    if config:
        values = body.model_dump(exclude_unset=True)
        if u.entity_id != admin.entity_id:
            raise HTTPException(404, "Utilisateur introuvable")
        if ("entity_id" in values and values["entity_id"] != admin.entity_id) or ("role" in values and values["role"] not in {"user", "ops_maker", "checker", "organization_admin"}):
            raise HTTPException(403, "Les habilitations restent dans votre organisation ; aucun rôle technique attribuable.")
        if u.id == admin.id and ("role" in values or values.get("is_active") is False):
            raise HTTPException(403, "Un autre administrateur local doit modifier votre habilitation.")
        before = _user_row(u)
    values = body.model_dump(exclude_unset=True)
    if any(values.get(field, getattr(u, field)) is None for field in ("role", "is_active")):
        raise HTTPException(422, "Le rôle et l'état actif ne peuvent pas être vides.")
    revoke = any(field in values and values[field] != getattr(u, field) for field in ("role", "entity_id", "is_active"))
    for field, value in values.items():
        setattr(u, field, value)
    session.add(u)
    if revoke:
        revoke_user_sessions(session, u)
    if config:
        record_audit_event(session, action="LOCAL_USER_UPDATED", object_type="USER", object_id=u.id,
            actor_user_id=admin.id, result="SUCCESS", before=before, after=_user_row(u))
    session.commit()
    return _user_row(u)


class PasswordReset(BaseModel):
    password: str
    _validate = field_validator("password")(validate_password)


def _managed_user(session, user_id, admin):
    user = session.get(User, user_id)
    if not user or current_config() and user.entity_id != admin.entity_id:
        raise HTTPException(404, "Utilisateur introuvable")
    return user


@router.post("/users/{user_id}/revoke-sessions", status_code=204)
def revoke_sessions(user_id: int, admin: Annotated[User, Depends(get_current_admin)],
                    session: Annotated[Session, Depends(get_session)]):
    user = _managed_user(session, user_id, admin)
    revoke_user_sessions(session, user)
    record_audit_event(session, action="USER_SESSIONS_REVOKED", object_type="USER", object_id=user.id,
                       actor_user_id=admin.id, result="SUCCESS")
    session.commit()


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_password(user_id: int, body: PasswordReset, admin: Annotated[User, Depends(get_current_admin)],
                   session: Annotated[Session, Depends(get_session)]):
    user = _managed_user(session, user_id, admin)
    if user.id == admin.id:
        raise HTTPException(403, "Utilisez le changement personnel de mot de passe.")
    user.password_hash = _hash_pw(body.password)
    user.password_change_required = True
    revoke_user_sessions(session, user)
    record_audit_event(session, action="USER_PASSWORD_RESET", object_type="USER", object_id=user.id,
                       actor_user_id=admin.id, result="SUCCESS")
    session.commit()


# ── Entities (create + rename — no delete in v1) ───────────────────────

class EntityCreate(BaseModel):
    name: str


class EntityUpdate(BaseModel):
    name: Optional[str] = None


def _entity_row(e: Entity) -> dict:
    return {"id": e.id, "name": e.name, "created_at": e.created_at.isoformat()}


@router.get("/entities")
def list_entities(
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    query = select(Entity).order_by(Entity.name)
    if current_config():
        query = query.where(Entity.id == admin.entity_id)
    entities = session.exec(query).all()
    return [_entity_row(e) for e in entities]


@router.post("/entities", status_code=201)
def create_entity(
    body: EntityCreate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    if current_config():
        record_audit_event(session, action="ORGANIZATION_IDENTITY_CHANGE", object_type="ENTITY", object_id=admin.entity_id,
                           actor_user_id=admin.id, result="REJECTED", reason="PROVISIONING_REQUIRED")
        session.commit()
        raise HTTPException(403, "Organisation liée au manifeste ; modification via le provisionnement.")
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Le nom est requis")
    e = Entity(name=name)
    session.add(e)
    session.commit()
    session.refresh(e)
    return _entity_row(e)


@router.patch("/entities/{entity_id}")
def update_entity(
    entity_id: int,
    body: EntityUpdate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    e = session.get(Entity, entity_id)
    if not e or current_config() and e.id != admin.entity_id:
        raise HTTPException(404, "Entité introuvable")
    if current_config():
        if body.name is not None and body.name != current_config().name:
            record_audit_event(session, action="ORGANIZATION_IDENTITY_CHANGE", object_type="ENTITY", object_id=e.id,
                               actor_user_id=admin.id, result="REJECTED", reason="PROVISIONING_REQUIRED")
            session.commit()
            raise HTTPException(403, "Nom canonique verrouillé ; renommage via le provisionnement.")
        return _entity_row(e)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(e, field, value)
    session.add(e)
    session.commit()
    return _entity_row(e)


# ── Market data catalog ────────────────────────────────────────────────

# Retained for portfolio labels; market-data administration reads Underlying.
_CATALOG = [
    # Indices US
    {"key": "SPX",  "ticker": "^GSPC",     "label": "S&P 500",           "category": "Indices US"},
    {"key": "NDX",  "ticker": "^NDX",      "label": "Nasdaq 100",        "category": "Indices US"},
    {"key": "DJI",  "ticker": "^DJI",      "label": "Dow Jones",         "category": "Indices US"},
    {"key": "RTY",  "ticker": "^RUT",      "label": "Russell 2000",      "category": "Indices US"},
    {"key": "VIX",  "ticker": "^VIX",      "label": "VIX",               "category": "Indices US"},
    # Indices EU
    {"key": "SX5E", "ticker": "^STOXX50E", "label": "EuroStoxx 50",     "category": "Indices EU"},
    {"key": "DAX",  "ticker": "^GDAXI",    "label": "DAX 40",            "category": "Indices EU"},
    {"key": "CAC",  "ticker": "^FCHI",     "label": "CAC 40",            "category": "Indices EU"},
    {"key": "SMI",  "ticker": "^SSMI",     "label": "SMI",               "category": "Indices EU"},
    {"key": "FTSE", "ticker": "^FTSE",     "label": "FTSE 100",          "category": "Indices EU"},
    {"key": "AEX",  "ticker": "^AEX",      "label": "AEX",               "category": "Indices EU"},
    {"key": "IBEX", "ticker": "^IBEX",     "label": "IBEX 35",           "category": "Indices EU"},
    {"key": "MIB",  "ticker": "FTSEMIB.MI","label": "FTSE MIB",          "category": "Indices EU"},
    # Indices Asie
    {"key": "NKY",  "ticker": "^N225",     "label": "Nikkei 225",        "category": "Indices Asie"},
    {"key": "HSI",  "ticker": "^HSI",      "label": "Hang Seng",         "category": "Indices Asie"},
    {"key": "KS11", "ticker": "^KS11",     "label": "KOSPI",             "category": "Indices Asie"},
    {"key": "AXJO", "ticker": "^AXJO",     "label": "ASX 200",           "category": "Indices Asie"},
    # Actions US
    {"key": "AAPL", "ticker": "AAPL",      "label": "Apple",             "category": "Actions US"},
    {"key": "MSFT", "ticker": "MSFT",      "label": "Microsoft",         "category": "Actions US"},
    {"key": "AMZN", "ticker": "AMZN",      "label": "Amazon",            "category": "Actions US"},
    {"key": "GOOGL","ticker": "GOOGL",     "label": "Alphabet",          "category": "Actions US"},
    {"key": "META", "ticker": "META",      "label": "Meta",              "category": "Actions US"},
    {"key": "NVDA", "ticker": "NVDA",      "label": "Nvidia",            "category": "Actions US"},
    {"key": "TSLA", "ticker": "TSLA",      "label": "Tesla",             "category": "Actions US"},
    {"key": "AMD",  "ticker": "AMD",       "label": "AMD",               "category": "Actions US"},
    {"key": "INTC", "ticker": "INTC",      "label": "Intel",             "category": "Actions US"},
    {"key": "JPM",  "ticker": "JPM",       "label": "JPMorgan",          "category": "Actions US"},
    {"key": "BAC",  "ticker": "BAC",       "label": "Bank of America",   "category": "Actions US"},
    {"key": "GS",   "ticker": "GS",        "label": "Goldman Sachs",     "category": "Actions US"},
    {"key": "V",    "ticker": "V",         "label": "Visa",              "category": "Actions US"},
    {"key": "MA",   "ticker": "MA",        "label": "Mastercard",        "category": "Actions US"},
    {"key": "JNJ",  "ticker": "JNJ",       "label": "Johnson & Johnson", "category": "Actions US"},
    {"key": "PFE",  "ticker": "PFE",       "label": "Pfizer",            "category": "Actions US"},
    {"key": "LLY",  "ticker": "LLY",       "label": "Eli Lilly",         "category": "Actions US"},
    {"key": "ABBV", "ticker": "ABBV",      "label": "AbbVie",            "category": "Actions US"},
    {"key": "AMGN", "ticker": "AMGN",      "label": "Amgen",             "category": "Actions US"},
    {"key": "XOM",  "ticker": "XOM",       "label": "ExxonMobil",        "category": "Actions US"},
    {"key": "NKE",  "ticker": "NKE",       "label": "Nike",              "category": "Actions US"},
    {"key": "COIN", "ticker": "COIN",      "label": "Coinbase",          "category": "Actions US"},
    # Actions EU
    {"key": "ASML", "ticker": "ASML",      "label": "ASML",              "category": "Actions EU"},
    {"key": "MC",   "ticker": "MC.PA",     "label": "LVMH",              "category": "Actions EU"},
    {"key": "OR",   "ticker": "OR.PA",     "label": "L'Oreal",           "category": "Actions EU"},
    {"key": "AIR",  "ticker": "AIR.PA",    "label": "Airbus",            "category": "Actions EU"},
    {"key": "TTE",  "ticker": "TTE.PA",    "label": "TotalEnergies",     "category": "Actions EU"},
    {"key": "SAN",  "ticker": "SAN.PA",    "label": "Sanofi",            "category": "Actions EU"},
    {"key": "BNP",  "ticker": "BNP.PA",    "label": "BNP Paribas",       "category": "Actions EU"},
    {"key": "AXA",  "ticker": "CS.PA",     "label": "AXA",               "category": "Actions EU"},
    {"key": "SIE",  "ticker": "SIE.DE",    "label": "Siemens",           "category": "Actions EU"},
    {"key": "SAP",  "ticker": "SAP.DE",    "label": "SAP",               "category": "Actions EU"},
    {"key": "BMW",  "ticker": "BMW.DE",    "label": "BMW",               "category": "Actions EU"},
    {"key": "VOW",  "ticker": "VOW3.DE",   "label": "Volkswagen",        "category": "Actions EU"},
    {"key": "BAYN", "ticker": "BAYN.DE",   "label": "Bayer",             "category": "Actions EU"},
    {"key": "ENI",  "ticker": "ENI.MI",    "label": "Eni",               "category": "Actions EU"},
    {"key": "ITX",  "ticker": "ITX.MC",    "label": "Inditex",           "category": "Actions EU"},
    # Actions CH
    {"key": "NESN", "ticker": "NESN.SW",   "label": "Nestle",            "category": "Actions CH"},
    {"key": "NOVN", "ticker": "NOVN.SW",   "label": "Novartis",          "category": "Actions CH"},
    {"key": "UBSG", "ticker": "UBSG.SW",   "label": "UBS Group",         "category": "Actions CH"},
    {"key": "ABBN", "ticker": "ABBN.SW",   "label": "ABB",               "category": "Actions CH"},
    {"key": "ZURN", "ticker": "ZURN.SW",   "label": "Zurich Insurance",  "category": "Actions CH"},
    {"key": "CFR",  "ticker": "CFR.SW",    "label": "Richemont",         "category": "Actions CH"},
    # Matières premières
    {"key": "GOLD", "ticker": "GC=F",      "label": "Or (Gold)",         "category": "Matières premières"},
    {"key": "SILV", "ticker": "SI=F",      "label": "Argent (Silver)",   "category": "Matières premières"},
    {"key": "OIL",  "ticker": "CL=F",      "label": "Pétrole WTI",       "category": "Matières premières"},
    # Crypto
    {"key": "BTC",  "ticker": "BTC-USD",   "label": "Bitcoin",           "category": "Crypto"},
    {"key": "ETH",  "ticker": "ETH-USD",   "label": "Ethereum",          "category": "Crypto"},
    {"key": "SOL",  "ticker": "SOL-USD",   "label": "Solana",            "category": "Crypto"},
]


@router.get("/market-data")
def market_data_catalog(admin: Annotated[User, Depends(get_current_admin)],
                        session: Annotated[Session, Depends(get_session)]):
    from ..services.market_history import storage_status
    from ..runtime import business_today
    stored = {s["key"]: s for s in _price_status()}
    today = business_today()
    result = []
    reference = session.exec(select(Underlying).order_by(Underlying.ticker, Underlying.id)).all()
    seen = set()
    for underlying in reference:
        ticker = underlying.ticker.strip().upper()
        if not ticker or ticker in seen:
            continue
        seen.add(ticker)
        item = dict(key=ticker, ticker=ticker, label=underlying.label,
                    category=underlying.group_name, active=underlying.active)
        slug = _slug(item["key"])
        s = stored.get(slug, {})
        result.append({
            **item,
            "slug":         slug,
            "currency":     s.get("currency", underlying.ccy),
            **storage_status(item["ticker"], today.isoformat()),
        })
    return result


@router.get("/market-data/scenarios")
def market_scenario_catalogue(admin: Annotated[User, Depends(get_current_admin)]):
    from ..services.common_market import configured_root, scenario_catalogue

    try:
        root = configured_root()
        return {"items": scenario_catalogue(root) if root else []}
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/market-data/scenarios/observations")
def market_scenario_observations(
    scenario_id: str, version: str, day: date, admin: Annotated[User, Depends(get_current_admin)],
):
    import pandas as pd

    from ..services.common_market import configured_root, read_scenario, read_series

    root = configured_root()
    if root is None:
        raise HTTPException(503, "Configurez le référentiel commun de recette.")
    try:
        scenario = read_scenario(root, scenario_id, version)
        values = {}
        for series, series_version in scenario["series_versions"].items():
            manifest, history = read_series(root, series, series_version)
            observed = history.get(pd.Timestamp(day))
            if observed is not None:
                values[series] = {"value": float(observed), "unit": manifest["metadata"]["unit"]}
        return {"day": day, "values": values}
    except (OSError, ValueError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from None


class MarketPeriodRefreshRequest(BaseModel):
    ticker: str = Field(min_length=1, max_length=60)
    start_date: date
    end_date: date | None = None


@router.get("/market-data/refresh-period")
def market_period_refresh_options(admin: Annotated[User, Depends(get_current_admin)]):
    from ..services.common_market import period_refresh_options

    return period_refresh_options()


@router.post("/market-data/refresh-period")
def refresh_market_period(body: MarketPeriodRefreshRequest, admin: Annotated[User, Depends(get_current_admin)]):
    from ..services.common_market import refresh_period

    try:
        return refresh_period(body.ticker, body.start_date, body.end_date)
    except (OSError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from None


class MarketDataFetchRequest(BaseModel):
    key: str
    ticker: str


@router.post("/market-data/fetch")
def market_data_fetch(
    body: MarketDataFetchRequest,
    admin: Annotated[User, Depends(get_current_admin)],
):
    try:
        from ..services.common_market import configured_root, request_refresh
        from ..services.market_history import storage_status
        from ..runtime import business_today
        if configured_root():
            request_refresh()
            return {**storage_status(body.ticker, business_today().isoformat()), "refresh_requested": True}
        result = _fetch_prices(body.key, body.ticker)
        return {**result, **storage_status(body.ticker, business_today().isoformat())}
    except ValueError as e:
        raise HTTPException(422, str(e))
    except Exception as e:
        raise HTTPException(500, f"Erreur Yahoo Finance : {e}")


# ── Référentiel de sous-jacents ───────────────────────────────────────
# Cette liste vivait dans un fichier du front, modifiable par un développeur
# seulement. Ces endpoints la rendent administrable : chercher un titre chez
# Yahoo, vérifier qu'il répond, l'inscrire.

class UnderlyingCreate(ReferenceChange):
    ticker: str
    label: str = ""
    group: str = "Autres"
    ccy: str = ""
    exchange: str = ""
    asset_class: Literal["equity", "index", "unknown"] = "unknown"


class UnderlyingUpdate(ReferenceChange):
    label: Optional[str] = None
    group: Optional[str] = None
    ccy: Optional[str] = None
    active: Optional[bool] = None
    asset_class: Literal["equity", "index", "unknown"] = None


def _underlying_row(u: Underlying) -> dict:
    return {
        "id": u.id, "ticker": u.ticker, "label": u.label,
        "group": u.group_name, "ccy": u.ccy, "exchange": u.exchange,
        "active": u.active, "asset_class": u.asset_class,
        "metadata_status": "QUALIFIED" if u.ccy in REFERENCE_CURRENCIES and u.asset_class != "unknown" else "TO_QUALIFY",
    }


@router.get("/underlyings")
def list_underlyings(
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    """Le catalogue, groupes et libellés triés alphabétiquement."""
    rows = session.exec(
        select(Underlying).order_by(Underlying.group_name, Underlying.label)
    ).all()
    return [_underlying_row(u) for u in rows]


@router.get("/underlyings/search")
def search_underlyings(
    q: str,
    admin: Annotated[User, Depends(get_current_admin)],
):
    """Cherche un titre chez Yahoo — nom ou fragment de symbole."""
    res = search_symbols(q)
    if "error" in res:
        raise HTTPException(422, res["error"])
    return res


@router.post("/underlyings", status_code=201)
def create_underlying(
    body: UnderlyingCreate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    ticker = body.ticker.strip()
    if not ticker:
        raise HTTPException(422, "Le ticker est requis")
    groupe = text_value(body.group, "Le groupe")
    label = text_value(body.label, "Le libellé") if "label" in body.model_fields_set else None
    if body.ccy:
        currency_value(body.ccy)
    if session.exec(select(Underlying).where(
            Underlying.ticker == ticker,
            Underlying.group_name == groupe)).first():
        raise HTTPException(409, f"« {ticker} » figure déjà dans le groupe « {groupe} ».")

    # On refuse un ticker muet plutôt que de le découvrir au moment de pricer.
    known = session.exec(select(Underlying).where(Underlying.ticker == ticker)).all()
    if known:
        currencies = {item.ccy for item in known}
        if len(currencies) != 1 or len({item.asset_class for item in known}) != 1:
            raise HTTPException(409, "Métadonnées locales divergentes ; qualifiez l'instrument avant de créer un groupe.")
        existing = known[0]
        label = label or text_value(existing.label, "Le libellé local")
        if "asset_class" in body.model_fields_set and body.asset_class != existing.asset_class:
            raise HTTPException(409, "Qualifiez d'abord le type de l'instrument commun à tous les groupes.")
        if body.ccy and currency_value(body.ccy) != existing.ccy:
            raise HTTPException(409, "La devise doit être identique dans tous les groupes de cet instrument.")
        sonde = {"ok": True, "source": "LOCAL_REFERENCE", "ccy": existing.ccy}
        ccy, exchange, kind = currency_value(existing.ccy, allow_missing=True), existing.exchange, existing.asset_class
    else:
        if label is None:
            raise HTTPException(422, "Le libellé d'un nouveau titre est requis.")
        sonde = probe_ticker(ticker)
        if not sonde.get("ok"):
            raise HTTPException(422, sonde.get("error", f"Ticker « {ticker} » injoignable."))
        ccy = currency_value((body.ccy or sonde.get("ccy") or ""), allow_missing=True)
        exchange, kind = (body.exchange or "").strip(), body.asset_class

    u = Underlying(
        ticker=ticker,
        label=label,
        group_name=groupe,
        # La devise vient de Yahoo quand il la donne : plus sûr que le suffixe
        # de cotation, qui ne dit rien d'une place multidevise.
        ccy=ccy,
        exchange=exchange,
        asset_class=kind,
    )
    session.add(u)
    session.flush()
    audit_reference(session, admin, "REFERENCE_CREATED", u, None, _underlying_row(u), body.reason)
    session.commit()
    session.refresh(u)
    return {**_underlying_row(u), "probe": sonde}


@router.patch("/underlyings/{underlying_id}")
def update_underlying(
    underlying_id: int,
    body: UnderlyingUpdate,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    u = session.get(Underlying, underlying_id)
    if not u:
        raise HTTPException(404, "Sous-jacent introuvable")
    before = _underlying_row(u)
    data = body.model_dump(exclude_unset=True, exclude={"reason"})
    if "label" in data:
        data["label"] = text_value(data["label"], "Le libellé")
    if "active" in data and data["active"] is None or "asset_class" in data and data["asset_class"] is None:
        raise HTTPException(422, "Les métadonnées requises ne peuvent pas être nulles.")
    if "group" in data:
        group = text_value(data.pop("group"), "Le groupe")
        if session.exec(select(Underlying.id).where(Underlying.ticker == u.ticker, Underlying.group_name == group, Underlying.id != u.id)).first():
            raise HTTPException(409, "Cet instrument figure déjà dans ce groupe.")
        u.group_name = group
    if "ccy" in data:
        data["ccy"] = currency_value(data["ccy"])
    shared = set(data) & {"ccy", "asset_class"}
    if shared:
        for peer in session.exec(select(Underlying).where(Underlying.ticker == u.ticker, Underlying.id != u.id)).all():
            peer_before = _underlying_row(peer)
            for field in shared:
                setattr(peer, field, data[field])
            peer.updated_at = datetime.utcnow()
            session.add(peer)
            audit_reference(session, admin, "REFERENCE_CURRENCY_UPDATED" if shared == {"ccy"} else "REFERENCE_INSTRUMENT_UPDATED", peer, peer_before, _underlying_row(peer), body.reason)
    for field, value in data.items():
        setattr(u, field, value)
    u.updated_at = datetime.utcnow()
    session.add(u)
    audit_reference(session, admin, "REFERENCE_UPDATED", u, before, _underlying_row(u), body.reason)
    session.commit()
    session.refresh(u)
    return _underlying_row(u)


@router.delete("/underlyings/{underlying_id}", status_code=204)
def delete_underlying(
    underlying_id: int,
    body: ReferenceChange,
    admin: Annotated[User, Depends(get_current_admin)],
    session: Annotated[Session, Depends(get_session)],
):
    u = session.get(Underlying, underlying_id)
    if not u:
        raise HTTPException(404, "Sous-jacent introuvable")
    before = _underlying_row(u)
    u.active = False
    u.updated_at = datetime.utcnow()
    session.add(u)
    audit_reference(session, admin, "REFERENCE_DEACTIVATED", u, before, _underlying_row(u), body.reason)
    session.commit()


@router.post("/underlyings/{underlying_id}/revalidate")
def revalidate_underlying(underlying_id: int, body: ReferenceChange,
                         admin: Annotated[User, Depends(get_current_admin)],
                         session: Annotated[Session, Depends(get_session)]):
    item = session.get(Underlying, underlying_id)
    if not item:
        raise HTTPException(404, "Sous-jacent introuvable")
    probe = probe_ticker(item.ticker)
    record_audit_event(session, action="REFERENCE_EXTERNAL_REVALIDATION", object_type="UNDERLYINGS", object_id=item.id,
                       actor_user_id=admin.id, result="SUCCESS" if probe.get("ok") else "REJECTED",
                       reason=body.reason, after=probe)
    session.commit()
    return {"reference": _underlying_row(item), "probe": probe, "applied": False}
