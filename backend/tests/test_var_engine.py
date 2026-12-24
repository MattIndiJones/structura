"""VaR/ES engine (core/var_engine.py) — scenario generation, calibration
sign conventions, aggregation math, and the pure-data round-trip through the
compute module's var_scenario pricer. Offline: synthetic price series (no
network), same in-memory-SQLite fixture style as test_portfolio_pnl.py for
the deal-context extraction tests."""
import json
import importlib
import math
from datetime import date, timedelta
from io import BytesIO
from types import SimpleNamespace

import numpy as np
import pytest
from openpyxl import load_workbook
from pydantic import ValidationError
from sqlmodel import SQLModel, Session, create_engine

from backend.app.db.models import ComputeBatch, ComputeJob, Deal, DealEvent
from backend.app.core import deal_valuation
from backend.app.core import var_engine as ve
from backend.app.core.compute.pricers.var_scenario import price_var_scenario_job
from backend.app.core.product.inputs import terms_from_input
from backend.app.services.product_repository import stage_internal_product
from backend.tests.integrity_fixtures import seeded_session

var_api = importlib.import_module("backend.app.api.var")

USER = SimpleNamespace(id=1)


def test_var_request_refuse_un_nombre_de_paths_inferieur_au_plancher_moteur():
    """L'API ne doit pas accepter 500 puis exécuter silencieusement 1 000."""
    with pytest.raises(ValidationError):
        var_api.VarRequest(n_paths_per_scenario=500)
    assert var_api.VarRequest(n_paths_per_scenario=1000).n_paths_per_scenario == 1000


@pytest.mark.parametrize("confidence", [-.01, 0, 1, 1.5, float("nan")])
def test_var_request_rejects_confidence_outside_the_open_unit_interval(confidence):
    with pytest.raises(ValidationError):
        var_api.VarRequest(confidence=confidence)


# ── Synthetic market data ─────────────────────────────────────────────

def _synthetic_two_ticker_history(n_calm=250, n_crisis=20, n_calm_after=30, seed=7):
    """Two tickers, near-zero correlation and low vol in calm regimes,
    strongly positive correlation and a sharp common drawdown during a
    'crisis' window in the middle — built so calibrate_comovement's sign
    (vol/corr rise when the market drops) is unambiguous, not a coin flip."""
    rng = np.random.default_rng(seed)
    calm1 = rng.normal(0.0, 0.008, size=(n_calm, 2))
    factor = rng.normal(-0.025, 0.025, size=n_crisis)
    idio = rng.normal(0.0, 0.004, size=(n_crisis, 2))
    crisis = np.column_stack([factor, factor]) + idio
    calm2 = rng.normal(0.0, 0.008, size=(n_calm_after, 2))
    rets = np.vstack([calm1, crisis, calm2])

    n = rets.shape[0] + 1
    start = date.today() - timedelta(days=round(n * 1.45))   # ~calendar days for n trading days
    dates = [(start + timedelta(days=k)).isoformat() for k in range(n)]
    px = np.zeros((n, 2))
    px[0] = [100.0, 100.0]
    for k in range(1, n):
        px[k] = px[k - 1] * np.exp(rets[k - 1])

    prices = {"TKA": [round(float(v), 4) for v in px[:, 0]],
              "TKB": [round(float(v), 4) for v in px[:, 1]]}
    return prices, dates


# ── generate_historical_scenarios ─────────────────────────────────────

def test_historical_scenarios_carry_real_dates_and_moves():
    prices, dates = _synthetic_two_ticker_history()
    scenarios = ve.generate_historical_scenarios(prices, dates, ["TKA", "TKB"], lookback_years=2.0)
    assert scenarios, "expected at least one historical scenario"
    for s in scenarios:
        assert s.method == "historical"
        assert s.label in dates      # real calendar date, not a synthetic "j-N" fallback
        assert set(s.spot_pct) == {"TKA", "TKB"}


def test_historical_scenarios_worst_day_matches_biggest_realized_drop():
    prices, dates = _synthetic_two_ticker_history()
    scenarios = ve.generate_historical_scenarios(prices, dates, ["TKA", "TKB"], lookback_years=2.0)
    worst = min(scenarios, key=lambda s: s.spot_pct["TKA"])
    # The crisis window was built with a common ~-2.5% factor — the worst
    # single-day scenario found must be a real crash, not sampling noise.
    assert worst.spot_pct["TKA"] < -3.0


