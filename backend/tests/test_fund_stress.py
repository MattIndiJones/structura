"""Custom stress reprices only exact archived contexts and preserves partial results."""
from datetime import date
from math import fsum
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func
from sqlmodel import SQLModel, Session, create_engine, select

from backend.app.api.auth import _make_token
from backend.app.api.fund_stress import router
from backend.app.core.valuation_context import canonical_fingerprint, canonical_json
from backend.app.db.database import get_session
from backend.app.db.fund_models import Fund, FundCashMovement, FundEquityTrade, FundPublication, FundRun
from backend.app.db.models import Deal, Entity, Portfolio, User, ValuationRun
from backend.app.services import fund_stress


DAY = date(2026, 12, 18)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'stress-recipe.db').as_posix()}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        entities = [Entity(name="Stress fixture"), Entity(name="Outside scope")]
        session.add_all(entities)
        session.flush()
        users = [User(username=f"stress-user-{i}", email=f"stress-{i}@example.test", password_hash="recipe",
                      role="organization_admin", entity_id=entity.id)
                 for i, entity in enumerate(entities)]
        session.add_all(users)
        session.flush()
        owner, outside = users
        fund = Fund(name="Stress recipe", entity_id=owner.entity_id, owner_id=owner.id,
                    currency="EUR", timezone="Europe/Paris", cutoff_time="17:30")
        pockets = [Portfolio(name=name, user_id=owner.id, entity_id=owner.entity_id) for name in ("Structures", "Spot")]
        deal = Deal(reference="BASKET-STRUCTURED", user_id=owner.id, entity_id=owner.entity_id, nominal=1_000)
        session.add_all([fund, deal, *pockets])
        session.flush()
        fixture = SimpleNamespace(engine=engine, fund=fund.id, user=owner.id, deal=deal.id, pockets=[p.id for p in pockets],
                                  calls=[])
        fixture.headers = [
            {"Authorization": "Bearer " + _make_token(u.id, u.role, u.entity_id, auth_version=u.auth_version)}
            for u in (owner, outside)
        ]
        session.commit()

    def sessions():
        with Session(engine) as session:
            yield session

    def price(cells):
        fixture.calls.append(cells)
        values = {}
        for job, input_ in cells:
            s1, s2 = (value - 1 for value in input_.get("spot_mult", (1, 1)))
            values[job] = 1 + fsum((s1, s2, 5 * s1 * s2, *input_.get("vol_add", (0, 0))))
        return values

    monkeypatch.setattr(fund_stress, "_run_cells", price)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = sessions
    try:
        with TestClient(app, headers=fixture.headers[0]) as client:
            fixture.client = client
            yield fixture
    finally:
        engine.dispose()


