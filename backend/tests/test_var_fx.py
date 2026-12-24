"""Dated same-horizon FX scenarios and EUR reconciliation on a local cache."""
from datetime import date
from io import BytesIO
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from openpyxl import load_workbook

from backend.app.api import var
from backend.app.core import amc_prices, var_engine
from backend.app.core.compute.pricers.var_scenario import price_var_scenario_job
from backend.app.core.var_export import build_var_es_workbook


def test_joint_calibration_uses_same_dated_returns_and_keeps_correlation():
    dates = pd.bdate_range("2025-01-02", periods=48).strftime("%Y-%m-%d").tolist()
    equity = np.exp(np.cumsum(np.sin(np.arange(len(dates))) / 100))
    usd = dict(zip(dates, equity ** 2))
    chf = dict(zip(dates, equity ** -.3))
    missing = dates[-9]
    del usd[missing]
    fx = var_engine.fx_horizon_returns({"USD": usd, "CHF": chf}, dates, 2)
    history = var_engine.generate_historical_scenarios(
        {"C": equity}, dates, ["C"], horizon_days=2, fx_returns=fx,
    )
    assert history
    assert all(missing not in (row.start_date, row.end_date) for row in history)
    assert any(row.start_date < missing < row.end_date for row in history)
    assert all(row.fx_pct["USD"] == pytest.approx((pow(1 + row.spot_pct["C"] / 100, 2) - 1) * 100)
               for row in history)

    def scenarios():
        return var_engine.generate_parametric_scenarios(
            {"C": equity}, dates, ["C"], n_scenarios=100, horizon_days=2, fx_returns=fx,
        )

    first = scenarios()
    assert first == scenarios() and len(first) == 100
    for row in first:
        assert row.fx_pct["USD"] == pytest.approx((pow(1 + row.spot_pct["C"] / 100, 2) - 1) * 100, abs=1e-5)
        assert row.fx_pct["CHF"] == pytest.approx((pow(1 + row.spot_pct["C"] / 100, -.3) - 1) * 100, abs=1e-5)


def test_three_currency_claims_are_translated_and_legacy_results_stay_static(tmp_path, monkeypatch):
    as_of = date(2025, 6, 30)
    dates = pd.bdate_range(end=as_of, periods=40)
    fx_dir = tmp_path / "fx_rates"
    fx_dir.mkdir()
    monkeypatch.setenv("STRUCTURA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(amc_prices, "_FX_STORE", fx_dir)
    monkeypatch.setattr(amc_prices.yf, "Ticker", lambda *_: pytest.fail("No network FX fetch"))
    monkeypatch.setattr(var, "business_today", lambda: as_of)
    monkeypatch.setattr(var, "load_hist_prices", lambda *_args, **_kw: pytest.fail("No equities in fixed claims"))

    eur_per_usd = np.full(len(dates), .9)
    eur_per_chf = np.full(len(dates), 1.0)
    eur_per_usd[-2] = 1.0
    eur_per_chf[-2] = 1.25
    pd.DataFrame({"rate": eur_per_usd}, index=dates).to_parquet(fx_dir / "USDEUR.parquet")
    pd.DataFrame({"rate": 1 / eur_per_chf}, index=dates).drop(dates[10]).to_parquet(fx_dir / "EURCHF.parquet")

    deals = [SimpleNamespace(id=idx, reference=currency, devise=currency, nominal=10_000, sens="vente")
             for idx, currency in enumerate(("EUR", "USD", "CHF"), start=1)]
    claim = {"settlement_claim": True, "payment_date": "2025-07-07", "valuation_date": as_of.isoformat(),
             "amount": 1.0, "r": 0.0, "yield_curve": []}
    monkeypatch.setattr(var, "build_deal_scenario_base", lambda deal, *_: {
        "deal_id": deal.id, "reference": deal.reference, "nominal": deal.nominal,
        "mtm_before": 1.0, "tickers": [], "base": claim,
    })
    recorded = {}

    def enqueue(*_args, **batch):
        recorded.update(batch)
        return SimpleNamespace(id=1, status="queued", total_jobs=len(batch["job_payloads"]))

    monkeypatch.setattr(var, "enqueue_batch", enqueue)
    outcome = var._launch_var_study(deals, None, 1, "Témoin FX", var.VarRequest(lookback_years=.5, n_parametric=100))
    assert outcome["deals_included"] == 3
    params = recorded["params"]
    assert params["fx_inputs"]["CHF"]["inverse"]
    assert params["fx_coverage"]["historical_joint"] == 37
    assert params["fx_coverage"]["historical_joint"] < params["fx_coverage"]["historical_expected"]
    jobs = [
        SimpleNamespace(id=index, label=recorded["job_labels"][index], status="done", error=None,
                        payload_json=json.dumps(payload), result_json=json.dumps(price_var_scenario_job(payload)))
        for index, payload in enumerate(recorded["job_payloads"])
    ]
    result = var._aggregate_var_jobs(jobs, params, tail_deal_ids=(2,))
    assert result["global_status"] == "complete"
    worst = result["historical"]["worst_scenarios"][0]
    assert worst["scenario_key"] == "hist:2025-06-30"
    assert worst["fx_pct"] == pytest.approx({"USD": -10, "CHF": -20})
    assert worst["delta_eur"] == pytest.approx(-2_900)
    assert result["parametric"]["var_eur"] > 0
    assert [(row["reference"], row["fx_delta_eur"]) for row in worst["deal_impacts"]] == [
        ("EUR", 0), ("USD", -900), ("CHF", -2_000),
    ]
    exported = var._aggregate_var_jobs(jobs, params, tail_deal_ids=None)
    workbook = load_workbook(BytesIO(build_var_es_workbook("Témoin FX", 1, params, exported, False)), read_only=True)
    with_fx = list(workbook["Chocs de change"].values)
    assert any(row[1:5] == ("USD", "Historique", "hist:2025-06-30", "USD/EUR") and
               row[5:] == pytest.approx((-.1, -900)) for row in with_fx)
    workbook.close()

    # Same frozen worker values with the legacy method retain the static FX calculation.
    legacy = var._aggregate_var_jobs(jobs, {key: value for key, value in params.items() if key != "fx_model"})
    assert legacy["historical"]["var_eur"] == legacy["parametric"]["var_eur"] == 0


def test_missing_fx_base_does_not_convert_at_parity(tmp_path, monkeypatch):
    monkeypatch.setenv("STRUCTURA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(amc_prices, "_FX_STORE", tmp_path)
    monkeypatch.setattr(amc_prices.yf, "Ticker", lambda *_: pytest.fail("No network FX fetch"))
    deal = SimpleNamespace(id=1, reference="USD", nominal=10_000, devise="USD", sens="vente")
    monkeypatch.setattr(var, "build_deal_scenario_base", lambda *_: {})
    monkeypatch.setattr(var, "enqueue_batch", lambda *_a, **_kw: SimpleNamespace(id=1, status="queued"))
    session = SimpleNamespace(add=lambda *_: None, commit=lambda: None)
    outcome = var._launch_var_study([deal], session, 1, "Absent", var.VarRequest(method="historical"))
    assert outcome["deals_included"] == 0
    assert outcome["status"] == "failed"
    assert outcome["deals_skipped"][0]["reason"]["code"] == "VAR_FX_RATE_UNAVAILABLE"