def test_historical_scenarios_single_ticker_has_no_corr_shock():
    prices, dates = _synthetic_two_ticker_history()
    scenarios = ve.generate_historical_scenarios(prices, dates, ["TKA"], lookback_years=2.0)
    assert scenarios
    assert all(s.corr_delta == 0.0 for s in scenarios)


def test_historical_lookback_does_not_shrink_with_return_horizon():
    prices, dates = _synthetic_two_ticker_history(
        n_calm=1300, n_crisis=20, n_calm_after=30)
    counts = {
        horizon: len(ve.generate_historical_scenarios(
            prices, dates, ["TKA"], lookback_years=5.0,
            horizon_days=horizon))
        for horizon in (1, 5, 20)
    }
    assert max(counts.values()) - min(counts.values()) <= 19
    assert min(counts.values()) >= 1240


# ── calibrate_comovement sign convention ──────────────────────────────

def test_calibrate_comovement_signs_match_crisis_dynamics():
    """In the synthetic crisis, returns are strongly negative WHILE vol and
    correlation both rise, so the fitted betas must be negative."""
    prices, _ = _synthetic_two_ticker_history()
    comove = ve.calibrate_comovement(prices, ["TKA", "TKB"], horizon_days=1)
    assert comove is not None
    assert np.all(comove.vol_betas < 0)
    assert comove.corr_beta < 0
    assert np.all(np.diag(comove.vol_residual_covariance) > 0)


# ── generate_parametric_scenarios ─────────────────────────────────────

def test_parametric_scenarios_shape_and_reproducibility():
    prices, dates = _synthetic_two_ticker_history()
    a = ve.generate_parametric_scenarios(prices, dates, ["TKA", "TKB"], n_scenarios=200, seed=42)
    b = ve.generate_parametric_scenarios(prices, dates, ["TKA", "TKB"], n_scenarios=500, seed=42)
    assert len(a) == 200
    assert a == b[:len(a)], "growing the sample must preserve the spot and vol shocks already drawn"
    assert all(s.method == "parametric" for s in a)


def test_parametric_calibrates_and_prices_ticker_specific_vol_shocks():
    prices, dates = _synthetic_two_ticker_history()
    # A perfectly correlated ticker with twice the log returns has twice
    # the realized vol. Singular covariance must keep that relationship.
    prices["TKB"] = [100.0 * (value / 100.0) ** 2 for value in prices["TKA"]]
    tickers = ["TKA", "TKB"]
    scenarios = ve.generate_parametric_scenarios(prices, dates, tickers, n_scenarios=300, lookback_years=.5)
    lower = [s.vol_pts["TKA"] for s in scenarios]
    higher = [s.vol_pts["TKB"] for s in scenarios]
    assert np.std(lower) > 1.0
    # The spot covariance regularizes perfect correlations before drawing.
    assert higher == pytest.approx([2 * value for value in lower], abs=1e-3)

    scenario = max(scenarios, key=lambda s: abs(s.vol_pts["TKB"]))
    deal_base = {"tickers": ["TKB", "TKA"], "base": {"corr": [[1.0, .5], [.5, 1.0]]}}
    payload = ve.apply_scenario_to_deal_base(deal_base, scenario)
    assert payload["vol_add"] == [scenario.vol_pts[ticker] / 100 for ticker in deal_base["tickers"]]
    assert payload["vol_add"][0] != payload["vol_add"][1]


def test_parametric_calibrates_single_ticker_and_refuses_short_vol_history():
    prices, dates = _synthetic_two_ticker_history()
    scenarios = ve.generate_parametric_scenarios(prices, dates, ["TKA"], n_scenarios=50)
    assert len(scenarios) == 50
    assert all(s.corr_delta == 0.0 for s in scenarios)
    assert np.std([s.vol_pts["TKA"] for s in scenarios]) > 1.0
    short_prices = {"TKA": prices["TKA"][:ve.VAR_VOL_WINDOW + 1]}
    assert not ve.generate_parametric_scenarios(short_prices, dates[:ve.VAR_VOL_WINDOW + 1], ["TKA"])


