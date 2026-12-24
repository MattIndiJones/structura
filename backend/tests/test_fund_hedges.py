"""Hedge analysis reads published positions and never books the simulation."""
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func
from sqlmodel import SQLModel, Session, create_engine, select

from backend.app.api.auth import _make_token
from backend.app.api.fund_hedges import router
from backend.app.core.valuation_context import canonical_fingerprint, canonical_json
from backend.app.db.database import get_session
from backend.app.db.fund_models import Fund, FundCashMovement, FundEquityTrade, FundPublication, FundRun
from backend.app.db.models import Deal, Entity, Portfolio, User, ValuationRun


DAY = date(2026, 12, 18)
TICKER = "SAN.PA"


@pytest.fixture
def hedge_book(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'hedge-recipe.db').as_posix()}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        entities = [Entity(name="Hedge recipe"), Entity(name="Outside scope")]
        session.add_all(entities)
        session.flush()
        users = [User(username=f"hedge-test-{i}", email=f"hedge-{i}@example.test", password_hash="recipe",
                      role="organization_admin", entity_id=entity.id)
                 for i, entity in enumerate(entities)]
        session.add_all(users)
        session.flush()
        owner, outside = users
        fund = Fund(name="Hedge recipe", entity_id=owner.entity_id, owner_id=owner.id,
                    currency="EUR", timezone="Europe/Paris", cutoff_time="17:30")
        pockets = [Portfolio(name=name, user_id=owner.id, entity_id=owner.entity_id) for name in ("Spot", "Notes")]
        deal = Deal(reference="HEDGE-STRUCTURED", user_id=owner.id, entity_id=owner.entity_id, nominal=10_000)
        session.add_all([fund, deal, *pockets])
        session.flush()
        market_context = {"T_elapsed": 0.1, "valuation_context": {"underlyings": [
            {"ticker": TICKER, "ccy": "EUR", "asset_class": "equity"}]}}
        mark = ValuationRun(deal_id=deal.id, user_id=owner.id, context_json=canonical_json(market_context),
                            context_hash=canonical_fingerprint(market_context))
        session.add(mark)
        session.flush()
        fixture = SimpleNamespace(engine=engine, fund=fund.id, user=owner.id,
                                  pockets=[p.id for p in pockets], deal=deal.id, mark=mark.id,
                                  context_hash=mark.context_hash)
        fixture.headers = [
            {"Authorization": "Bearer " + _make_token(u.id, u.role, u.entity_id, auth_version=u.auth_version)}
            for u in (owner, outside)
        ]
        session.commit()

    def sessions():
        with Session(engine) as session:
            yield session

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = sessions
    try:
        with TestClient(app, headers=fixture.headers[0]) as client:
            fixture.client = client
            yield fixture
    finally:
        engine.dispose()


def _cash_row(portfolio_id, *, balance=1_000, entries=(), currency="EUR"):
    return {
        "portfolio_id": portfolio_id, "currency": currency, "balance": balance,
        "projected": balance + sum(amount for _, amount in entries),
        "obligations": [{"portfolio_id": portfolio_id, "currency": currency, "due_date": day, "amount": amount}
                        for day, amount in entries],
    }