def _close(desk, *, archive_base=1, native=False, sole_pocket=False, direction=1, initial_fixing=False,
           risk_factors=None, prepare_snapshot=None):
    basket, stock = desk.pockets
    underlyings = [{"ticker": TICKER, "name": name, "ccy": "EUR", "asset_class": "equity", "spot": spot}
                   for TICKER, name, spot in [("SAN.PA", "Sanofi", 100), ("AIR.PA", "Airbus", 125)]]
    market = {"T_elapsed": -0.1 if initial_fixing else 0.1, "norm_spots": [1, 1], "settlement_ccy": "EUR",
              "valuation_context": {"underlyings": underlyings, "model": "heston", "T": 1, "N": 6000, "seed": 42}}
    observations = [{"name": item["name"], "ticker": item["ticker"], "effective_spot": item["spot"]} for item in underlyings]
    with Session(desk.engine) as session:
        archive = ValuationRun(deal_id=desk.deal, user_id=desk.user, context_json=canonical_json(market),
                               context_hash=canonical_fingerprint(market), market_data_json=canonical_json({"observations": observations}),
                               result_json=canonical_json({"valuation_date": DAY.isoformat(), "mtm": archive_base}))
        session.add(archive)
        session.flush()
        positions = [{"position_key": f"deal:{desk.deal}", "kind": "DEAL", "instrument": "Phoenix",
                      "reference": "BASKET-STRUCTURED", "name": "Basket", "portfolio_id": basket, "deal_id": desk.deal,
                      "mtm": direction * 1_000, "currency": "EUR", "quantity": direction * 1_000, "underlyings": underlyings,
                      "internal_evidence": {"run_id": None if native else archive.id, "contract_version": 1,
                                            "valuation_date": DAY.isoformat(), "context_hash": archive.context_hash}}]
        portfolios = [{"id": basket, "name": "Structures"}]
        pocket_status = [{"portfolio_id": basket, "nav": 2_000 + direction * 1_000}]
        if not sole_pocket:
            portfolios.append({"id": stock, "name": "Spot"})
            pocket_status.append({"portfolio_id": stock, "nav": 200})
            positions.append({"position_key": "equity:SAN.PA", "kind": "EQUITY", "instrument": "SAN.PA",
                              "reference": "SAN.PA", "name": "Sanofi", "portfolio_id": stock, "deal_id": None,
                              "mtm": 200, "currency": "EUR", "quantity": 2, "underlyings": [underlyings[0]]})
        snapshot = {"as_of": DAY.isoformat(), "currency": "EUR", "positions": positions, "portfolios": portfolios,
                    "portfolio_statuses": pocket_status, "totals": {"nav": sum(row["nav"] for row in pocket_status)},
                    "risk_by_factor": risk_factors or []}
        if prepare_snapshot:
            prepare_snapshot(snapshot)
        run = FundRun(fund_id=desk.fund, portfolio_id=basket if sole_pocket else None, as_of_date=DAY,
                      scope_key=DAY.isoformat(), status="COMPLETE", context_hash="archive-stress-fixture",
                      context_json="{}", result_json=canonical_json(snapshot), created_by=desk.user)
        session.add(run)
        session.flush()
        if not sole_pocket:
            session.add(FundPublication(fund_id=desk.fund, run_id=run.id, as_of_date=DAY, version=1, published_by=desk.user))
        session.commit()
        return f"/api/funds/{desk.fund}/runs/{run.id}/stress-scenarios"


def _simulate(desk, path, **parameters):
    response = desk.client.post(path, json=parameters)
    assert response.status_code == 200, response.text
    return response.json()


def test_joint_repricing_and_independent_mono_shocks_include_interaction(desk):
    path = _close(desk)
    capabilities = desk.client.get(path).json()
    assert capabilities["context"]["version"] == 1
    assert [(r["ticker"], r["positions_count"]) for r in capabilities["underlyings"]] == [("AIR.PA", 1), ("SAN.PA", 2)]
    stress = _simulate(desk, path, spot_pct=-10, vol_points=5, include_mono_shocks=True)
    assert len(desk.calls[0]) == 4
    assert stress["totals"]["pnl"] == pytest.approx(-70)
    assert stress["totals"]["gross_pnl"] == pytest.approx(70)
    assert stress["totals"]["stressed_nav"] == pytest.approx(3_130)
    assert [row["pnl"] for row in stress["portfolios"]] == pytest.approx([-50, -20])
    product, equity = stress["positions"]
    assert [row["mono_pnl"] for row in product["underlyings"]] == pytest.approx([-50, -50])
    assert product["interaction_pnl"] == pytest.approx(50)
    assert product["underlyings"][0]["vol_scope"] == "INDEPENDENT_SPOT_LEG"
    assert equity["underlyings"][0]["vol_scope"] == "NONE" and equity["underlyings"][0]["vol_points"] == 0
    assert equity["explain"]["delta_pnl"] == -20 and equity["explain"]["gamma_pnl"] == 0
    assert equity["explain"]["vega_pnl"] == 0 and equity["explain"]["residual_pnl"] == 0
    assert desk.client.get(path, headers=desk.headers[1]).status_code == 404
    with Session(desk.engine) as session:
        for model in (FundCashMovement, FundEquityTrade):
            assert session.exec(select(func.count()).select_from(model)).one() == 0
        for model in (FundRun, FundPublication, ValuationRun):
            assert session.exec(select(func.count()).select_from(model)).one() == 1