def test_parametric_worst_draws_have_positive_vol_shock():
    """The draws with the biggest simulated crashes should, on average, come
    out with a positive vol shock — the calibrated co-movement actually
    doing something, not just returning zero everywhere."""
    prices, dates = _synthetic_two_ticker_history()
    scenarios = ve.generate_parametric_scenarios(prices, dates, ["TKA", "TKB"], n_scenarios=1000, seed=1)
    by_move = sorted(scenarios, key=lambda s: s.spot_pct["TKA"])
    worst_decile = by_move[:100]
    avg_vol_shock = sum(s.vol_pts["TKA"] for s in worst_decile) / len(worst_decile)
    assert avg_vol_shock > 0


# ── apply_scenario_to_deal_base ────────────────────────────────────────

def test_apply_scenario_refuses_an_untouched_missing_ticker():
    deal_base = {
        "tickers": ["TKA", "TKB"],
        "base": {"corr": [[1.0, 0.2], [0.2, 1.0]]},
    }
    scenario = ve.MarketScenario(key="k", label="l", method="historical",
                                 spot_pct={"TKA": -10.0}, vol_pts={"TKA": 5.0}, corr_delta=20.0)
    with pytest.raises(ValueError, match="TKB"):
        ve.apply_scenario_to_deal_base(deal_base, scenario)
    scenario.spot_pct["TKB"] = 0.0
    scenario.vol_pts["TKB"] = 0.0
    payload = ve.apply_scenario_to_deal_base(deal_base, scenario)
    assert payload["spot_mult"] == [0.9, 1.0]  # Explicit neutral assumption.
    assert payload["vol_add"] == [0.05, 0.0]
    assert payload["corr_shocked"][0][1] == pytest.approx(0.4)   # 0.2 + 20pts


# ── aggregate_var ──────────────────────────────────────────────────────

def test_aggregate_var_matches_hand_computed_percentile():
    """10 scénarios à 90 % : la queue pèse alpha*n = 1 scénario, donc la VaR est
    la pire perte et l'ES vaut cette même perte.

    L'ancienne convention prenait floor(alpha*n)+1 = 2 scénarios : elle
    annonçait une VaR de 500 et une ES de 750, en moyennant dans la queue une
    perte qui n'y appartient pas. La queue faisait ainsi 20 % de la
    distribution pour une mesure à 10 % — l'ES ressortait systématiquement plus
    douce que ce que son nom promet."""
    deltas = [-1000.0, -500.0, -100.0, 0.0, 50.0, 100.0, 200.0, 300.0, 400.0, 500.0]
    res = ve.aggregate_var(deltas, confidence=0.90)
    assert res["var_eur"] == 1000.0
    assert res["es_eur"] == pytest.approx(1000.0)
    assert res["n_scenarios"] == 10
    assert res["n_tail"] == 1.0


def test_aggregate_var_queue_fractionnaire():
    """30 scénarios à 95 % : la queue pèse 1,5 scénario. La VaR est la 2e pire
    perte (la frontière de cette queue) et l'ES pondère la seconde par le reste
    fractionnaire, conformément à ES = (1/alpha)·∫VaR — ce qui garantit
    ES >= VaR par construction."""
    deltas = [-1000.0, -600.0] + [float(i) for i in range(28)]
    res = ve.aggregate_var(deltas, confidence=0.95)
    assert res["n_tail"] == 1.5
    assert res["var_eur"] == 600.0
    assert res["es_eur"] == pytest.approx((1000.0 + 0.5*600.0)/1.5, abs=0.01)
    assert res["es_eur"] >= res["var_eur"]


def test_aggregate_var_empty_input():
    res = ve.aggregate_var([])
    assert res["var_eur"] is None
    assert res["n_scenarios"] == 0


def _var_job(job_id, scenario, deal_id, status="done", price=99.0, error=None):
    return SimpleNamespace(
        id=job_id,
        label=f"{scenario} / DEAL-{deal_id}",
        status=status,
        error=error,
        payload_json=json.dumps({"_meta": {
            "scenario_key": scenario,
            "method": "historical",
            "deal_id": deal_id,
            "reference": f"DEAL-{deal_id}",
            "mtm_before": 100.0,
            "nominal": 1_000.0,
            "fx_rate": 1.0,
            "position_sign": 1.0,
        }}),
        result_json=json.dumps({"price": price}) if status == "done" else "{}",
    )


