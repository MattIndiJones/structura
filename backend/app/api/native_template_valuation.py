"""Calculate, reopen and replay deterministic native Deal MtMs."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session

from .auth import get_current_pricer, get_current_user
from ..db.database import get_session
from ..db.models import User
from ..services.native_template_deal_valuation import (
    NativeTemplateMtm, NativeTemplateMtmRequest, NativeTemplateReplay,
    read_template_mtm, replay_template_mtm, stage_template_mtm, template_mtm_history,
)


router = APIRouter(prefix="/api/deals", tags=["native-template-valuation"])
CurrentUser = Annotated[User, Depends(get_current_user)]
PricerUser = Annotated[User, Depends(get_current_pricer)]
Database = Annotated[Session, Depends(get_session)]


def _fail(exc: ValueError):
    raise HTTPException(status_code=getattr(exc, "status", 422), detail={
        "code": getattr(exc, "code", "NATIVE_MTM_INVALID"), "message": str(exc),
    }) from exc


@router.post("/{deal_id}/native/valuations", status_code=201)
def value_deal(deal_id: int, body: NativeTemplateMtmRequest, current: PricerUser, session: Database) -> NativeTemplateMtm:
    try:
        result = stage_template_mtm(session, deal_id, current, body)
        session.commit()
        return result
    except ValueError as exc:
        session.rollback()
        _fail(exc)


@router.get("/{deal_id}/native/valuations")
def list_mtm(deal_id: int, current: CurrentUser, session: Database) -> tuple[NativeTemplateMtm, ...]:
    try:
        return template_mtm_history(session, deal_id, current)
    except ValueError as exc:
        _fail(exc)


@router.get("/{deal_id}/native/valuations/{run_id}")
def get_mtm(deal_id: int, run_id: int, current: CurrentUser, session: Database) -> NativeTemplateMtm:
    try:
        return read_template_mtm(session, deal_id, run_id, current)
    except ValueError as exc:
        _fail(exc)


@router.post("/{deal_id}/native/valuations/{run_id}/replay")
def replay_mtm(deal_id: int, run_id: int, current: CurrentUser, session: Database) -> NativeTemplateReplay:
    try:
        return replay_template_mtm(session, deal_id, run_id, current)
    except ValueError as exc:
        _fail(exc)
