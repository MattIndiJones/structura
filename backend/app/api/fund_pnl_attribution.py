"""Archived contribution drilldown for an exact publication and comparison."""
from fastapi import APIRouter, HTTPException

from .fund_access import Current, Database, read_fund
from ..db.fund_models import FundPublication, FundRun
from ..services.fund_pnl_attribution import pnl_attribution


router = APIRouter(prefix="/api/funds", tags=["funds"])


@router.get("/{fund_id}/publications/{publication_id}/pnl-attribution")
def get_pnl_attribution(fund_id: int, publication_id: int, current: Current, session: Database):
    fund = read_fund(session, fund_id, current)
    publication = session.get(FundPublication, publication_id)
    if publication is None or publication.fund_id != fund.id:
        raise HTTPException(404, "Arrêté publié introuvable.")
    run = session.get(FundRun, publication.run_id)
    if (run is None or run.fund_id != fund.id or run.as_of_date != publication.as_of_date
            or run.portfolio_id is not None or run.mode != "close" or run.status != "COMPLETE"):
        raise HTTPException(409, "L’arrêté publié ne référence pas une clôture consolidée exploitable.")
    return pnl_attribution(session, publication, run)
