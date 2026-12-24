"""Stream a published fund P&L explanation without touching archived results."""

import json
import logging
from threading import BoundedSemaphore
from time import monotonic
from typing import Annotated

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import Field

from .fund_access import Current, Database, read_fund
from .fund_contracts import FundInput
from ..db.fund_models import FundPublication, FundRun
from ..services.fund_pnl_explain import ExplainInterrupted, ExplainPositionNotFound, prepare_pnl_explain


router = APIRouter(prefix="/api/funds", tags=["funds"])
logger = logging.getLogger(__name__)
_SLOT = BoundedSemaphore(1)
_TIMEOUT_SECONDS = 600


class ExplainScope(FundInput):
    position_key: Annotated[str, Field(min_length=1, max_length=160)] | None = None


def _encoded(event):
    return json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n"


@router.post("/{fund_id}/publications/{publication_id}/pnl-explain")
def explain_publication(fund_id: int, publication_id: int, request: Request, current: Current, session: Database,
                        body: ExplainScope | None = None):
    fund = read_fund(session, fund_id, current)
    publication = session.get(FundPublication, publication_id)
    if publication is None or publication.fund_id != fund.id:
        raise HTTPException(404, "Arrêté publié introuvable.")
    run = session.get(FundRun, publication.run_id)
    if (run is None or run.fund_id != fund.id or run.as_of_date != publication.as_of_date
            or run.portfolio_id is not None or run.mode != "close" or run.status != "COMPLETE"):
        raise HTTPException(409, "L’arrêté publié ne référence pas une clôture consolidée exploitable.")
    try:
        explanation = prepare_pnl_explain(session, publication, run, body.position_key if body else None)
    except ExplainPositionNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    # The stream consumes ordinary Python data; the read transaction ends here.
    session.rollback()

    async def stream():
        if not _SLOT.acquire(blocking=False):
            yield _encoded({"type": "error", "status": 429,
                            "detail": "Une explication du P&L est déjà en cours. Réessayez à sa fin."})
            return
        sentinel = object()
        deadline = monotonic() + _TIMEOUT_SECONDS
        iterator = explanation.events(should_stop=lambda: monotonic() >= deadline)
        try:
            while not await request.is_disconnected():
                # The default non-abandoning thread call retains the calculation
                # slot until the current position stops using the valuation engine.
                event = await anyio.to_thread.run_sync(lambda: next(iterator, sentinel))
                if event is sentinel:
                    break
                yield _encoded(event)
        except ExplainInterrupted:
            yield _encoded({"type": "error", "status": 504,
                            "detail": "Le rejeu a dépassé son temps de calcul. Sélectionnez un deal."})
        except Exception:
            logger.exception("Archived fund P&L explanation failed: fund=%s publication=%s", fund_id, publication_id)
            yield _encoded({"type": "error", "detail": "Erreur pendant le rejeu de l’arrêté. Consultez le journal serveur."})
        finally:
            iterator.close()
            _SLOT.release()

    return StreamingResponse(stream(), media_type="application/x-ndjson", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no",
    })
