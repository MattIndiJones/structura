"""Document library — store, list, download generated documents (KID PDF, term sheets, etc.)."""
from __future__ import annotations
import json
import re
from functools import cache
from hashlib import sha256
from math import isfinite
from uuid import uuid4
from datetime import date, datetime
from pathlib import Path
from typing import Optional
try:
    from typing import Annotated
except ImportError:
    from typing_extensions import Annotated

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, select

from ..db.database import get_session
from ..db.models import Deal, DealContractVersion, DealEvent, Document, User
from ..core.access import require_booking_permission
from ..core.final_terms_pdf import FINAL_TERMS_TEMPLATE_VERSION, render_final_terms_pdf
from ..core.official_history import read_official_history
from ..core.product.asset_class import ProductAsset, product_terms_asset_class
from ..core.product.models import FrozenObject, ProductTerms
from ..core.valuation_context import canonical_fingerprint
from ..services.product_repository import ProductError, load_product, owned_record, stage_revision
from .auth import get_current_user
from ..services.business_access import can_read_deal, can_read_product_contract
from ..core.document_uploads import copy_document

router = APIRouter(prefix="/api/documents", tags=["documents"])

from ..runtime import business_today, data_path

_DOCS_DIR = data_path("documents")
_DOCS_DIR.mkdir(parents=True, exist_ok=True)
_FINAL_TERMS_TYPE = "termsheet_final"
_FINAL_TERMS_KIND = "FINAL_TERMS"
_FINAL_TERMS_GENERATOR = "structura-booking"


# ── Schemas ───────────────────────────────────────────────────────────

class DocumentCreate(BaseModel):
    title: str
    doc_type: str = "autre"     # kid | termsheet_indicatif | termsheet_final | confirmation | autre
    deal_id: Optional[int] = None
    product_id: Optional[int] = None
    product_terms_version: Optional[int] = None
    metadata: dict = Field(default_factory=dict)


class FinalTermsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deal_id: int = Field(gt=0)
    expected_contract_version: int = Field(gt=0)
    expected_product_terms_version: int = Field(gt=0)


def _doc_row(d: Document) -> dict:
    return {
        "id": d.id,
        "title": d.title,
        "doc_type": d.doc_type,
        "filename": d.filename,
        "deal_id": d.deal_id,
        "product_id": d.product_id,
        "product_terms_version": d.product_terms_version,
        "created_at": d.created_at.isoformat(),
        "metadata": json.loads(d.metadata_json),
    }


def _accessible(doc, current, session):
    if doc is None:
        return False
    if doc.deal_id is not None:
        deal = session.get(Deal, doc.deal_id)
        if not deal or not can_read_deal(deal, current, session):
            return False
    if doc.product_id is not None:
        return can_read_product_contract(session, doc.product_id, current)
    return doc.user_id == current.id


def _document_terms(doc: Document, session: Session) -> tuple[int, int] | None:
    if doc.product_id is not None and doc.product_terms_version is not None:
        return doc.product_id, doc.product_terms_version
    if doc.deal_id is not None:
        deal = session.get(Deal, doc.deal_id)
        if (deal is not None and deal.product_id is not None and deal.product_terms_version is not None
                and doc.product_id in (None, deal.product_id)):
            return deal.product_id, deal.product_terms_version
    return None


def _final_terms_manifests(product):
    for entry in product.documents:
        value = entry.to_dict()
        if value.get("kind") == _FINAL_TERMS_KIND:
            yield value


def _product_failure(exc: ProductError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})


def _verified_final_terms(doc: Document, manifest: dict) -> bytes:
    error = HTTPException(409, "L’intégrité du Term Sheet archivé n’a pas pu être vérifiée.")
    if (doc.id, doc.deal_id, doc.product_terms_version, doc.filename) != (
        manifest.get("record_id"), manifest.get("deal_id"), manifest.get("terms_version"), manifest.get("filename")
    ):
        raise error
    try:
        pdf = (_DOCS_DIR / doc.file_path).read_bytes()
    except OSError as exc:
        raise error from exc
    if sha256(pdf).hexdigest() != manifest.get("pdf_sha256"):
        raise error
    return pdf