def _var_params():
    deals = [
        {"deal_id": 1, "reference": "DEAL-1", "nominal": 1_000.0, "currency": "EUR"},
        {"deal_id": 2, "reference": "DEAL-2", "nominal": 1_000.0, "currency": "EUR"},
    ]
    return {
        "confidence": 0.95,
        "requested_deals": deals,
        "included_deals": deals,
        "preflight_exclusions": [],
        "scenarios": [
            {"key": "S1", "method": "historical"},
            {"key": "S2", "method": "historical"},
        ],
    }


def test_un_job_echoue_interdit_la_var_globale_et_produit_la_var_hors_deal():
    jobs = [
        _var_job(1, "S1", 1, price=99.0),
        _var_job(2, "S1", 2, status="failed", error="pricing impossible"),
        _var_job(3, "S2", 1, price=101.0),
        _var_job(4, "S2", 2, price=102.0),
    ]

    result = var_api._aggregate_var_jobs(jobs, _var_params())

    assert result["publication_status"] == "incomplete"
    assert result["historical"] is None
    assert result["parametric"] is None
    assert result["worst_scenarios"] == []
    assert result["excluded_deals"][0]["reference"] == "DEAL-2"
    assert result["reduced_scope"]["included_deals"] == [
        {"deal_id": 1, "reference": "DEAL-1", "nominal": 1_000.0, "currency": "EUR"}
    ]
    assert result["reduced_scope"]["historical"]["var_eur"] == 1_000.0
    reduced = result["reduced_scope"]["historical"]
    assert reduced["es_contributions"] == [{"deal_id": 1, "reference": "DEAL-1", "loss_eur": 1_000.0}]
    assert [row["deal_id"] for row in reduced["worst_scenarios"][0]["deal_impacts"]] == [1]


def test_tous_les_jobs_en_echec_ne_publient_ni_zero_ni_var_reduite():
    jobs = [
        _var_job(1, "S1", 1, status="failed"),
        _var_job(2, "S1", 2, status="failed"),
        _var_job(3, "S2", 1, status="failed"),
        _var_job(4, "S2", 2, status="failed"),
    ]

    result = var_api._aggregate_var_jobs(jobs, _var_params())

    assert result["publication_status"] == "incomplete"
    assert result["historical"] is None
    assert result["reduced_scope"] is None
    assert result["coverage"]["included_deals"] == 0


def test_un_deal_ecarte_au_preflight_reste_visible_et_declenche_le_scope_reduit():
    params = _var_params()
    params["included_deals"] = [params["included_deals"][0]]
    params["preflight_exclusions"] = [{
        **params["requested_deals"][1],
        "reason": "Snapshot de marché incomplet.",
    }]
    jobs = [
        _var_job(1, "S1", 1, price=99.0),
        _var_job(2, "S2", 1, price=101.0),
    ]

    result = var_api._aggregate_var_jobs(jobs, params)

    assert result["historical"] is None
    assert result["excluded_deals"][0]["phase"] == "preflight"
    assert result["excluded_deals"][0]["reference"] == "DEAL-2"
    assert result["reduced_scope"]["historical"]["var_eur"] == 1_000.0
    assert result["coverage"] == {
        "requested_deals": 2,
        "included_deals": 1,
        "excluded_deals": 1,
        "deal_coverage_pct": 50.0,
    }


def test_univers_complet_publie_la_var_globale_sans_scope_reduit():
    jobs = [
        _var_job(1, "S1", 1, price=99.0),
        _var_job(2, "S1", 2, price=99.5),
        _var_job(3, "S2", 1, price=101.0),
        _var_job(4, "S2", 2, price=102.0),
    ]

    result = var_api._aggregate_var_jobs(jobs, _var_params())

    assert result["publication_status"] == "complete"
    assert result["historical"]["var_eur"] == 1_500.0
    assert result["reduced_scope"] is None


# ── build_deal_scenario_base + var_scenario pricer round-trip ─────────

def _make_session():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(eng)
    # The actors the fixtures book under exist, as in production (P1-6).
    return seeded_session(eng, USER)