def _publish(book, *, deal_delta=140, direct=True, deal_spot=100, observed=None, partial_scenario=False,
             legacy_missing=False, provider="SYNTHETIC_SCENARIO", price_type="UNADJUSTED_CLOSE", cash=None):
    first, second = book.pockets
    day = DAY.isoformat()
    cohort = observed or day
    positions = [{
        "kind": "DEAL", "position_key": f"deal:{book.deal}", "portfolio_id": second, "deal_id": book.deal,
        "currency": "EUR", "internal_evidence": {
            "run_id": book.mark, "contract_version": 1, "context_hash": book.context_hash, "valuation_date": day,
            "market": {"observations": [{"ticker": TICKER, "effective_spot": deal_spot}], "market_used": {"data": {
                "contractual_history": {"provider": provider, "price_type": price_type,
                                        "adjusted": False, "effective_dates": {TICKER: cohort}}}}},
        },
    }]
    delta_rows = [{"portfolio_id": second, "position_key": f"deal:{book.deal}", "value": deal_delta}]
    stress_rows = [{"portfolio_id": second, "position_key": f"deal:{book.deal}", "value": -1_000}]
    if direct:
        spot_key = f"equity:{TICKER}"
        positions.append({"kind": "EQUITY", "position_key": spot_key, "portfolio_id": first, "instrument": TICKER,
                          "currency": "EUR", "quantity": 10.5, "mtm_local": 1_050,
                          "internal_evidence": {"qualified": True, "observation_date": day, "currency": "EUR",
                                                "currency_evidence": "EUR", "provider": "FIXTURE", "source": "MARKET_HISTORY"}})
        delta_rows.append({"portfolio_id": first, "position_key": spot_key, "value": 10.5})
        stress_rows.append({"portfolio_id": first, "position_key": spot_key, "value": -105})
    snapshot = {
        "as_of": day, "currency": "EUR", "totals": {"nav": 12_000}, "positions": positions,
        "portfolios": [{"id": first, "name": "Spot"}, {"id": second, "name": "Notes"}],
        "portfolio_statuses": [{"portfolio_id": first, "nav": 2_000}, {"portfolio_id": second, "nav": 10_000}],
        "cash": cash if cash is not None else [_cash_row(first, entries=[("2026-12-22", -500)])],
        "risk_by_factor": [{"factor": TICKER, "measure": "delta", "unit": "+1 % spot", "label": "Sanofi",
                            "net": sum(r["value"] for r in delta_rows), "contributors": delta_rows,
                            "status": "PARTIAL" if legacy_missing else "COMPLETE",
                            "missing": ["legacy-unassigned"] if legacy_missing else []}],
        "scenarios": [{"key": "equity_down", "spot": -.10, "label": "Down", "contributors": stress_rows,
                       "missing": [{"portfolio_id": second}] if partial_scenario else []}],
    }
    with Session(book.engine) as session:
        run = FundRun(fund_id=book.fund, as_of_date=DAY, scope_key=day, context_hash=canonical_fingerprint(snapshot),
                      context_json="{}", result_json=canonical_json(snapshot), status="COMPLETE", created_by=book.user)
        session.add(run)
        session.flush()
        publication = FundPublication(fund_id=book.fund, run_id=run.id, as_of_date=DAY, version=1, published_by=book.user)
        session.add(publication)
        session.commit()
        return f"/api/funds/{book.fund}/publications/{publication.id}/hedges"


def _simulate(book, endpoint, **changes):
    parameters = {"portfolio_id": book.pockets[0], "ticker": TICKER, "hedge_type": "overlay", "side": "SELL", "units": 150}
    return book.client.post(endpoint + "/simulate", json={**parameters, **changes})


def test_archived_overlay_sizes_consolidated_exposure_and_keeps_gross_risk(hedge_book):
    path = _publish(hedge_book)
    reply = hedge_book.client.get(path)
    assert reply.status_code == 200
    proposal = next(item for item in reply.json()["candidates"]
                    if item["portfolio_id"] == hedge_book.pockets[0] and item["hedge_type"] == "overlay")
    assert (proposal["net_delta"], proposal["portfolio_net_delta"], proposal["usage"]) == (150.5, 10.5, "UAT_ONLY")
    assert (proposal["side"], proposal["default_units"], proposal["residual_delta"]) == ("SELL", 150, 0.5)
    assert proposal["quote"]["archive_ids"] == [hedge_book.mark]
    reply = _simulate(hedge_book, path, fee_bps=5, funding_bps=100, horizon_days=10)
    assert reply.status_code == 200
    outcome = reply.json()
    assert outcome["delta"]["fund"]["net_after"] == .5
    assert outcome["delta"]["fund"]["gross_after"] == 300.5
    assert outcome["delta"]["portfolio"]["net_after"] == -139.5
    assert outcome["scenarios"][0]["fund"]["before"] == -1_105
    assert outcome["scenarios"][0]["fund"]["impact"] == 1_500
    assert outcome["scenarios"][0]["fund"]["after"] == 395
    assert outcome["trade"]["cash_after"] is None
    assert outcome["trade"]["total_cost"] == pytest.approx(7.5 + 150 / 365 * 10)
    assert hedge_book.client.get(path, headers=hedge_book.headers[1]).status_code == 404
    assert _simulate(hedge_book, path, units=20.25).status_code == 422
    with Session(hedge_book.engine) as session:
        for model in (FundEquityTrade, FundCashMovement):
            assert session.exec(select(func.count()).select_from(model)).one() == 0
        for model in (FundRun, FundPublication):
            assert session.exec(select(func.count()).select_from(model)).one() == 1