def test_fx_stress_values_foreign_equity_claim_and_cash_in_eur(desk):
    pocket = desk.pockets[1]

    def multicurrency_snapshot(snapshot):
        usd = snapshot["positions"][1]
        usd.update(currency="USD")
        structure = snapshot["positions"][0]
        snapshot["positions"].append({
            "position_key": "claim:USD", "kind": "DEAL", "currency": "USD",
            "portfolio_id": pocket, "mtm": 80, "reference": "Créance USD",
        })
        snapshot["cash"] = [
            {"portfolio_id": pocket, "currency": "USD", "nav_amount": 40},
            {"portfolio_id": pocket, "currency": "CHF", "nav_amount": -120},
            {"portfolio_id": structure["portfolio_id"], "currency": "EUR", "nav_amount": 2000},
        ]
        snapshot["fx"] = {code: {"qualified": True, "from_ccy": code, "to_ccy": "EUR",
                                 "rate": rate, "requested_asof": DAY.isoformat()}
                          for code, rate in [("USD", .8), ("CHF", 1.2)]}

    path = _close(desk, prepare_snapshot=multicurrency_snapshot)
    assert desk.client.get(path).json()["fx_currencies"] == [
        {"currency": "CHF", "rate": 1.2}, {"currency": "USD", "rate": .8}]
    result = _simulate(desk, path, fx_shocks={"USD": 10, "CHF": -5})
    assert result["totals"]["base_nav"] == pytest.approx(3200)
    assert result["totals"]["pnl"] == result["fx_pnl"] == pytest.approx(38)
    assert result["totals"]["stressed_nav"] == pytest.approx(3238)
    assert [row["pnl"] for row in result["positions"]] == pytest.approx([0, 20, 8])
    assert [row["pnl"] for row in result["cash_fx"]] == pytest.approx([4, 6])
    assert result["explain"]["residual_pnl"] == pytest.approx(0)
    assert result["totals"]["positions_count"] == 3 and result["totals"]["cash_count"] == 2
    assert sum(row["pnl"] for row in result["portfolios"]) == pytest.approx(38)
    assert desk.client.post(path, json={"fx_shocks": {"EUR": 10}}).status_code == 422
    assert desk.client.post(path, json={"fx_shocks": {"CHF": -100}}).status_code == 422

    greek = _simulate(desk, path + "/position-greeks", fx_shocks={"USD": 10},
                      portfolio_id=pocket, position_key="equity:SAN.PA")
    delta = next(x for x in greek["underlyings"][0]["measures"] if x["measure"] == "delta")
    assert delta["base"] == pytest.approx(2)
    assert delta["stressed"] == pytest.approx(2.2)


def test_fx_stress_applies_conversion_after_local_price_change(desk):
    def dollar_equity(snapshot):
        equity = snapshot["positions"][1]
        equity.update(currency="USD")
        snapshot.update(positions=[equity], cash=[], totals={"nav": 200})
        snapshot["portfolio_statuses"][0]["nav"] = 0
        snapshot["fx"] = {"USD": {"qualified": True, "from_ccy": "USD", "to_ccy": "EUR",
                                  "rate": .8, "requested_asof": DAY.isoformat()}}

    path = _close(desk, prepare_snapshot=dollar_equity)
    result = _simulate(desk, path, spot_pct=10, fx_shocks={"USD": 10})
    row, = result["positions"]
    assert row["pnl_before_fx"] == pytest.approx(20)
    assert row["fx_pnl"] == pytest.approx(22)
    assert row["explain"]["delta_pnl"] == pytest.approx(20)
    assert result["totals"]["stressed_nav"] == pytest.approx(242)
    assert result["totals"]["pnl"] == pytest.approx(42)
    assert result["explain"]["residual_pnl"] == pytest.approx(0)


