"""Read-only proposals and hedge simulations against published fund snapshots."""
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field

from .fund_access import Current, Database, read_fund
from .fund_contracts import FundInput
from ..db.fund_models import FundPublication, FundRun
from ..services.fund_hedges import MAX_HEDGE_UNITS, HedgeBasis


router = APIRouter(prefix="/api/funds", tags=["funds"])


class HedgeRequest(FundInput):
    portfolio_id: int
    ticker: Annotated[str, Field(min_length=1, max_length=80)]
    hedge_type: Literal["spot", "overlay"]
    side: Literal["BUY", "SELL"]
    units: Annotated[int, Field(strict=True, gt=0, le=MAX_HEDGE_UNITS)]
    fee_bps: Annotated[float, Field(ge=0, le=10_000)] = 0
    funding_bps: Annotated[float, Field(ge=0, le=10_000)] = 0
    horizon_days: Annotated[int, Field(strict=True, ge=0, le=366)] = 0


def _read_basis(session, current, fund_id, publication_id):
    fund = read_fund(session, fund_id, current)
    publication = session.get(FundPublication, publication_id)
    if publication is None or publication.fund_id != fund.id:
        raise HTTPException(404, "Arrêté publié introuvable.")
    run = session.get(FundRun, publication.run_id)
    if (run is None or run.fund_id != fund.id or run.as_of_date != publication.as_of_date
            or run.portfolio_id is not None or run.mode != "close" or run.status != "COMPLETE"):
        raise HTTPException(409, "L’arrêté publié ne référence pas une clôture consolidée exploitable.")
    try:
        return HedgeBasis(session, publication, run)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{fund_id}/publications/{publication_id}/hedges")
def list_hedges(fund_id: int, publication_id: int, current: Current, session: Database):
    return _read_basis(session, current, fund_id, publication_id).proposals()


@router.post("/{fund_id}/publications/{publication_id}/hedges/simulate")
def simulate_hedge(fund_id: int, publication_id: int, body: HedgeRequest, current: Current, session: Database):
    basis = _read_basis(session, current, fund_id, publication_id)
    inputs = body.model_dump()
    inputs["ticker"] = body.ticker.upper()
    try:
        return basis.simulate(**inputs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