def test_spot_sale_cannot_exceed_held_shares_and_buy_respects_cash(hedge_book):
    path = _publish(hedge_book)
    assert _simulate(hedge_book, path, hedge_type="spot", units=11).status_code == 422
    bought = _simulate(hedge_book, path, hedge_type="spot", side="BUY", units=5, fee_bps=1)
    assert bought.status_code == 422
    response = _simulate(hedge_book, path, hedge_type="spot", units=10)
    assert response.status_code == 200
    sold = response.json()
    assert sold["delta"]["fund"]["net_after"] == sold["delta"]["fund"]["gross_after"] == 140.5
    assert sold["trade"]["cash_before"] == 1_000 and sold["trade"]["cash_after"] == 2_000
    assert _simulate(hedge_book, path, hedge_type="spot", portfolio_id=hedge_book.pockets[1], units=1).status_code == 422


@pytest.mark.parametrize("receipt_date", ["2026-12-21", "2026-12-22"])
def test_spot_buy_uses_archived_cash_trough_before_receipts_and_initial_fees(hedge_book, receipt_date):
    spot, notes = hedge_book.pockets
    cash = [
        _cash_row(spot, entries=[(receipt_date, 800), ("2026-12-21", -800)]),
        _cash_row(notes, entries=[("2026-12-21", -50_000)]),
        _cash_row(spot, currency="USD", entries=[("2026-12-21", -50_000)]),
    ]
    path = _publish(hedge_book, deal_delta=-140, provider="MARKET_FEED", cash=cash)
    proposal = next(item for item in hedge_book.client.get(path).json()["candidates"]
                    if item["portfolio_id"] == spot and item["hedge_type"] == "spot")
    assert (proposal["side"], proposal["default_units"], proposal["max_units"]) == ("BUY", 2, 2)
    assert proposal["cash_capacity"] == {
        "currency": "EUR", "settlement_date": "2026-12-18",
        "minimum_balance": 200, "minimum_date": "2026-12-21",
    }

    over = _simulate(hedge_book, path, hedge_type="spot", side="BUY", units=3)
    assert over.status_code == 422 and "21/12/2026" in over.json()["detail"]
    with_fee = _simulate(hedge_book, path, hedge_type="spot", side="BUY", units=2, fee_bps=1)
    assert with_fee.status_code == 422 and "1 titre" in with_fee.json()["detail"]

    accepted = _simulate(hedge_book, path, hedge_type="spot", side="BUY", units=2).json()["trade"]
    assert (accepted["cash_before"], accepted["cash_after"]) == (1_000, 800)
    assert accepted["cash_capacity"]["minimum_balance_after"] == 0
    accepted_with_fee = _simulate(hedge_book, path, hedge_type="spot", side="BUY", units=1, fee_bps=100).json()["trade"]
    assert accepted_with_fee["cash_after"] == 899
    assert accepted_with_fee["cash_capacity"]["minimum_balance_after"] == 99


def test_unknown_or_due_receipts_are_excluded_and_due_debits_are_reserved(hedge_book):
    cash = [_cash_row(hedge_book.pockets[0], entries=[
        ("2026-12-17", 500), ("2026-12-18", 500), (None, 500),
        ("2026-12-17", -200), ("2026-12-18", -100), (None, -200),
        ("2026-12-21", 800), ("2026-12-22", -700),
    ])]
    path = _publish(hedge_book, deal_delta=-140, provider="MARKET_FEED", cash=cash)
    result = _simulate(hedge_book, path, hedge_type="spot", side="BUY", units=5)
    assert result.status_code == 200 and result.json()["trade"]["cash_capacity"] == {
        "currency": "EUR", "settlement_date": "2026-12-18",
        "minimum_balance": 500, "minimum_date": "2026-12-18", "minimum_balance_after": 0,
    }
    assert _simulate(hedge_book, path, hedge_type="spot", side="BUY", units=6).status_code == 422