def test_individual_override_replaces_global_and_keeps_signed_notional_for_pocket_draft(desk):
    path = _close(desk, sole_pocket=True, direction=-1)
    stress = _simulate(desk, path, spot_pct=-10, vol_points=5,
                       overrides=[{"ticker": "san.pa", "spot_pct": -20, "vol_points": 0}])
    assert stress["context"]["portfolio_id"] == desk.pockets[0] and stress["context"]["publication_id"] is None
    assert stress["totals"]["pnl"] == pytest.approx(150)
    assert stress["positions"][0]["underlyings"][1]["vol_points"] == 5
    assert desk.calls[0][1][1]["spot_mult"] == [.8, .9]
    assert desk.calls[0][1][1]["vol_add"] == [0, .05]
    assert desk.client.post(path, json={"spot_pct": -100}).status_code == 422
    assert desk.client.post(path, json={"overrides": [{"ticker": "UNKNOWN", "spot_pct": 10}]}).status_code == 422
    assert desk.client.post(path, json={"overrides": [{"ticker": "AIR.PA", "spot_pct": 5},
                                                      {"ticker": "air.pa", "vol_points": 5}]}).status_code == 422


@pytest.mark.parametrize("novelty", [{"native": True}, {"archive_base": 1.02}, {"initial_fixing": True}])
def test_unsupported_positions_leave_fund_total_unqualified_but_show_usable_shocked_rows(desk, novelty):
    path = _close(desk, **novelty)
    stress = _simulate(desk, path, spot_pct=-10)
    total = stress["totals"]
    assert (total["status"], total["covered_count"], total["missing_count"]) == ("PARTIAL", 1, 1)
    assert total["pnl"] is None and total["stressed_nav"] is None and total["gross_pnl"] is None
    assert total["pnl_partial"] == -20 and total["gross_pnl_partial"] == 20
    assert stress["positions"][0]["status"] == "UNAVAILABLE" and stress["positions"][0]["stressed_mtm"] is None
    assert stress["portfolios"][1]["pnl"] == -20


def test_unshocked_and_single_ticker_have_bounded_replay_work(desk):
    path = _close(desk)
    zero = _simulate(desk, path)
    assert zero["totals"]["pnl"] == 0 and desk.calls[-1] == []
    one = _simulate(desk, path, overrides=[{"ticker": "AIR.PA", "spot_pct": -10}], include_mono_shocks=True)
    assert len(desk.calls[-1]) == 2
    assert one["positions"][0]["interaction_pnl"] == 0
    assert one["positions"][0]["pnl"] == pytest.approx(-100)
    assert one["positions"][1]["status"] == "UNCHANGED"


@pytest.mark.parametrize("missing_price", [False, True])
def test_position_greeks_reprice_around_both_markets_and_keep_co_legs(desk, monkeypatch, missing_price):
    path = _close(desk, direction=-1) + "/position-greeks"
    def nonlinear(cells):
        desk.calls.append(cells)
        values = {}
        for key, context in cells:
            x, y = (value - 1 for value in context.get("spot_mult", (1, 1)))
            a, b = context.get("vol_add", (0, 0))
            if missing_price and x == pytest.approx(.01) and y == pytest.approx(.1) and b == pytest.approx(-.05):
                values[key] = None
            else:
                values[key] = 1 + x + 2*y + 5*x*y + 4*x*x + 3*y*y + 2*a + b + 8*x*b + 6*y*a
        return values

    monkeypatch.setattr(fund_stress, "_run_cells", nonlinear)
    body = {"portfolio_id": desk.pockets[0], "position_key": f"deal:{desk.deal}",
            "overrides": [{"ticker": "AIR.PA", "spot_pct": 10, "vol_points": -5}],
            "include_mono_shocks": True}
    result = _simulate(desk, path, **body)
    assert result["position_key"] == body["position_key"] and result["portfolio_id"] == body["portfolio_id"]
    assert result["context"]["version"] == 1 and result["scenario"]["overrides"] == body["overrides"]
    assert len(desk.calls[-1]) == 26
    by_ticker = {row["ticker"]: row for row in result["underlyings"]}
    assert set(by_ticker) == {"SAN.PA", "AIR.PA"}
    for ticker, expected in {"SAN.PA": [(-10, -11), (-.4, -.4), (-20, -26)],
                             "AIR.PA": [(-20, -28.6), (-.3, -.363), (-10, -10)]}.items():
        row = by_ticker[ticker]
        partial = missing_price and ticker == "SAN.PA"
        assert row["status"] == ("PARTIAL" if partial else "COMPLETE")
        assert [leg["measure"] for leg in row["measures"]] == ["delta", "gamma", "vega"]
        assert row["measures"][2]["vega_scope"] == "INDEPENDENT_SPOT_LEG"
        for leg, (base, stressed) in zip(row["measures"], expected):
            assert leg["base"] == pytest.approx(base)
            if partial and leg["measure"] == "delta":
                assert leg["stressed"] is None and leg["change"] is None
            else:
                assert leg["stressed"] == pytest.approx(stressed)
                assert leg["change"] == pytest.approx(stressed - base)
    assert desk.client.post(path, headers=desk.headers[1], json=body).status_code == 404
    assert desk.client.post(path, json={**body, "portfolio_id": desk.pockets[1]}).status_code == 404


