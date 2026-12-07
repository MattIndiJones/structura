"""A campaign budget, derived-cache retention and execution evidence."""

from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.api.hedge_studies import create_run
from backend.app.core.compute_budget import BATCH_ABSOLUTE_WORK_LIMIT, ensure_budget
from backend.app.core.hedge_budget import estimate_hedge_campaign
from backend.app.core.hedge_pricing import PriceCache
from backend.app.db.models import HedgePriceRecord
from backend.app.services.hedge_studies import BACKTEST_ENGINE_FILES, backtest_fingerprint, trim_mark_cache
from backend.tests.integrity_fixtures import seeded_session
from backend.tests.test_hedge_studies import study


def test_campaign_estimate_counts_horizon_emissions_and_stresses():
    single = study(launches=["2024-01-02"], end_date="2024-09-01")
    campaign = study(launches=["2024-01-02", "2024-01-03"], end_date="2024-09-01", book=True)
    diagnostics = campaign.model_copy(update={"compute_pnl_explain": True, "compute_fixing_stress": True})
    assert estimate_hedge_campaign(single).repricings > 100
    assert estimate_hedge_campaign(campaign).work_units > 2 * estimate_hedge_campaign(single).work_units
    assert estimate_hedge_campaign(diagnostics).work_units > estimate_hedge_campaign(campaign).work_units
    large = study(tickers=["TEST.PA", "EXAMPLE.PA"], launches=[date(2020, 1, n) for n in range(1, 25)],
                  end_date="2026-01-01", paths=32768, grid=208, book=True,
                  terms={"months": 60}, compute_pnl_explain=True)
    with pytest.raises(ValueError, match="coût estimé"):
        ensure_budget(estimate_hedge_campaign(large), work_limit=BATCH_ABSOLUTE_WORK_LIMIT)


def test_mark_cache_retention_is_per_owner_and_prefers_current_generation():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with seeded_session(engine, SimpleNamespace(id=1), SimpleNamespace(id=2)) as session:
        for owner, key in [(1, "current/a"), (1, "previous/b"), (1, "current/c"), (2, "previous/b")]:
            session.add(HedgePriceRecord(owner_id=owner, key=key, payload="{}"))
        session.commit()
        trim_mark_cache(session, 1, "current", limit=2)
    with Session(engine) as session:
        assert {(row.owner_id, row.key) for row in session.exec(select(HedgePriceRecord))} == {
            (1, "current/a"), (1, "current/c"), (2, "previous/b"),
        }


def test_book_is_part_of_the_replay_identity():
    assert "hedge_book.py" in BACKTEST_ENGINE_FILES
    cache = PriceCache()
    assert backtest_fingerprint(cache) != cache.implementation


@pytest.mark.parametrize("changes, reason", [
    ({"market": {"rate_volatility": .01}}, "Hull–White"),
    ({"rules": [{"name": "Vega", "vega_days": 5, "option_months": 1, "roll_days": 60}]}, "roll"),
    ({"option_execution": "quotes", "option_quotes": [
        {"ticker": "OTHER.PA", "date": "2024-01-03", "expiry": "2024-05-01", "strike": 100,
         "kind": "put", "bid": 2, "ask": 3},
    ]}, "Aucune cotation"),
])
def test_submission_rejects_non_executable_option_conventions(changes, reason):
    payload = {"rules": [{"name": "Vega", "vega_days": 5}]}
    payload.update(changes)
    with pytest.raises(HTTPException) as error:
        create_run(study(**payload), None, None)
    assert error.value.status_code == 422
    assert reason in error.value.detail
