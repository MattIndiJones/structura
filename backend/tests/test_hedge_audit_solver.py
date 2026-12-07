from datetime import date, timedelta
from math import exp, sqrt

import pytest

from backend.app.core.hedge_pricing import PriceCache
from backend.app.core.hedge_search import BASELINE, historical_regime_observation, solve_study, study_rules
from backend.app.services.hedge_studies import run_study
from backend.tests.test_hedge_studies import TAPE, study


def test_common_horizon_keeps_open_issues_and_waits_until_outcomes_are_observable():
    request = study(
        mode="solve", tickers=["TEST.PA", "HOLD.PA"],
        launches=["2020-01-01", "2020-01-15", "2020-02-01", "2020-05-01", "2020-05-02", "2020-05-15"],
        end_date="2020-08-01", rules=[{"name": "Bande", "delta_band_bp": 5}],
        search={"train_min": 3, "validation_horizon_days": 90, "objective": "terminal",
                "holdout_tickers": ["HOLD.PA"]},
    )
    rules = study_rules(request)

    def case(index, ticker, strike, *, closed=True, complete=True):
        cutoff = (date.fromisoformat(strike) + timedelta(days=90)).isoformat()
        horizon_rows = [dict(name=rule.name, pnl_bp=3 if rule.name == "Bande" else 0,
                             cost_bp=2, spot_orders=2, option_orders=0, rejected=0) for rule in rules]
        final_rows = [dict(row, pnl_bp=180, bridge={"margin": 100}) for row in horizon_rows]
        return {"id": f"{ticker}/{index}", "ticker": ticker, "issue": {"strike_date": strike},
                "closed": closed, "end": strike if closed else request.end_date.isoformat(),
                "regime": "low", "strategies": final_rows,
                "solver_horizon": {"end": cutoff, "asof": cutoff, "strategies": horizon_rows} if complete else None}

    cases = [case(0, "TEST.PA", "2020-01-01"), case(1, "TEST.PA", "2020-01-15"),
             case(2, "TEST.PA", "2020-02-01", closed=False), case(3, "HOLD.PA", "2020-05-01"),
             case(4, "HOLD.PA", "2020-05-02"), case(5, "TEST.PA", "2020-05-15", complete=False)]
    result = solve_study(cases, request, rules)

    assert result["metric_scope"] == "fixed_horizon"
    assert result["horizon_days"] == 90
    assert result["sample"] == {
        "requested": 12, "replayed": 6, "eligible": 5, "closed": 5, "open": 1,
        "eligible_closed": 4, "eligible_open": 1, "censored": 1, "excluded": 6,
        "horizon_data_unavailable": 0, "terminal_unavailable": 0,
        "development": 3, "holdout": 2, "first_strike": "2020-01-01", "last_strike": "2020-05-02",
        "first_cutoff": "2020-03-31", "last_cutoff": "2020-07-31", "tested": 1,
    }
    # The third calibration outcome becomes observable on 1 May. A strike the
    # same day cannot use it, even if other outcomes closed before their cutoff.
    assert [row["id"] for row in result["validation"]] == ["HOLD.PA/4"]
    assert result["held_out"]["global"]["tail_gain_bp"] == pytest.approx(3)
    winner = result["frontier"][0]
    assert winner["name"] == "Bande" and winner["pnl_bp"] == 3
    assert winner["terminal_n"] == 3 and winner["terminal_pnl_bp"] == 80


def test_executable_option_filter_rejects_signals_without_an_admissible_contract():
    request = study(
        mode="solve", launches=["2024-01-02", "2024-01-03", "2024-01-04"], option_execution="quotes",
        option_quotes=[{"ticker": "TEST.PA", "date": "2024-01-02", "expiry": "2024-07-02",
                        "strike": 10, "kind": "put", "bid": 2, "ask": 2.1}],
        rules=[{"name": "Vega seul", "delta_days": 0, "vega_days": 1}],
        search={"train_min": 3, "validation_horizon_days": 10, "require_executable_options": True},
    )
    result = run_study(request, TAPE, PriceCache())
    vega = next(row for row in result["solver"]["frontier"] if row["name"] == "Vega seul")
    assert vega["option_reviews"] > 0
    assert vega["option_orders"] == vega["rejected"] == 0
    assert vega["skipped_signals"] > 0
    assert not vega["admissible"] and "skipped_signals" in vega["breaches"]
    assert next(row for row in result["solver"]["frontier"] if row["name"] == BASELINE)["admissible"]