def test_position_greeks_cash_equity_and_unavailable_archive(desk):
    path = _close(desk, native=True) + "/position-greeks"
    overrides = [{"ticker": "SAN.PA", "spot_pct": 10, "vol_points": 5}]
    equity = _simulate(desk, path, portfolio_id=desk.pockets[1], position_key="equity:SAN.PA", overrides=overrides)
    row, = equity["underlyings"]
    assert row["status"] == "COMPLETE"
    delta, gamma, vega = row["measures"]
    assert (delta["base"], delta["stressed"], delta["change"]) == pytest.approx((2, 2.2, .2))
    assert (gamma["base"], gamma["stressed"], gamma["change"]) == (0, 0, 0)
    assert (vega["vega_scope"], vega["base"], vega["stressed"], vega["change"]) == ("NONE", None, None, None)
    unavailable = _simulate(desk, path, portfolio_id=desk.pockets[0], position_key=f"deal:{desk.deal}", overrides=overrides)
    assert all(row["status"] == "UNAVAILABLE" for row in unavailable["underlyings"])
    assert all(leg["base"] is None and leg["stressed"] is None
               for row in unavailable["underlyings"] for leg in row["measures"])


def test_position_greeks_interactive_budget(desk, monkeypatch):
    path = _close(desk)
    monkeypatch.setattr(fund_stress, "_MAX_REPRICES", 4)
    overrides = [{"ticker": "AIR.PA", "spot_pct": 10}]
    result = desk.client.post(path + "/position-greeks", json={"portfolio_id": desk.pockets[0],
                              "position_key": f"deal:{desk.deal}", "overrides": overrides})
    assert result.status_code == 422 and "budget de rejeu" in result.json()["detail"]
    assert _simulate(desk, path, overrides=overrides)["totals"]["status"] == "COMPLETE"


def test_greek_bumps_move_repeated_ticker_legs_together():
    jobs = fund_stress._Jobs()
    pairs = fund_stress._greek_bumps(jobs, {}, [(10, -5), (10, -5), (0, 0)], {0, 1}, 1)
    cells = dict(jobs.cells)
    assert cells[pairs["delta"][0]]["spot_mult"] == pytest.approx([1.111, 1.111, 1])
    assert cells[pairs["gamma"][1]]["spot_mult"] == pytest.approx([1.067, 1.067, 1])
    assert cells[pairs["vega"][0]]["vol_add"] == [-.04, -.04, 0]


def _air_risk(desk, measure, unit, values, missing=()):
    position = {"portfolio_id": desk.pockets[0], "position_key": f"deal:{desk.deal}"}
    return {"factor": "AIR.PA", "measure": measure, "unit": unit,
            "status": "PARTIAL" if missing else "COMPLETE", "missing": list(missing),
            "contributors": [{**position, "value": value} for value in values]}