def test_archived_var_details_reconcile_es_and_deduplicate_shocks(monkeypatch):
    params = _var_params()
    params["confidence"] = .5
    params["scenarios"].append({"key": "S3", "method": "historical"})
    params["scenarios"].extend({"key": key, "method": "parametric"} for key in ("P1", "P2"))
    # Portfolio losses 1,200, 600, -500. The ES weights the first two 2:1.
    jobs = [_var_job(i, key, deal_id, price=price) for i, (key, deal_id, price) in enumerate([
        ("S1", 1, 98.5), ("S1", 2, 100.3), ("S2", 1, 99.1),
        ("S2", 2, 100.3), ("S3", 1, 100.2), ("S3", 2, 100.3),
        ("P1", 1, 99.25), ("P1", 2, 100.5), ("P2", 1, 98.1), ("P2", 2, 102.0),
    ])]
    for job in jobs:
        payload = json.loads(job.payload_json)
        payload.update(
            engine_uls=[{"ticker": "MSFT", "name": "Microsoft"}],
            spot_mult=[.95], vol_add=[.21],
        )
        job.payload_json = json.dumps(payload)

    with _make_session() as session:
        summary = var_api._aggregate_var_jobs(jobs, params)
        summary.pop("details_version")
        summary["historical"].pop("worst_scenarios")
        summary["historical"].pop("es_contributions")
        archived_json = json.dumps(summary)
        batch = ComputeBatch(user_id=USER.id, kind="var_scenario", label="Étude archivée", status="completed",
                             params_json=json.dumps(params), result_summary_json=archived_json)
        session.add(batch)
        session.commit()
        batch_id = batch.id
        session.add_all([ComputeJob(
            batch_id=batch_id, job_index=i, label=job.label, payload_json=job.payload_json,
            status=job.status, result_json=job.result_json,
        ) for i, job in enumerate(jobs)])
        session.commit()

        with monkeypatch.context() as reader:
            reader.setattr(var_api, "consultation_mode", lambda: True)
            row = var_api.get_var_result(batch_id, USER, session)
            assert session.get(ComputeBatch, batch_id).result_summary_json == archived_json
        historical = row["result"]["historical"]
        assert historical["es_eur"] == 1000.0
        assert historical["es_contributions"] == [
            {"deal_id": 1, "reference": "DEAL-1", "loss_eur": 1300.0},
            {"deal_id": 2, "reference": "DEAL-2", "loss_eur": -300.0},
        ]
        worst = historical["worst_scenarios"][0]
        assert worst["scenario_key"] == "S1" and worst["delta_eur"] == -1200.0
        assert worst["deal_impacts"] == [
            {"deal_id": 1, "reference": "DEAL-1", "delta_eur": -1500.0},
            {"deal_id": 2, "reference": "DEAL-2", "delta_eur": 300.0},
        ]
        assert worst["shocks"] == [
            {"ticker": "MSFT", "name": "Microsoft", "spot_pct": pytest.approx(-5), "vol_pts": 21.0},
        ]
        persisted = var_api.get_var_result(batch_id, USER, session)
        assert persisted["result"] == row["result"]
        assert json.loads(session.get(ComputeBatch, batch_id).result_summary_json)["details_version"] == 1
        published_json = session.get(ComputeBatch, batch_id).result_summary_json
        explanation = var_api.get_var_deal_es_scenarios(batch_id, 1, USER, session)
        assert session.get(ComputeBatch, batch_id).result_summary_json == published_json
        assert explanation["historical"]["loss_eur"] == 1300
        assert explanation["parametric"]["loss_eur"] == 750
        tail = explanation["historical"]["scenarios"]
        assert [row["scenario_key"] for row in tail] == ["S1", "S2"]
        assert [row["weight"] for row in tail] == pytest.approx([2 / 3, 1 / 3])
        assert [row["gap_impact_eur"] for row in tail] == pytest.approx([-1000, -300])
        parametric_tail = explanation["parametric"]["scenarios"]
        # P2 is worse for the deal, but P1 alone falls in the portfolio tail.
        assert [row["scenario_key"] for row in parametric_tail] == ["P1"]
        assert parametric_tail[0]["gap_impact_eur"] == pytest.approx(750)
        assert parametric_tail[0]["shocks"] == worst["shocks"]

        export = var_api.export_var_es(batch_id, USER, session)
        assert export.headers["content-disposition"].endswith('.xlsx"')
        workbook = load_workbook(BytesIO(export.body), read_only=True, data_only=True)
        try:
            assert workbook.sheetnames == ["Comparatif ES", "Scénarios ES", "Chocs par sous-jacent"]
            comparison = list(workbook["Comparatif ES"].iter_rows(min_row=8, min_col=2, max_row=10, values_only=True))
            assert comparison[0] == ("DEAL-1", 1300, 750, -550, pytest.approx(550 / 750))
            assert comparison[2] == ("Total portefeuille", 1000, 250, -750, 1)
            scenarios = list(workbook["Scénarios ES"].iter_rows(min_row=8, min_col=2, values_only=True))
            assert len(scenarios) == 6
            deal1 = [row for row in scenarios if row[0] == "DEAL-1"]
            assert math.fsum(row[7] for row in deal1) == pytest.approx(-550)
            shocks = list(workbook["Chocs par sous-jacent"].iter_rows(min_row=8, min_col=2, values_only=True))
            assert len(shocks) == 6
            assert shocks[0] == ("DEAL-1", "Historique", "S1", "Microsoft", "MSFT", pytest.approx(-.05), 21)
        finally:
            workbook.close()
        assert session.get(ComputeBatch, batch_id).result_summary_json == published_json