def _contract_for_final_terms(session: Session, deal: Deal, product) -> dict:
    frozen = session.exec(select(DealContractVersion).where(
        DealContractVersion.dedup_key == f"{deal.id}:{deal.contract_version}"
    )).first()
    execution = product.execution.to_dict() if product.execution else {}
    identity = (deal.id, deal.reference, deal.product_id, deal.product_terms_version, deal.contract_version)

    def matches(snapshot):
        return isinstance(snapshot, dict) and tuple(snapshot.get(key) for key in (
            "deal_id", "reference", "product_id", "product_terms_version", "contract_version"
        )) == identity

    if not matches(execution):
        raise HTTPException(409, "Le booking figé ne correspond pas à la version du deal et aux termes sélectionnés.")
    if frozen is None:
        return execution
    try:
        snapshot = json.loads(frozen.snapshot_json)
    except ValueError as exc:
        raise HTTPException(409, "La version archivée du contrat est illisible.") from exc
    if ((frozen.deal_id, frozen.version) != (deal.id, deal.contract_version)
            or not matches(snapshot) or snapshot != execution):
        raise HTTPException(409, "La version archivée du contrat ne correspond pas au booking.")
    return snapshot


def _official_initial_levels(session: Session, deal: Deal, contract: dict) -> tuple[dict, dict | None]:
    levels = contract.get("underlyings") or []

    def valid(level):
        return type(level) in (int, float) and isfinite(level) and level > 0

    # A frozen booking is sufficient on its own. Only complete a missing point
    # fixing from the operative, governed record for that same contract date.
    if not levels or all(valid(row.get("s0_abs")) for row in levels) or (contract.get("schedule") or {}).get("depart"):
        return contract, None
    trade_strike = contract.get("strike_date")
    if not trade_strike or deal.strike_date != trade_strike or trade_strike > business_today().isoformat():
        return contract, None
    events = session.exec(select(DealEvent).where(
        DealEvent.deal_id == deal.id, DealEvent.event_date == trade_strike,
        DealEvent.t_years == 0, DealEvent.parent_event_id.is_(None),
    )).all()
    if len(events) != 1 or events[0].status != "observé" or not events[0].current_fixing_version_id:
        return contract, None

    def identities(rows):
        return {(row.get("name"), row.get("ticker"), row.get("ccy")) for row in rows}

    if identities(levels) != identities(json.loads(deal.underlyings_json)):
        raise HTTPException(409, "Le panier du fixing officiel diffère du panier figé au booking.")
    history = read_official_history(session, deal, events, date.fromisoformat(trade_strike), require_official=True)
    if any(valid(row.get("s0_abs")) and row["s0_abs"] != history.strike[row["name"]] for row in levels):
        raise HTTPException(409, "Le fixing officiel contredit un niveau initial déjà figé au booking.")
    completed = [{**row, "s0_abs": history.strike[row["name"]]} for row in levels]
    evidence, = history.evidence["official_fixings"]
    return {**contract, "underlyings": completed}, evidence


# ── Endpoints ─────────────────────────────────────────────────────────

@router.get("")
def list_documents(
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
    deal_id: Optional[int] = None,
    product_id: Optional[int] = None,
    asset: ProductAsset | None = None,
):
    q = select(Document)
    if deal_id is not None:
        q = q.where(Document.deal_id == deal_id)
    if product_id is not None:
        q = q.where(Document.product_id == product_id)
    docs = session.exec(q.order_by(Document.created_at.desc())).all()
    accessible = [doc for doc in docs if _accessible(doc, current, session)]
    if asset is None:
        return [_doc_row(doc) for doc in accessible]

    @cache
    def terms_asset(product_id: int, version: int) -> ProductAsset | None:
        try:
            product = load_product(session, product_id, terms_version=version, allow_native=True)
        except ProductError:
            return None
        return product_terms_asset_class(product.terms)

    rows = []
    for doc in accessible:
        terms = _document_terms(doc, session)
        if terms is not None and terms_asset(*terms) == asset:
            rows.append(_doc_row(doc))
    return rows