def test_an_old_aggregate_cash_row_cannot_finance_a_new_spot_purchase(hedge_book):
    spot = hedge_book.pockets[0]
    cash = [{"portfolio_id": spot, "currency": "EUR", "balance": 1_000, "projected": 500}]
    path = _publish(hedge_book, deal_delta=-140, provider="MARKET_FEED", cash=cash)
    proposal = next(item for item in hedge_book.client.get(path).json()["candidates"]
                    if item["portfolio_id"] == spot and item["hedge_type"] == "spot")
    assert (proposal["status"], proposal["max_units"]) == ("UNAVAILABLE", 0)
    assert proposal["cash_capacity"]["minimum_balance"] is None
    assert _simulate(hedge_book, path, hedge_type="spot", side="BUY", units=1).status_code == 422
    assert _simulate(hedge_book, path, hedge_type="spot", side="SELL", units=1).status_code == 200


@pytest.mark.parametrize("provider,eligible", [("SYNTHETIC_SCENARIO", True), ("MARKET_FEED", False)])
def test_synthetic_raw_close_can_only_support_a_test_overlay(hedge_book, provider, eligible):
    endpoint = _publish(hedge_book, direct=False, provider=provider, price_type="SYNTHETIC_RAW_CLOSE")
    candidates = hedge_book.client.get(endpoint).json()["candidates"]
    overlay = next(item for item in candidates if item["hedge_type"] == "overlay")
    assert all(item["status"] == "UNAVAILABLE" for item in candidates if item["hedge_type"] == "spot")
    if eligible:
        assert overlay["quote"]["synthetic"] and overlay["usage"] == "UAT_ONLY"
        assert overlay["status"] == "AVAILABLE"
    else:
        assert overlay["status"] == "UNAVAILABLE" and overlay["quote"] is None


def test_short_delta_suggests_buy_and_partial_stress_retains_unknown_total(hedge_book):
    path = _publish(hedge_book, deal_delta=-120, direct=False, partial_scenario=True)
    candidates = hedge_book.client.get(path).json()["candidates"]
    proposal = next(item for item in candidates if item["hedge_type"] == "overlay")
    assert (proposal["side"], proposal["default_units"], proposal["held_shares"]) == ("BUY", 120, 0)
    reply = _simulate(hedge_book, path, side="BUY", units=120)
    assert reply.status_code == 200
    scenario = reply.json()["scenarios"][0]
    assert scenario["fund"]["status"] == "PARTIAL"
    assert scenario["fund"]["before"] is None and scenario["fund"]["after"] is None
    assert scenario["fund"]["impact"] == -1_200
    assert scenario["portfolio"]["before"] is None and scenario["portfolio"]["after"] is None
    assert _simulate(hedge_book, path, hedge_type="spot", units=1).status_code == 422


def test_unassigned_legacy_missing_factor_blocks_pocket_and_fund_residual(hedge_book):
    path = _publish(hedge_book, legacy_missing=True)
    candidates = hedge_book.client.get(path).json()["candidates"]
    assert all(c["portfolio_net_delta"] is None and c["default_units"] is None for c in candidates)
    reply = _simulate(hedge_book, path, units=1)
    assert reply.status_code == 200
    outcome = reply.json()["delta"]
    assert outcome["fund"]["net_after"] is None and outcome["portfolio"]["net_after"] is None
    assert outcome["portfolio"]["hedge_delta"] == -1


@pytest.mark.parametrize("direct,spot,observed", [(True, 101, None), (False, 100, "2026-12-17")])
def test_disagreeing_or_stale_quote_cannot_size_a_hedge(hedge_book, direct, spot, observed):
    path = _publish(hedge_book, direct=direct, deal_spot=spot, observed=observed)
    candidates = hedge_book.client.get(path).json()["candidates"]
    assert {candidate["status"] for candidate in candidates} == {"UNAVAILABLE"}
    assert all(candidate["quote"] is None and candidate["default_units"] is None for candidate in candidates)
    assert _simulate(hedge_book, path, units=1).status_code == 422