def test_global_on_the_regime_sample_uses_only_that_samples_eligible_cases():
    development = ["2018-01-02", "2019-01-02", "2020-01-02"]
    heldout = ["2021-01-04", "2021-04-06", "2021-07-01", "2021-10-01"]
    request = study(
        mode="solve", tickers=["TEST.PA", "HOLD.PA"], launches=development + heldout, end_date="2021-12-01",
        rules=[{"name": "Bande", "delta_band_bp": 5}],
        search={"train_min": 3, "validation_horizon_days": 30, "objective": "terminal",
                "tail_fraction": .5, "holdout_tickers": ["HOLD.PA"]},
    )
    rules = study_rules(request)

    def case(ticker, strike, regime):
        cutoff = (date.fromisoformat(strike) + timedelta(days=30)).isoformat()
        rows = [dict(name=rule.name, pnl_bp=3 if rule.name == "Bande" else 0,
                     cost_bp=2, spot_orders=2, option_orders=0, rejected=0) for rule in rules]
        return {"id": f"{ticker}/{strike}", "ticker": ticker, "issue": {"strike_date": strike},
                "closed": False, "regime": regime,
                "solver_horizon": {"end": cutoff, "asof": cutoff, "strategies": rows}}

    cases = [case("TEST.PA", strike, "low") for strike in development]
    cases += [case("HOLD.PA", strike, "low") for strike in heldout[:-1]]
    cases.append(case("HOLD.PA", heldout[-1], "high"))
    result = solve_study(cases, request, rules)["held_out"]

    assert result["regime"]["n"] == 3 and result["regime"]["eligible"] == 4
    assert not result["regime"]["conclusive"]
    same = result["global_on_regime_sample"]
    assert same["n"] == same["eligible"] == 3
    assert same["blocks"] == 3 and same["conclusive"]


def test_snapshot_is_a_prefix_of_the_replay_and_removes_issue_margin():
    request = study(mode="solve", search={"validation_horizon_days": 11})
    cache = PriceCache()
    full = run_study(request, TAPE, cache)["cases"][0]
    stopped = run_study(request.model_copy(update={"end_date": date(2024, 1, 13)}), TAPE, cache)["cases"][0]
    assert full["closed"] and not stopped["closed"]
    assert full["solver_horizon"] == stopped["solver_horizon"]
    horizon = full["solver_horizon"]
    assert horizon["end"] == horizon["asof"] == "2024-01-13"
    first = stopped["strategies"][0]
    assert horizon["strategies"][0]["pnl_bp"] == pytest.approx(first["pnl_bp"] - first["bridge"]["margin"])
    assert first["rows"][-1]["orders"] == [] and not first["rows"][-1]["market_session"]


def test_missing_close_after_horizon_does_not_remove_an_eligible_issue():
    request = study(mode="solve", search={"validation_horizon_days": 11})
    full_tape = TAPE["TEST.PA"]
    missing_close = {"TEST.PA": {**full_tape, "spot_sessions": sorted([*full_tape["days"], "2024-01-22"])}}
    cache = PriceCache()
    result = run_study(request, missing_close, cache)
    issue = result["cases"][0]
    full_issue = run_study(request, TAPE, cache)["cases"][0]

    assert "2024-01-22" in issue["terminal_error"]
    assert issue["solver_horizon"] == full_issue["solver_horizon"]
    assert result["solver"]["sample"]["eligible"] == result["solver"]["sample"]["terminal_unavailable"] == 1


def test_volatility_available_only_after_horizon_does_not_qualify_the_prefix():
    request = study(mode="solve", volatility_source="imported", search={"validation_horizon_days": 11},
                    dated_volatility=[{"ticker": "TEST.PA", "date": "2024-01-22", "level": .22}])
    observed = TAPE["TEST.PA"]
    tape = {"TEST.PA": {**observed, "days": [*observed["days"][:3], "2024-01-22", *observed["days"][3:]],
                        "spots": [*observed["spots"][:3], 100., *observed["spots"][3:]]}}
    result = run_study(request, tape, PriceCache())
    issue = result["cases"][0]

    assert issue["volatility_usage"]["dated"] == 1
    assert issue["solver_horizon"] is None and issue["solver_horizon_error"]
    assert result["solver"]["sample"]["horizon_data_unavailable"] == 1


def test_regime_ignores_future_and_provider_gap_returns_and_marks_unknown_closures():
    start = date(2023, 1, 1)
    calendar = [(start + timedelta(days=n)).isoformat() for n in range(250)]
    days = calendar[:210] + calendar[211:]
    prices = [100 * exp(n * .01 + (1 if n > 210 else 0)) for n in range(250) if n != 210]
    tape = {"regime_sessions": days, "regime_days": days, "regime_spots": prices,
            "regime_return_breaks": [calendar[211]]}
    strike = calendar[240]
    _, level, asof = historical_regime_observation(tape, strike)
    assert level == pytest.approx(.01 * sqrt(252))
    assert asof == calendar[239]

    with_future_jump = {**tape, "regime_spots": [price if day < strike else price * 10
                                                for day, price in zip(days, prices)]}
    assert historical_regime_observation(tape, strike) == historical_regime_observation(with_future_jump, strike)
    assert historical_regime_observation({**tape, "regime_sessions": calendar}, strike) == ("unknown", None, asof)

    stale = {"regime_days": days[:200], "regime_spots": prices[:200]}
    assert historical_regime_observation(stale, strike) == ("unknown", None, days[199])