@router.post("/final-terms")
def generate_final_terms(
    body: FinalTermsRequest,
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    """Retain one document per frozen booking and template version."""
    require_booking_permission(current)
    deal = session.get(Deal, body.deal_id)
    if deal is None or not can_read_deal(deal, current, session):
        raise HTTPException(404, "Deal introuvable.")
    if deal.product_id is None or deal.product_terms_version is None:
        raise HTTPException(409, "Ce deal ne possède pas de version de termes produit archivée.")
    if not can_read_product_contract(session, deal.product_id, current):
        raise HTTPException(404, "Produit introuvable.")
    if (deal.contract_version, deal.product_terms_version) != (
        body.expected_contract_version, body.expected_product_terms_version
    ):
        raise HTTPException(409, "Les termes du deal ont changé. Rechargez la liste des deals.")
    try:
        product = load_product(session, deal.product_id, allow_native=True)
    except ProductError as exc:
        raise _product_failure(exc) from exc
    if not isinstance(product.terms, ProductTerms):
        raise HTTPException(422, "La génération du Term Sheet final est disponible pour les bookings PayScript.")
    if product.terms_version != body.expected_product_terms_version:
        raise HTTPException(409, "La version du Product ne correspond plus aux termes bookés.")
    contract = _contract_for_final_terms(session, deal, product)
    rendered_contract, fixing = _official_initial_levels(session, deal, contract)
    binding = {
        "deal_id": deal.id,
        "contract_version": deal.contract_version,
        "terms_version": product.terms_version,
        "terms_fingerprint": product.terms_fingerprint,
        "contract_fingerprint": canonical_fingerprint(contract),
        "template_version": FINAL_TERMS_TEMPLATE_VERSION,
    }
    if fixing:
        binding["initial_fixing"] = fixing
    for manifest in _final_terms_manifests(product):
        if all(manifest.get(key) == value for key, value in binding.items()):
            existing = session.get(Document, manifest["record_id"])
            if existing is None or existing.product_id != product.product_id:
                raise HTTPException(409, "Le Term Sheet archivé ne correspond plus au Product.")
            _verified_final_terms(existing, manifest)
            return _doc_row(existing)

    try:
        pdf = render_final_terms_pdf(rendered_contract, product.terms, product.terms_fingerprint, fixing=fixing)
    except (KeyError, TypeError, ValueError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "Les données contractuelles figées sont incomplètes."
        raise HTTPException(422, message) from exc
    pdf_sha = sha256(pdf).hexdigest()
    safe_reference = re.sub(r"[^A-Za-z0-9._-]", "-", deal.reference)[:64]
    fixing_suffix = f"-fixing-v{fixing['version']}" if fixing else ""
    filename = f"term-sheet-{safe_reference}-deal-v{deal.contract_version}-termes-v{product.terms_version}{fixing_suffix}.pdf"
    destination = _DOCS_DIR / str(current.id) / f"{uuid4().hex}.pdf"
    destination.parent.mkdir(parents=True, exist_ok=True)
    title = f"Term Sheet final · {deal.reference} · Deal v{deal.contract_version} · Termes v{product.terms_version}"
    if fixing:
        title += f" · Fixing v{fixing['version']}"
    doc = Document(
        user_id=current.id, deal_id=deal.id, product_id=product.product_id,
        product_terms_version=product.terms_version, doc_type=_FINAL_TERMS_TYPE,
        title=title, filename=filename, file_path=str(destination.relative_to(_DOCS_DIR)),
        metadata_json=json.dumps({**binding, "generator": _FINAL_TERMS_GENERATOR, "pdf_sha256": pdf_sha}),
    )
    created = False
    try:
        with destination.open("xb") as output:
            created = True
            output.write(pdf)
        session.add(doc)
        session.flush()
        manifest = FrozenObject({
            **binding, "kind": _FINAL_TERMS_KIND, "record_id": doc.id, "doc_type": doc.doc_type,
            "title": title, "filename": filename, "created_at": doc.created_at.isoformat(), "pdf_sha256": pdf_sha,
        })
        product = product.model_copy(update={"documents": (*product.documents, manifest)})
        stage_revision(session, product, expected_revision=product.revision,
                       actor_id=current.id, action="PRODUCT_FINAL_TERMS_RETAINED", reason=title)
        session.commit()
    except Exception as exc:
        session.rollback()
        if created:
            destination.unlink(missing_ok=True)
        if isinstance(exc, ProductError):
            raise _product_failure(exc) from exc
        raise
    session.refresh(doc)
    return _doc_row(doc)


@router.post("", status_code=201)
async def upload_document(
    file: UploadFile,
    title: str,
    doc_type: str = "autre",
    deal_id: Optional[int] = None,
    product_id: Optional[int] = None,
    product_terms_version: Optional[int] = None,
    meta: str = "{}",
    current: Annotated[User, Depends(get_current_user)] = None,
    session: Annotated[Session, Depends(get_session)] = None,
):
    """Upload a file (PDF/HTML/etc.) and store its metadata."""
    if deal_id is not None:
        deal = session.get(Deal, deal_id)
        if deal is None or not can_read_deal(deal, current, session):
            raise HTTPException(404, "Deal introuvable")
        if deal.product_id is None:
            raise HTTPException(409, detail={
                "code": "DEAL_PRODUCT_MISSING",
                "message": "Le deal ne possède pas de Product canonique.",
            })
        if product_id is not None and deal.product_id != product_id:
            raise HTTPException(422, "Le deal ne correspond pas au Product demandé.")
        product_id = product_id or deal.product_id
    if product_id is None:
        raise HTTPException(422, detail={
            "code": "DOCUMENT_PRODUCT_REQUIRED",
            "message": "Un document persistant doit être rattaché à un Product.",
        })
    product = None
    if product_id is not None:
        try:
            if not can_read_product_contract(session, product_id, current):
                raise ProductError("PRODUCT_NOT_FOUND", "Produit introuvable.", 404)
            product = load_product(session, product_id)
        except ProductError as exc:
            raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})
        if product_terms_version is not None and product_terms_version != product.terms_version:
            raise HTTPException(409, "La version des termes du Product a changé.")
    user_dir = _DOCS_DIR / str(current.id)
    user_dir.mkdir(parents=True, exist_ok=True)

    try:
        metadata = json.loads(meta)
    except json.JSONDecodeError as exc:
        raise HTTPException(422, "Les métadonnées du document ne sont pas un JSON valide.") from exc
    if not isinstance(metadata, dict):
        raise HTTPException(422, "Les métadonnées du document doivent former un objet JSON.")
    if metadata.get("generator") == _FINAL_TERMS_GENERATOR:
        raise HTTPException(422, "Cette provenance est réservée à la génération depuis un booking.")

    # Sanitize filename
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    original_name = Path(file.filename or "document").name
    safe_name = f"{ts}_{uuid4().hex}_{original_name}"
    dest = user_dir / safe_name
    await copy_document(file, dest)

    doc = Document(
        user_id=current.id,
        deal_id=deal_id,
        product_id=product_id,
        product_terms_version=product.terms_version if product else None,
        doc_type=doc_type,
        title=title,
        filename=safe_name,
        file_path=str(dest.relative_to(_DOCS_DIR)),
        metadata_json=json.dumps(metadata, ensure_ascii=False, sort_keys=True),
    )
    try:
        session.add(doc)
        session.flush()
        if product is not None:
            snapshot = FrozenObject({
                "kind": "DOCUMENT", "record_id": doc.id, "doc_type": doc.doc_type,
                "title": doc.title, "filename": doc.filename,
                "terms_version": product.terms_version,
                "created_at": doc.created_at.isoformat(),
            })
            product = product.model_copy(update={"documents": (*product.documents, snapshot)})
            stage_revision(session, product, expected_revision=product.revision,
                           actor_id=current.id, action="PRODUCT_DOCUMENT_RETAINED",
                           reason="Conservation d’un document sur le Product.")
        session.commit()
    except Exception:
        session.rollback()
        dest.unlink(missing_ok=True)
        raise
    session.refresh(doc)
    return _doc_row(doc)


