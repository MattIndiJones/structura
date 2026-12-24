"""Capability discovery and read-only stress replay of one archived fund close."""
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import Field
from sqlmodel import select

from .fund_access import Current, Database, read_fund
from .fund_contracts import FundInput
from ..db.fund_models import FundPublication, FundRun
from ..services.fund_native_stress import NATIVE_BPS_RANGE
from ..services.fund_stress import FX_RANGE, MAX_OVERRIDES, SPOT_RANGE, VOL_RANGE, FundStress, StressCapacityError, StressScenario


router = APIRouter(prefix="/api/funds", tags=["funds"])

SpotPct = Annotated[float, Field(ge=SPOT_RANGE[0], le=SPOT_RANGE[1])]
VolPoints = Annotated[float, Field(ge=VOL_RANGE[0], le=VOL_RANGE[1])]
FxPct = Annotated[float, Field(ge=FX_RANGE[0], le=FX_RANGE[1])]
FxCurrency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
NativeBps = Annotated[float, Field(ge=NATIVE_BPS_RANGE[0], le=NATIVE_BPS_RANGE[1])]


class UnderlyingStress(FundInput):
    ticker: Annotated[str, Field(min_length=1, max_length=80)]
    spot_pct: SpotPct | None = None
    vol_points: VolPoints | None = None


class StressRequest(FundInput):
    spot_pct: SpotPct = 0
    vol_points: VolPoints = 0
    overrides: Annotated[list[UnderlyingStress], Field(max_length=MAX_OVERRIDES)] = Field(default_factory=list)
    include_mono_shocks: bool = False
    fx_shocks: Annotated[dict[FxCurrency, FxPct], Field(max_length=MAX_OVERRIDES)] = Field(default_factory=dict)
    rates_curve_bps: NativeBps = 0
    credit_spread_bps: NativeBps = 0


class PositionGreeksRequest(StressRequest):
    portfolio_id: Annotated[int, Field(gt=0)]
    position_key: Annotated[str, Field(min_length=1, max_length=160)]


def _read_basis(session, current, fund_id, run_id):
    fund = read_fund(session, fund_id, current)
    run = session.get(FundRun, run_id)
    if run is None or run.fund_id != fund.id:
        raise HTTPException(404, "Arrêté introuvable.")
    if run.mode != "close" or run.status != "COMPLETE" or not run.result_json:
        raise HTTPException(409, "Choisissez un arrêté terminé. Le rejeu utilise exclusivement sa photographie archivée.")
    publication = session.exec(select(FundPublication).where(
        FundPublication.fund_id == fund.id, FundPublication.run_id == run.id, FundPublication.as_of_date == run.as_of_date,
    )).first()
    try:
        return FundStress(run, publication)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{fund_id}/runs/{run_id}/stress-scenarios")
def stress_capabilities(fund_id: int, run_id: int, current: Current, session: Database):
    return _read_basis(session, current, fund_id, run_id).capabilities()


@router.post("/{fund_id}/runs/{run_id}/stress-scenarios")
def simulate_stress(fund_id: int, run_id: int, body: StressRequest, current: Current, session: Database):
    basis = _read_basis(session, current, fund_id, run_id)
    try:
        scenario = StressScenario(**body.model_dump())
        cells, prepared = basis.prepare(session, scenario)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    # Prepared jobs contain plain JSON data. Release the database before the numerical replay.
    session.rollback()
    try:
        return basis.run(scenario, cells, prepared)
    except StressCapacityError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@router.post("/{fund_id}/runs/{run_id}/stress-scenarios/position-greeks")
def stress_position_greeks(fund_id: int, run_id: int, body: PositionGreeksRequest,
                           current: Current, session: Database):
    basis = _read_basis(session, current, fund_id, run_id)
    try:
        scenario = StressScenario(**body.model_dump(exclude={"portfolio_id", "position_key"}))
        prepared = basis.prepare_position_greeks(session, scenario, body.portfolio_id, body.position_key)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if prepared is None:
        raise HTTPException(404, "Position absente de cet arrêté.")
    cells, plan = prepared
    session.rollback()
    try:
        return basis.position_greeks(scenario, cells, plan)
    except StressCapacityError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
