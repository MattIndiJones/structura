"""HTTP entry points for the hedge-studies workspace."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlmodel import Session, select

from ..core.audit import record_audit_event
from ..core.compute_budget import BATCH_ABSOLUTE_WORK_LIMIT, WORKER_MEMORY_LIMIT_BYTES, ensure_budget
from ..core.hedge_budget import estimate_hedge_campaign
from ..core.hedge_study import HedgeStudyRequest
from ..db.database import get_session
from ..db.models import HedgeStudyRun, User
from ..runtime import business_today, consultation_mode
from ..services import hedge_studies
from .auth import get_current_pricer
from .market_data import list_underlyings_endpoint


router = APIRouter(prefix="/api/hedge-studies", tags=["hedge-studies"])
Actor = Annotated[User, Depends(get_current_pricer)]
DbSession = Annotated[Session, Depends(get_session)]


def _owned(session, run_id, user):
    row = session.get(HedgeStudyRun, run_id)
    if row is None or row.owner_id != user.id or row.status == hedge_studies.DELETED:
        raise HTTPException(404, "Étude de couverture introuvable.")
    return row


@router.get("")
def list_runs(current: Actor, session: DbSession):
    rows = session.exec(select(HedgeStudyRun).where(HedgeStudyRun.owner_id == current.id,
                        HedgeStudyRun.status != hedge_studies.DELETED)
                        .order_by(HedgeStudyRun.id.desc()).limit(100))
    return [hedge_studies.detail(row) for row in rows]


@router.post("", status_code=202)
def create_run(body: HedgeStudyRequest, current: Actor, session: DbSession):
    if consultation_mode():
        raise HTTPException(403, "Le calcul d’étude nécessite un espace de travail modifiable.")
    if body.end_date >= business_today():
        raise HTTPException(422, "Choisir un arrêté antérieur à la date du jour.")
    if len(body.tickers) * len(body.launches) > 48:
        raise HTTPException(422, "Une campagne accepte au maximum 48 émissions.")
    needs_options = body.mode == "solve" or (body.mode == "backtest" and any(rule.vega_days for rule in body.rules))
    if needs_options:
        if body.vanilla_engine == "bs" and body.market.rate_volatility > 0:
            raise HTTPException(422, "Sélectionner Monte Carlo pour les options de couverture avec des taux Hull–White.")
        earliest_calendar_tenor = {1: 28, 2: 59}
        if any(rule.vega_days and rule.roll_days >= earliest_calendar_tenor.get(rule.option_months, 61)
               for rule in body.rules):
            raise HTTPException(422, "Le seuil de roll doit être inférieur à la durée minimale du ténor option.")
        if body.option_execution == "quotes":
            first = min(body.launches)
            covered = {row.ticker.upper() for row in body.option_quotes if first <= row.date <= body.end_date}
            missing = {ticker.upper() for ticker in body.tickers} - covered
            if missing:
                raise HTTPException(422, "Aucune cotation options sur la période pour : " + ", ".join(sorted(missing)) + ".")
    try:
        ensure_budget(estimate_hedge_campaign(body), memory_limit_bytes=WORKER_MEMORY_LIMIT_BYTES,
                      work_limit=BATCH_ABSOLUTE_WORK_LIMIT)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    parent = _owned(session, body.parent_id, current) if body.parent_id else None
    requested = {ticker.upper() for ticker in body.tickers}
    catalogue = [entry for group in list_underlyings_endpoint(current, session) for entry in group["items"]]
    eligible = {entry["ticker"].upper() for entry in catalogue if entry["ccy"].upper() == "EUR"}
    if parent:
        parent_request = HedgeStudyRequest.model_validate_json(parent.request_json)
        known = {entry["ticker"].upper() for entry in catalogue}
        eligible.update({symbol.upper() for symbol in parent_request.tickers} - known)
    if requested - eligible:
        unknown = ", ".join(sorted(requested - eligible))
        raise HTTPException(422, f"Sous-jacent hors du catalogue éligible en EUR : {unknown}.")
    try:
        return hedge_studies.detail(hedge_studies.submit(session, body, current.id))
    except hedge_studies.StudyQueueFull:
        raise HTTPException(429, "La file des études est pleine. Relancer après un calcul en cours.")
    except hedge_studies.StudyParentUnavailable:
        raise HTTPException(404, "L’étude source n’est plus disponible.")


@router.get("/{run_id}")
def get_run(run_id: int, current: Actor, session: DbSession, detail: bool = Query(True)):
    return hedge_studies.detail(_owned(session, run_id, current), with_result=detail)


@router.delete("/{run_id}", status_code=204)
def delete_run(run_id: int, current: Actor, session: DbSession):
    if consultation_mode():
        raise HTTPException(403, "La suppression nécessite un espace de travail modifiable.")
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    row = _owned(session, run_id, current)
    if row.status in hedge_studies.ACTIVE:
        raise HTTPException(409, "Attendez la fin ou l’annulation du calcul avant de supprimer l’étude.")
    active_variant = session.exec(select(HedgeStudyRun.id).where(
        HedgeStudyRun.parent_id == run_id, HedgeStudyRun.status.in_(hedge_studies.ACTIVE),
    ).limit(1)).first()
    if active_variant is not None:
        raise HTTPException(409, "Une variante de cette étude est en cours de calcul. Attendez la fin ou l’annulation de la variante.")

    # Keep the identifier for archived descendants and stale requests.
    record_audit_event(session, action="HEDGE_STUDY_DELETE", object_type="HEDGE_STUDY_RUN", object_id=run_id,
                       actor_user_id=current.id, result="SUCCESS", before={"status": row.status})
    row.status = hedge_studies.DELETED
    row.label, row.progress, row.request_json = "", "", "{}"
    row.tape_json = row.result_json = None
    session.commit()


@router.post("/{run_id}/cancel")
def cancel_run(run_id: int, current: Actor, session: DbSession):
    row = _owned(session, run_id, current)
    stopping = row.status in hedge_studies.ACTIVE and hedge_studies.cancel(run_id)
    return {"stopping": stopping}