def test_api_var_marque_le_global_incomplet_en_echec_et_publie_le_scope_reduit():
    session = _make_session()
    params = _var_params()
    batch = ComputeBatch(
        user_id=USER.id,
        kind="var_scenario",
        label="VaR test",
        status="completed_with_failures",
        total_jobs=4,
        completed_jobs=3,
        failed_jobs=1,
        params_json=json.dumps(params),
    )
    session.add(batch)
    session.commit()
    session.refresh(batch)

    source_jobs = [
        _var_job(1, "S1", 1, price=99.0),
        _var_job(2, "S1", 2, status="failed", error="pricing impossible"),
        _var_job(3, "S2", 1, price=101.0),
        _var_job(4, "S2", 2, price=102.0),
    ]
    for index, source in enumerate(source_jobs):
        session.add(ComputeJob(
            batch_id=batch.id,
            job_index=index,
            label=source.label,
            payload_json=source.payload_json,
            status=source.status,
            result_json=source.result_json,
            error=source.error,
        ))
    session.commit()

    row = var_api.get_var_result(batch.id, USER, session)

    assert row["status"] == "failed"
    assert row["result"]["historical"] is None
    assert row["result"]["reduced_scope"]["historical"]["var_eur"] == 1_000.0
    persisted = session.get(ComputeBatch, batch.id)
    assert persisted.status == "failed"
    assert json.loads(persisted.result_summary_json)["publication_status"] == "incomplete"


CALL_SCRIPT = "PARAM K = 1.0\n\nAT MATURITY\n  PAY MAX(0, S[1] - K)\n"


def _add_active_deal(s: Session, value_date, maturity, script=CALL_SCRIPT) -> Deal:
    product = stage_internal_product(
        s,
        user=SimpleNamespace(id=1, entity_id=None),
        name="Call de test VAR",
        terms=terms_from_input({
            "script": script,
            "underlyings": [{"name": "UL1", "ticker": "TK1", "ccy": "EUR"}],
            "user_params": {"K": 1.0},
            "constats": {},
            "T": 1.0,
            "strike_date": value_date.isoformat(),
            "value_date": value_date.isoformat(),
            "maturity_date": maturity.isoformat(),
            "payment_date": maturity.isoformat(),
            "settlement_ccy": "EUR",
        }),
        reason="Fixture Product canonique pour le calcul VAR.",
    )
    deal = Deal(
        reference="VAR-1", user_id=1,
        product_id=product.product_id,
        product_terms_version=product.terms_version,
        script_snapshot=script,
        underlyings_json=json.dumps([{"name": "UL1", "ticker": "TK1", "s0_abs": 100.0}]),
        market_snapshot_json=json.dumps({
            "underlyings": [{"name": "UL1", "ticker": "TK1", "ccy": "EUR", "sigma": 20.0, "q": 0.0}],
            "corrMatrix": [[1.0]], "r": 3.0, "model": "constant",
            "antithetic": True, "user_params": {"K": 1.0},
        }),
        strike_date=value_date.isoformat(), value_date=value_date.isoformat(),
        maturity_date=maturity.isoformat(), payment_date=maturity.isoformat(),
        T=1.0, devise="EUR",
        nominal=1_000_000.0, price_traded=100.0, status="actif",
    )
    s.add(deal); s.commit(); s.refresh(deal)
    s.add(DealEvent(deal_id=deal.id, event_index=0, event_date=value_date.isoformat(),
                    t_years=0.0, spots_json=json.dumps({"UL1": 100.0}),
                    status="observé", label="Strike"))
    s.commit()
    return deal