@router.get("/{doc_id}/download")
def download_document(
    doc_id: int,
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    doc = session.get(Document, doc_id)
    if not _accessible(doc, current, session):
        raise HTTPException(404, "Document introuvable")
    metadata = json.loads(doc.metadata_json)
    if isinstance(metadata, dict) and metadata.get("generator") == _FINAL_TERMS_GENERATOR:
        try:
            product = load_product(session, doc.product_id, allow_native=True)
        except ProductError as exc:
            raise _product_failure(exc) from exc
        manifest = next((entry for entry in _final_terms_manifests(product) if entry.get("record_id") == doc.id), None)
        if manifest is None:
            raise HTTPException(409, "Le Term Sheet est absent du registre archivé du Product.")
        pdf = _verified_final_terms(doc, manifest)
        return Response(pdf, media_type="application/pdf", headers={
            "Content-Disposition": f'attachment; filename="{doc.filename}"',
        })
    path = _DOCS_DIR / doc.file_path
    if not path.exists():
        raise HTTPException(404, "Fichier introuvable sur le serveur")
    return FileResponse(str(path), filename=doc.filename, media_type="application/octet-stream")


@router.delete("/{doc_id}", status_code=204)
def delete_document(
    doc_id: int,
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    doc = session.get(Document, doc_id)
    if not _accessible(doc, current, session):
        raise HTTPException(404, "Document introuvable")
    if doc.product_id is not None:
        raise HTTPException(
            409, "Ce document appartient à l’historique d’un Product conservé et ne peut pas être supprimé.")
    path = _DOCS_DIR / doc.file_path
    if path.exists():
        path.unlink()
    session.delete(doc)
    session.commit()