def test_stress_explains_signed_pnl_from_frozen_scoped_contributions(desk):
    path = _close(desk, direction=-1, risk_factors=[
        _air_risk(desk, "delta", "+1 % spot", [-10, -2], ["deal:another"]),
        _air_risk(desk, "gamma", "Convexité à 1 % spot", [.2]),
        _air_risk(desk, "vega", "+1 point de volatilité · total", [-25]),
        _air_risk(desk, "vega", "+1 point de volatilité · leg_independante", [-9]),
    ])
    scenario = _simulate(desk, path, overrides=[{"ticker": "AIR.PA", "spot_pct": 10, "vol_points": -5}])
    assert len(desk.calls[-1]) == 2  # The explain allocates the same repriced P&L.
    position, neutral = scenario["positions"]
    assert position["pnl"] == pytest.approx(-50)
    assert neutral["explain"]["status"] == "NOT_APPLICABLE" and not neutral["explain"]["underlyings"]
    attribution = position["explain"]
    assert attribution["status"] == "COMPLETE" and attribution["reason"] is None
    assert [attribution[key] for key in ("delta_pnl", "gamma_pnl", "vega_pnl", "residual_pnl")] == pytest.approx([-120, 20, 45, 5])
    assert scenario["explain"] == attribution
    stock, = attribution["underlyings"]
    assert stock["ticker"] == "AIR.PA" and stock["vega_scope"] == "INDEPENDENT_SPOT_LEG"
    assert fsum(attribution[key] for key in ("delta_pnl", "gamma_pnl", "vega_pnl", "residual_pnl")) == pytest.approx(position["pnl"])


@pytest.mark.parametrize("missing_delta", [False, True])
def test_explain_keeps_unqualified_required_terms_null_and_skips_zero_input(desk, missing_delta):
    path = _close(desk, risk_factors=[
        _air_risk(desk, "delta", "+1 % spot", [10], [f"deal:{desk.deal}"] if missing_delta else []),
        _air_risk(desk, "gamma", "Convexité à 1 % spot", [.2]),
        _air_risk(desk, "vega", "+1 point de volatilité · total", [25]),
    ])
    result = _simulate(desk, path, overrides=[{"ticker": "AIR.PA", "spot_pct": -10, "vol_points": 2}])
    explain = result["explain"]
    assert result["totals"]["pnl"] == pytest.approx(-80)
    assert explain["status"] == "PARTIAL" and explain["reason"]
    assert explain["vega_pnl"] is None and explain["residual_pnl"] is None
    assert explain["gamma_pnl"] == pytest.approx(20)
    assert explain["delta_pnl"] == (None if missing_delta else -100)
    zero_vol = _simulate(desk, path, overrides=[{"ticker": "AIR.PA", "spot_pct": -10}])["explain"]
    assert zero_vol["vega_pnl"] == 0
    if not missing_delta:
        assert zero_vol["status"] == "COMPLETE" and zero_vol["residual_pnl"] == pytest.approx(-20)


def test_explain_aggregates_monies_from_each_model_specific_vega_scope(desk):
    key = f"deal:{desk.deal}"
    def position(portfolio, key, model, scope, pnl):
        return {"portfolio_id": portfolio, "position_key": key, "pnl": pnl,
                "status": "REPRICED", "kind": "DEAL", "model": model,
                "underlyings": [{"ticker": "AIR.PA", "name": "Airbus", "vol_scope": scope,
                                 "spot_pct": 0, "vol_points": 5}]}
    def vega(portfolio, key, suffix, value):
        return {"factor": "AIR.PA", "measure": "vega", "unit": f"+1 point de volatilité · {suffix}",
                "status": "COMPLETE", "missing": [],
                "contributors": [{"portfolio_id": portfolio, "position_key": key, "value": value}]}
    rows = [position(desk.pockets[0], key, "heston", "INDEPENDENT_SPOT_LEG", 40),
            position(desk.pockets[1], key, "localvol", "EFFECTIVE_LOCAL_VOL", 25)]
    factors = [vega(desk.pockets[0], key, "leg_independante", 7), vega(desk.pockets[1], key, "total", 5)]
    total = fund_stress.explain_stress(rows, factors, 65)
    assert total["status"] == "COMPLETE" and total["vega_pnl"] == 60 and total["residual_pnl"] == 5
    assert rows[0]["explain"]["vega_pnl"] == 35 and rows[1]["explain"]["vega_pnl"] == 25
    assert total["underlyings"] == [{"ticker": "AIR.PA", "name": "Airbus", "vega_scope": "MIXED",
                                     "delta_pnl": 0, "gamma_pnl": 0, "vega_pnl": 60}]