def _flat_prices(tk_prices: dict, start: str, end: str):
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    days = [d0 + timedelta(days=k) for k in range((d1 - d0).days + 1)]
    return {"dates": [d.isoformat() for d in days],
            "prices": {tk: [p] * len(days) for tk, p in tk_prices.items()}}


def test_build_deal_scenario_base_is_json_serializable_and_matches_mtm(monkeypatch):
    """The whole point of this pure-data extraction: it must survive
    json.dumps (i.e. be safe to persist in ComputeJob.payload_json / ship
    across a process boundary), and repricing it with a NEUTRAL (no-op)
    scenario through the compute module's pricer must reproduce the exact
    same MtM _mtm_core already computed — same seed, same n_paths, same
    inputs, so this is a bit-level round-trip check, not just 'close enough'."""
    value_d = date.today() - timedelta(days=100)
    maturity = value_d + timedelta(days=365)
    s = _make_session()
    deal = _add_active_deal(s, value_d, maturity)

    monkeypatch.setattr(deal_valuation, "load_hist_prices",
                        lambda tickers, start, end=None: _flat_prices({"TK1": 100.0}, start, end))

    base = ve.build_deal_scenario_base(deal, s, n_paths=3000)
    assert not base.get("skipped"), base.get("reason")

    # Round-trips through json exactly like ComputeJob.payload_json would.
    dumped = json.dumps(base)
    reloaded = json.loads(dumped)
    assert reloaded == base

    zero_scenario = ve.MarketScenario(key="zero", label="zero", method="historical",
        spot_pct={tk: 0. for tk in base["tickers"]}, vol_pts={tk: 0. for tk in base["tickers"]})
    job_payload = ve.apply_scenario_to_deal_base(base, zero_scenario)
    job_payload["_meta"] = {"scenario_key": "zero"}   # harmless extra key, same as the real API path
    result = price_var_scenario_job(job_payload)

    assert result["price"] == pytest.approx(base["mtm_before"], abs=1e-6)


def test_build_deal_scenario_base_skips_matured_deal(monkeypatch):
    value_d = date.today() - timedelta(days=800)
    maturity = date.today() - timedelta(days=10)   # already past
    s = _make_session()
    deal = _add_active_deal(s, value_d, maturity)
    monkeypatch.setattr(deal_valuation, "load_hist_prices",
                        lambda tickers, start, end=None: _flat_prices({"TK1": 100.0}, start, end))

    base = ve.build_deal_scenario_base(deal, s, n_paths=2000)
    assert base.get("skipped") is True
    assert base.get("reason")


def test_var_scenario_pricer_reacts_to_spot_shock(monkeypatch):
    """A -20% spot shock on an ATM call must lower its price vs the
    unshocked baseline — sanity on the whole shocked round-trip, not just
    the neutral no-op case above."""
    value_d = date.today() - timedelta(days=100)
    maturity = value_d + timedelta(days=365)
    s = _make_session()
    deal = _add_active_deal(s, value_d, maturity)
    monkeypatch.setattr(deal_valuation, "load_hist_prices",
                        lambda tickers, start, end=None: _flat_prices({"TK1": 100.0}, start, end))

    base = ve.build_deal_scenario_base(deal, s, n_paths=3000)
    down_scenario = ve.MarketScenario(key="down", label="down", method="historical",
                                 spot_pct={"TK1": -20.0}, vol_pts={"TK1": 0.0})
    shocked_payload = ve.apply_scenario_to_deal_base(base, down_scenario)
    shocked_price = price_var_scenario_job(shocked_payload)["price"]

    assert shocked_price < base["mtm_before"]
