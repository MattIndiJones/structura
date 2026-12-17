"""Reconcile a short Athena and prove incremental hedge repricing offline."""

from datetime import date, datetime, timedelta, timezone
import json
from math import exp, log, pi, sqrt
import sys
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest

from backend.app.core.hedge_backtest import Book, Intent, OptionGuard, QuoteBook, execute, option_trade_risk, replay_issuance, signal
from backend.app.core.hedge_pnl import ExplainPeriod, add_archived_option_attribution
from backend.app.core.hedge_pricing import HedgePricer, PriceCache, Vanilla, issue, yearfrac
from backend.app.core.hedge_search import BASELINE, solve_study, study_rules
from backend.app.core.hedge_study import BarrierGap, OptionQuote
from backend.app.core.hedge_study import HedgeStudyRequest
from backend.app.core.hedge_vega_target import PortfolioShock, short_volatility_signals, signed_vega_target
from backend.app.core.fixing_finality import session_calendar
from backend.app.services import hedge_market_vol, market_data
from backend.app.services.hedge_studies import (
    fill_provider_gaps, freeze_spot_sessions, load_cash_dividend_tapes, run_study)


def study(**changes):
    return HedgeStudyRequest.model_validate({
        "tickers": ["TEST.PA"], "launches": ["2024-01-02"], "end_date": "2024-04-08",
        "terms": {"months": 6, "observation_months": 3, "nominal": 10_000},
        "market": {"rate": 0, "dividend": 0},
        "rules": [{"name": "Produit seul", "delta_days": 0}, {"name": "Delta quotidien"}],
        "paths": 1024, "grid": 52, **changes,
    })


TAPE = {"TEST.PA": {
    "days": ["2024-01-02", "2024-01-03", "2024-01-04", "2024-04-02", "2024-04-03",
             "2024-04-04", "2024-04-05", "2024-04-08"],
    "spots": [100., 98., 101., 105., 102., 102., 101., 100.],
    "venue": "XPAR",
}}


def test_barrier_gap_keeps_real_fixings_and_executes_only_before_target_observation():
    gap = {"barrier": "recall", "amount": .02, "window_sessions": 5}
    request = study(rules=[
        {"name": "Standard"},
        {"name": "Zero", "barrier_gaps": [{**gap, "amount": 0}]},
        {"name": "Gap", "barrier_gaps": [gap]},
        {"name": "One point", "barrier_gaps": [{**gap, "amount": .01}]},
        {"name": "Three points", "barrier_gaps": [{**gap, "amount": .03}]},
    ])
    days = ["2024-01-02", "2024-03-25", "2024-03-26", "2024-03-27", "2024-03-28",
            "2024-04-02", "2024-04-03", "2024-04-04", "2024-04-05"]
    tape = {"TEST.PA": {"days": days, "spots": [100., 97.9, 98., 99., 99., 100.5, 101., 102., 102.], "venue": "XPAR"}}
    marks = {}
    cache_for_run = lambda: PriceCache(marks.get, marks.__setitem__)
    results = run_study(request, tape, cache_for_run())
    case = results["cases"][0]
    standard, zero, shifted, one, three = case["strategies"]
    assert {**standard, "name": "Zero"} == zero
    assert case["closed"]
    assert sum(flow["cf"] for flow in case["lifecycle"]) == pytest.approx(1.02)
    assert {flow["date"] for flow in case["lifecycle"]} == {"2024-04-02"}
    by_day = {row["date"]: row for row in shifted["rows"]}
    assert by_day["2024-03-25"]["barrier_gap"] is None
    assert next(row for row in one["rows"] if row["date"] == "2024-03-26")["barrier_gap"] is None
    assert next(row for row in three["rows"] if row["date"] == "2024-03-25")["barrier_gap"]["levels"][0]["shifted"] == .97
    assert by_day["2024-03-26"]["barrier_gap"]["levels"] == [
        {"barrier": "recall", "observation": "2024-04-02", "contractual": 1., "shifted": .98}]
    assert by_day["2024-03-27"]["barrier_gap"]["used_for_delta"]
    assert by_day["2024-03-28"]["barrier_gap"]["used_for_delta"] is False
    assert by_day["2024-04-02"]["barrier_gap"] is None
    assert by_day["2024-04-02"]["fixing"]
    assert shifted["worst_fixing_pnl"] == by_day["2024-04-02"]["change"]
    assert shifted["gap_spot_orders"] >= 1
    assert all(order["date"] < order["gap_observation"] for mark in shifted["rows"]
               for order in mark["orders"] if "gap_observation" in order)
    assert run_study(request, tape, cache_for_run())["cache"]["computed"] == 0

    jump_days = [day for day in days if day not in {"2024-03-26", "2024-03-27", "2024-03-28"}]
    jump_tape = {"TEST.PA": {"days": jump_days, "spots": [100., 97.5, 100.5, 101., 102., 102.], "venue": "XPAR"}}
    jump_case = run_study(request, jump_tape, PriceCache())["cases"][0]
    plain, _, jumped, *_ = jump_case["strategies"]
    assert jumped["gap_days"] == jumped["gap_spot_orders"] == 0
    assert jumped["pnl"] == plain["pnl"]


def test_barrier_gap_units_and_validation():
    assert BarrierGap(barrier="protection", amount=.02).shifted(.6) == .58
    assert BarrierGap(barrier="protection", amount=.02, unit="relative").shifted(.6) == .588
    with pytest.raises(ValueError, match="absente de ce produit"):
        study(rules=[{"name": "Gap", "barrier_gaps": [{"barrier": "coupon", "amount": .02}]}])
    with pytest.raises(ValueError, match="strictement positif"):
        study(rules=[{"name": "Gap", "barrier_gaps": [{"barrier": "protection", "amount": .6}]}])


def test_protection_gap_applies_to_maturity_and_does_not_change_the_redemption():
    request = study(end_date="2024-07-05", compute_fixing_stress=True, rules=[
        {"name": "Standard"},
        {"name": "Gap", "barrier_gaps": [{"barrier": "protection", "amount": .02, "unit": "relative"}]},
    ])
    days = ["2024-01-02", "2024-04-02", "2024-06-27", "2024-06-28", "2024-07-01",
            "2024-07-02", "2024-07-03", "2024-07-04", "2024-07-05"]
    tape = {"TEST.PA": {"days": days, "spots": [100., 59.5, 59.5, 59.7, 59.9, 59.9, 60., 60., 60.], "venue": "XPAR"}}
    case = run_study(request, tape, PriceCache())["cases"][0]
    standard, shifted = case["strategies"]
    assert case["closed"]
    assert sum(flow["cf"] for flow in case["lifecycle"]) == pytest.approx(.599)
    assert standard["bridge"]["note"] == shifted["bridge"]["note"]
    assert {row["date"] for row in shifted["rows"] if row["barrier_gap"]} == {
        "2024-06-27", "2024-06-28", "2024-07-01"}
    gap = next(row["barrier_gap"] for row in shifted["rows"] if row["barrier_gap"])
    assert gap["levels"] == [{"barrier": "protection", "observation": "2024-07-02", "contractual": .6, "shifted": .588}]
    assert gap["contractual_delta"] != gap["gapped_delta"]
    protections = [row for row in case["fixing_stresses"] if row["barrier"] == "protection"]
    assert len(protections) == 1 and protections[0]["date"] == "2024-07-02"
    protection = protections[0]
    assert protection["below"]["client_flow"] == pytest.approx(5994.)
    assert protection["above"]["client_flow"] == pytest.approx(10_000.)
    assert protection["above"]["product"] - protection["below"]["product"] == pytest.approx(-4006.)


@pytest.mark.parametrize(("family", "fixing", "payoff"), [
    ("call", 95., 0.), ("call", 105., 0.), ("call", 114., .09),
    ("put", 95., .10), ("put", 105., 0.), ("put", 114., 0.),
    ("straddle", 95., .10), ("straddle", 105., 0.), ("straddle", 114., .09),
])
def test_european_option_settles_only_its_payoff_in_cash(family, fixing, payoff):
    ticker = "TEST.PA"
    days = ["2024-01-02", "2024-01-03", "2024-04-02", "2024-04-05"]
    tape = {ticker: {"days": days, "spots": [100., 100., fixing, fixing], "venue": "XPAR"}}
    request = study(terms={"family": family, "months": 3, "nominal": 10_000, "option_strike": 1.05, "client_price": .10},
                    compute_fixing_stress=True, rules=[{"name": "Produit seul", "delta_days": 0}])
    case = run_study(request, tape, PriceCache())["cases"][0]
    assert case["closed"]
    assert case["issue"]["observations"] == ["2024-04-02"]
    assert case["issue"]["payment_date"] == "2024-04-05"
    assert {flow["payment_date"] for flow in case["lifecycle"]} == {"2024-04-05"}
    assert sum(flow["cf"] for flow in case["lifecycle"]) == pytest.approx(payoff)
    assert case["strategies"][0]["pnl"] == pytest.approx(900. - 10_000 * payoff, abs=1e-8)
    scenario, = case["fixing_stresses"]
    assert scenario["barrier"] == "strike" and scenario["threshold"] == pytest.approx(105.)
    assert scenario["above"]["outcome"] == scenario["below"]["outcome"] == "matured"


def test_european_option_launch_matches_analytic_prices_and_straddle_adds_the_legs():
    ticker, strike = "TEST.PA", date(2024, 1, 2)
    prices = {}
    for family in ("call", "put", "straddle"):
        request = study(mode="launch", terms={"family": family, "months": 1, "option_strike": 1.02, "settlement_days": 0})
        snapshot = run_study(request, TAPE, PriceCache())["cases"][0]["issue"]
        issuance = issue(request, ticker, strike, 100., "XPAR")
        pricer = HedgePricer(request, PriceCache())
        analytic = sum(pricer.vanilla(Vanilla(issuance.maturity, 102., side), ticker, strike, 100.)["price"] / 100
                       for side in (("call", "put") if family == "straddle" else (family,)))
        assert snapshot["desk_price"] == pytest.approx(analytic, abs=.003)
        prices[family] = snapshot["desk_price"]
    assert prices["straddle"] == pytest.approx(prices["call"] + prices["put"], abs=2e-6)


def test_european_option_rejects_autocall_gap_rules():
    with pytest.raises(ValueError, match="barrière ciblée"):
        study(terms={"family": "call", "months": 1}, rules=[{"name": "Delta",
              "barrier_gaps": [{"barrier": "recall", "amount": .02}]}])


def test_athena_cash_margin_recall_and_rebalancing():
    result = run_study(study(), TAPE, PriceCache())
    case = result["cases"][0]
    assert case["closed"]
    assert case["end"] == "2024-04-05"
    assert {flow["payment_date"] for flow in case["lifecycle"]} == {"2024-04-05"}
    assert sum(flow["cf"] for flow in case["lifecycle"]) == pytest.approx(1.02)
    naked, delta = case["strategies"]
    assert naked["pnl"] == pytest.approx(-300)
    assert delta["spot_orders"] > 1
    for strategy in case["strategies"]:
        assert sum(strategy["bridge"].values()) == pytest.approx(strategy["pnl"])
        for row in strategy["rows"]:
            assert row["pnl"] == pytest.approx(sum(row[key] for key in (
                "cash", "note", "pending_note", "spot_hedge", "option_hedge", "pending_dividend",
            )))
            for order in row["orders"]:
                if "signal" in order:
                    assert order["signal"] < order["date"]


def test_cache_persists_across_rules_and_only_prices_missing_measures():
    store = {}
    cache_for_run = lambda: PriceCache(lambda key: json.loads(store[key]) if key in store else None,
                                       lambda key, value: store.__setitem__(key, json.dumps(value)))
    first = run_study(study(), TAPE, cache_for_run())
    assert first["cache"]["computed"] > 0
    changed = study(rules=[{"name": "Autre règle", "delta_days": 5}],
                    costs={"spot_half_spread_bp": 20})
    replay = run_study(changed, TAPE, cache_for_run())
    assert replay["cache"]["computed"] == 0
    assert replay["cases"] == run_study(changed, TAPE, PriceCache())["cases"]
    extension = run_study(study(compute_dv01=True), TAPE, cache_for_run())
    assert extension["cache"]["computed"] > 0
    assert extension["cache"]["reused"] >= first["cache"]["computed"]


def test_option_delta_review_uses_actual_position_and_trades_on_following_close():
    request = study(review_delta_after_option=True, rules=[{"name": "Combiné", "delta_days": 5, "vega_days": 5}],
                    costs={"spot_half_spread_bp": 2, "order_fee": 1})
    pricer = HedgePricer(request, PriceCache())
    contract = Vanilla(date(2024, 7, 2), 90., "put", 2.)
    book = Book(request.rules[0], 10_000., 0., shares=10., positions={contract: -10})
    quotes = QuoteBook([])
    fill_day = date(2024, 1, 3)
    inputs = (book, "TEST.PA", fill_day, 101., 1, True,
              {"delta": .005}, {contract: {"delta": -.4}}, pricer, quotes, "XPAR")
    signal(*inputs)
    assert book.pending is None
    signal(*inputs, option_delta_review=True)
    assert book.pending.spot_size == 42  # -50 product units + 8 from the short puts
    assert book.shares == 10
    orders = []
    assert not execute(book, "TEST.PA", date(2024, 1, 4), 103., pricer, quotes, orders)
    assert book.shares == 42
    assert orders[0]["signal"] == fill_day.isoformat()
    assert orders[0]["option_delta_review"]
    assert book.option_spot_shares == -8
    assert book.option_spot_cash == 824
    assert book.option_spot_fees == 0  # The option sleeve is on the other side of the net order.


def test_combined_hedge_marks_option_delta_and_keeps_self_financing_pnl():
    request = study(review_delta_after_option=True, rules=[{"name": "Combiné", "delta_days": 5, "vega_days": 5}],
                    costs={"order_fee": 2})
    strategy = run_study(request, TAPE, PriceCache())["cases"][0]["strategies"][0]
    assert strategy["option_orders"] > 0
    assert any(row["option_delta_review"] and row["delta_options_units"] for row in strategy["rows"])
    assert any(row["gamma_options"] for row in strategy["rows"])
    for row in strategy["rows"]:
        assert row["delta"] == pytest.approx((row["delta_product_units"] + row["delta_options_units"] + row["shares"]) * row["spot"] * .01)
        assert all(order["signal"] < row["date"] for order in row["orders"] if order.get("option_delta_review"))
        assert row["gamma_net"] == pytest.approx(row["gamma_product"] + row["gamma_options"])
    sleeve = strategy["option_delta_pnl"]
    assert sleeve["option"] == strategy["bridge"]["option"]
    assert strategy["bridge"]["cost"] <= sleeve["cost"] < 0
    assert sum(strategy["bridge"].values()) == pytest.approx(strategy["pnl"])


def test_fixing_stress_replays_recall_and_freezes_pre_close_positions():
    request = study(compute_fixing_stress=True, rules=[{"name": "Produit seul", "delta_days": 0},
                    {"name": "Combiné", "delta_days": 1, "vega_days": 1}])
    item = run_study(request, TAPE, PriceCache())["cases"][0]
    stress, = item["fixing_stresses"]
    assert stress["date"] == "2024-04-02" and stress["barrier"] == "recall"
    assert stress["observed"]["spot"] == 105.
    assert stress["below"]["spot"] == pytest.approx(99.9)
    assert stress["below"]["outcome"] == "continues" and stress["below"]["client_flow"] == 0.
    assert stress["above"]["outcome"] == "recalled" and stress["above"]["client_flow"] == pytest.approx(10_200.)
    naked, combined = stress["strategies"]
    previous = next(row for row in item["strategies"][1]["rows"] if row["date"] == "2024-01-04")
    assert previous["options"] != 0
    assert combined["below"]["spot"] == pytest.approx((99.9 - 105.) * previous["shares"])
    assert naked["below"]["net"] == naked["below"]["product"]
    assert combined["above"]["net"] == pytest.approx(sum(combined["above"][key] for key in ("product", "spot", "option")))
    assert all(row["gamma_options"] == 0 for row in item["strategies"][0]["rows"])
    same = run_study(request.model_copy(update={"compute_fixing_stress": False}), TAPE, PriceCache())["cases"][0]
    assert same["strategies"] == item["strategies"]


def test_fixing_coupon_scenarios_preserve_phoenix_memory():
    request = study(compute_fixing_stress=True, end_date="2024-07-05",
                    terms={"family": "phoenix_memoire", "months": 6, "nominal": 10_000},
                    rules=[{"name": "Produit seul", "delta_days": 0}])
    tape = {"TEST.PA": {"days": ["2024-01-02", "2024-04-02", "2024-07-02", "2024-07-05"],
                        "spots": [100., 65., 70., 71.], "venue": "XPAR"}}
    case = run_study(request, tape, PriceCache())["cases"][0]
    coupon = next(row for row in case["fixing_stresses"] if row["barrier"] == "coupon" and row["date"] == "2024-07-02")
    assert coupon["below"]["client_flow"] == pytest.approx(10_000.)
    assert coupon["above"]["client_flow"] == pytest.approx(10_400.)


def test_daily_pnl_explain_reconciles_market_fixing_cash_and_costs():
    request = study(compute_pnl_explain=True, rules=[{"name": "Produit seul", "delta_days": 0},
                    {"name": "Combiné", "vega_days": 1}], market={"rate": .03, "dividend": 0},
                    dated_volatility=[{"ticker": "TEST.PA", "date": "2024-01-03", "level": .35}],
                    cash_dividends=[{"ticker": "TEST.PA", "ex_date": "2024-01-04", "payment_date": "2024-04-04", "amount": 2.}])
    with_explain = run_study(request, TAPE, PriceCache())["cases"][0]
    plain = run_study(request.model_copy(update={"compute_pnl_explain": False}), TAPE, PriceCache())["cases"][0]
    for strategy, reference in zip(with_explain["strategies"], plain["strategies"]):
        marks = {row["date"]: row for row in strategy["rows"]}
        assert strategy["pnl"] == reference["pnl"]
        assert marks["2024-01-03"]["pnl_explain"]["volatility"] != 0.
        assert marks["2024-01-03"]["pnl_explain"]["theta"] != 0.
        assert marks["2024-04-02"]["pnl_explain"]["fixings"] != 0.
        assert marks["2024-04-05"]["note_cash"] != 0.
        assert marks["2024-04-05"]["pnl_explain"]["fixings"] == 0.
        assert strategy["pnl"] == pytest.approx(strategy["bridge"]["margin"] + sum(row["change"] for row in strategy["rows"]))
        for row in strategy["rows"]:
            explain = row["pnl_explain"]
            assert abs(explain["residual"]) < 1e-8
            assert explain["theta"] == pytest.approx(explain["theta_product"] + explain["theta_options"])
            assert sum(explain[key] for key in ("spot", "volatility", "theta", "fixings", "costs", "funding",
                                                "dividends", "quote_basis", "residual")) == pytest.approx(row["change"], abs=1e-9)
        assert sum(row["pnl_explain"]["funding"] for row in strategy["rows"]) == pytest.approx(strategy["bridge"]["funding"])
        assert sum(row["pnl_explain"]["costs"] for row in strategy["rows"]) == pytest.approx(strategy["bridge"]["cost"])
    hedge = with_explain["strategies"][1]
    rows = {row["date"]: row for row in hedge["rows"]}
    assert rows["2024-01-04"]["pnl_explain"]["dividends"] == 2 * rows["2024-01-03"]["shares"]
    assert rows["2024-04-04"]["pnl_explain"]["dividends"] == 0.


def test_yahoo_cash_dividend_series_is_frozen_and_manual_payment_takes_precedence(monkeypatch):
    ticker = "TEST.PA"
    request = study(cash_dividend_source="yahoo", compute_pnl_explain=True)
    calls = []

    def history(**kwargs):
        calls.append(kwargs)
        return pd.DataFrame(
            {"Close": [101., 102., 105., 101.], "Dividends": [0., 2., 1.5, 9.]},
            index=pd.DatetimeIndex(["2024-01-03", "2024-01-04", "2024-04-02", "2024-04-09"], tz="Europe/Paris"),
        )

    monkeypatch.setattr(market_data, "_HAS_YF", True)
    monkeypatch.setattr(market_data.yf, "Ticker", lambda _: SimpleNamespace(
        history=history, get_history_metadata=lambda: {"currency": "EUR"}))
    tapes = {ticker: {**TAPE[ticker], "source": {"currency": "EUR"}}}
    load_cash_dividend_tapes(request, tapes, {}, lambda: None, lambda _: None)
    assert calls == [{"start": "2024-01-02", "end": "2024-04-09", "auto_adjust": False, "actions": True, "raise_errors": True}]

    case = run_study(request, tapes, PriceCache())["cases"][0]
    assert case["dividend_data"]["rows"][0] == {
        "ticker": ticker, "ex_date": "2024-01-04", "payment_date": "2024-01-04", "amount": 2.,
        "source": "yahoo", "payment_date_estimated": True,
    }
    rows = {row["date"]: row for row in case["strategies"][1]["rows"]}
    entitlement = 2. * rows["2024-01-03"]["shares"]
    assert entitlement != 0.
    assert rows["2024-01-04"]["dividend_cash"] == entitlement
    assert rows["2024-01-04"]["pnl_explain"]["dividends"] == entitlement

    manual = study(cash_dividend_source="yahoo", compute_pnl_explain=True,
                   cash_dividends=[{"ticker": ticker, "ex_date": "2024-01-04", "payment_date": "2024-04-04", "amount": 3.}])
    reused = {ticker: dict(TAPE[ticker])}
    load_cash_dividend_tapes(manual, reused, tapes, lambda: None, lambda _: None)
    assert len(calls) == 1
    corrected = run_study(manual, reused, PriceCache())["cases"][0]
    assert [(row["source"], row["amount"]) for row in corrected["dividend_data"]["rows"]] == [("imported", 3.), ("yahoo", 1.5)]
    rows = {row["date"]: row for row in corrected["strategies"][1]["rows"]}
    assert rows["2024-01-04"]["dividend_cash"] == 0.
    assert rows["2024-04-04"]["dividend_cash"] == pytest.approx(3. * rows["2024-01-03"]["shares"])


def test_yahoo_cash_dividend_unavailable_is_distinct_from_no_observations(monkeypatch):
    ticker = "TEST.PA"
    request = study(cash_dividend_source="yahoo")
    frame = pd.DataFrame({"Close": [101.], "Dividends": [0.]},
                         index=pd.DatetimeIndex(["2024-01-03"], tz="Europe/Paris"))
    monkeypatch.setattr(market_data, "_HAS_YF", True)
    monkeypatch.setattr(market_data.yf, "Ticker", lambda _: SimpleNamespace(
        history=lambda **_: frame, get_history_metadata=lambda: {"currency": "EUR"}))
    tape = {ticker: dict(TAPE[ticker])}
    load_cash_dividend_tapes(request, tape, {}, lambda: None, lambda _: None)
    result = run_study(request, tape, PriceCache())["cases"][0]["dividend_data"]
    assert result["rows"] == [] and result["yahoo_error"] is None

    frame.drop(columns=["Dividends"], inplace=True)
    load_cash_dividend_tapes(request, tape, {}, lambda: None, lambda _: None)
    result = run_study(request, tape, PriceCache())["cases"][0]["dividend_data"]
    assert result["rows"] == [] and "indisponible" in result["yahoo_error"]


def test_vega_only_trades_options_and_keeps_delta_in_the_book():
    request = study(rules=[
        {"name": "Produit seul", "delta_days": 0},
        {"name": "Vega seul", "delta_days": 0, "vega_days": 1},
        {"name": "Delta + vega", "delta_days": 1, "vega_days": 1},
    ], review_delta_after_option=True)
    unhedged, vega_only, combined = run_study(request, TAPE, PriceCache())["cases"][0]["strategies"]
    assert vega_only["spot_orders"] == 0
    assert vega_only["bridge"]["spot"] == 0.
    assert vega_only["option_orders"] == combined["option_orders"] > 0
    assert vega_only["bridge"]["option"] == pytest.approx(combined["bridge"]["option"])
    assert vega_only["option_delta_pnl"] is None
    assert any(row["delta_options_units"] != 0. for row in vega_only["rows"])
    assert vega_only["max_vega"] <= unhedged["max_vega"]
    assert combined["spot_orders"] > 0


def test_option_attribution_reconciles_direct_and_archived_books():
    request = study(compute_pnl_explain=True, rules=[
        {"name": "Delta seul", "delta_days": 1},
        {"name": "Delta + vega", "delta_days": 1, "vega_days": 1},
        {"name": "Vega seul", "delta_days": 0, "vega_days": 1},
    ])
    cache = PriceCache()
    result = run_study(request, TAPE, cache)
    _, combined, vega = result["cases"][0]["strategies"]
    for strategy in (combined, vega):
        attribution = strategy["option_attribution"]
        rows = strategy["rows"]
        delta = sum((old["delta_options_units"] or 0.) * (new["spot"] - old["spot"])
                    for old, new in zip(rows, rows[1:]))
        assert attribution["components"]["delta"] == pytest.approx(delta)
        assert attribution["components"]["theta"] == pytest.approx(
            sum(row["pnl_explain"]["theta_options"] for row in rows))
        assert attribution["components"]["residual"] == pytest.approx(0., abs=1e-8)
        assert sum(attribution["components"].values()) == pytest.approx(strategy["bridge"]["option"])
        assert attribution["costs"] == pytest.approx(-sum(
            order["cost"] for row in rows for order in row["orders"] if order["kind"] == "option"))
        assert attribution["net"] == pytest.approx(attribution["gross"] + attribution["costs"])
        contract = attribution["contracts"][0]
        assert contract["first_trade"] == "2024-01-03"
        assert contract["tenor_days"] == (
            date.fromisoformat(contract["expiry"]) - date.fromisoformat(contract["first_trade"])).days

    compact = replay_issuance(request, TAPE["TEST.PA"], "TEST.PA", request.launches[0],
                              HedgePricer(request, cache), request.rules, QuoteBook([]), lambda: None,
                              lambda: None, detail=False)
    compact_vega = compact["strategies"][-1]
    assert compact_vega["rows"] == []
    assert compact_vega["option_attribution"] == vega["option_attribution"]

    archived = json.loads(json.dumps(result))
    for strategy in archived["cases"][0]["strategies"]:
        strategy.pop("option_attribution")
    add_archived_option_attribution(archived)
    for strategy, original in zip(archived["cases"][0]["strategies"], result["cases"][0]["strategies"]):
        restored, direct = strategy["option_attribution"], original["option_attribution"]
        assert restored["components"] == pytest.approx(direct["components"], abs=1e-8)
        assert restored["contracts"] == direct["contracts"]
        assert restored["reconstructed"] is bool(original["option_orders"])


def test_solver_combined_candidates_reuse_vanilla_from_vega_only_rules():
    request = study(mode="solve", rules=[
        {"name": "Vega seul", "delta_days": 0, "vega_days": 3, "option_kind": "call", "option_months": 9},
    ])
    generated = [candidate for candidate in study_rules(request) if candidate.name.startswith("Delta + vega")]
    assert [(candidate.delta_days, candidate.vega_days, candidate.option_kind, candidate.option_months)
            for candidate in generated] == [(1, 5, "call", 9), (1, 10, "call", 9)]


def test_option_pnl_separates_quote_basis_from_theta_and_expiry():
    pricer = HedgePricer(study(), PriceCache())
    start, end = date(2024, 1, 2), date(2024, 1, 3)
    option = Vanilla(date(2024, 7, 2), 95., "put")
    model = pricer.vanilla(option, "TEST.PA", start, 100.)["price"]
    period = ExplainPeriod(start, end, 100., 100.)
    result = period.option(pricer, "TEST.PA", option, -2, -2 * (model + 1), SimpleNamespace(bid=4, ask=6), None)
    assert result.theta > 0.
    assert result.spot == result.volatility == result.fixing == 0.
    assert result.theta + result.quote_basis == pytest.approx(-10 + 2 * (model + 1))
    expiring = Vanilla(end, 105., "put")
    result = period.option(pricer, "TEST.PA", expiring, 2, 10., None, 100.)
    assert result.fixing != 0.
    assert result.theta + result.fixing + result.quote_basis == pytest.approx(0.)


def test_daily_pnl_with_stable_market_is_theta_before_any_fixing():
    request = study(compute_pnl_explain=True, end_date="2024-01-03",
                    rules=[{"name": "Produit seul", "delta_days": 0}])
    tape = {"TEST.PA": {"days": ["2024-01-02", "2024-01-03"], "spots": [100., 100.], "venue": "XPAR"}}
    mark = run_study(request, tape, PriceCache())["cases"][0]["strategies"][0]["rows"][-1]
    explain = mark["pnl_explain"]
    assert explain["theta"] == pytest.approx(mark["change"])
    assert explain["spot"] == explain["volatility"] == explain["fixings"] == 0.


def test_option_review_after_rejection_keeps_the_held_contract():
    request = study(review_delta_after_option=True, option_execution="quotes",
                    option_quotes=[{"ticker": "TEST.PA", "date": "2024-01-02", "expiry": "2024-07-02",
                                    "strike": 90., "kind": "put", "bid": 1., "ask": 1.2, "multiplier": 2.}],
                    rules=[{"name": "Combiné", "delta_days": 5, "vega_days": 5}])
    pricer = HedgePricer(request, PriceCache())
    old = Vanilla(date(2024, 6, 3), 91., "put", 2.)
    new = Vanilla(date(2024, 7, 2), 90., "put", 2.)
    book = Book(request.rules[0], 10_000., 0., positions={old: -10})
    book.pending = Intent(date(2024, 1, 2), spot_size=20., spot_if_rejected=35., option_targets={new: -30},
                          option_spot_size=-30., option_spot_if_rejected=-15.)
    quotes = QuoteBook(request.option_quotes)
    orders = []
    day = date(2024, 1, 3)
    review = execute(book, "TEST.PA", day, 101., pricer, quotes, orders)
    assert review and book.positions == {old: -10}
    assert [order["kind"] for order in orders] == ["rejected", "spot"]
    assert book.shares == 35 and book.option_spot_shares == -15
    signal(book, "TEST.PA", day, 101., 1, True, {"delta": .005}, {old: {"delta": -.4}}, pricer, quotes, "XPAR",
           option_delta_review=review)
    assert book.pending.spot_size == 42


@pytest.mark.parametrize(("limit", "expected_old", "expected_new"), [(100, -30, -40), (50, -9, -41)])
def test_forward_review_selects_the_current_strike_and_sizes_the_residual(limit, expected_old, expected_new):
    request = study(
        rules=[{"name": "Recentrage", "vega_days": 5, "option_strike_mode": "forward"}],
        costs={"max_option_contracts": limit},
    )
    old = Vanilla(date(2024, 7, 2), 24.3, "put")
    new = Vanilla(old.expiry, 18., "put")
    book = Book(request.rules[0], 10_000., 0., positions={old: -30})
    pricer = SimpleNamespace(
        request=request,
        forward=lambda _ticker, _asof, spot, _maturity: spot,
        vanilla=lambda contract, *_: {"price": 2., "delta": -.30, "vega": .1},
    )
    day = date(2024, 2, 1)
    risks = {old: {"price": 5., "vega": .004, "delta": -.9}}
    signal(book, "TEST.PA", day, 20., 5, True, {"vega": -.00041, "delta": .002}, risks, pricer, QuoteBook([]), "XPAR")
    assert book.pending.option_targets == {old: expected_old, new: expected_new}
    orders = []
    assert execute(book, "TEST.PA", date(2024, 2, 2), 20., pricer, QuoteBook([]), orders)
    assert book.positions == {old: expected_old, new: expected_new}
    assert sum(map(abs, book.positions.values())) <= limit
    option_delta = expected_old * -.9 + expected_new * -.3
    assert book.shares == round(20. - option_delta)


def test_multi_series_forward_replay_reconciles_market_effects_and_live_positions():
    request = study(end_date="2024-01-08", compute_pnl_explain=True, review_delta_after_option=True, rules=[
        {"name": "Forward", "vega_days": 1, "option_strike_mode": "forward"},
    ])
    tape = {"TEST.PA": {"days": ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"],
                       "spots": [100., 80., 70., 75., 70.], "venue": "XPAR"}}
    strategy, = run_study(request, tape, PriceCache())["cases"][0]["strategies"]
    rows = strategy["rows"]
    assert any(len(row["option_positions"]) > 1 for row in rows)
    first_fill = next(order for order in rows[1]["orders"] if order["kind"] == "option")
    first_position, = rows[1]["option_positions"]
    assert first_fill["risk_at_signal"]["spot"] == rows[0]["spot"]
    assert first_fill["risk_at_execution"]["spot"] == rows[1]["spot"]
    assert first_fill["risk_at_execution"]["mid"] == first_fill["mid"] == first_position["unit_price"]
    assert first_fill["risk_at_execution"]["delta_units"] == pytest.approx(first_position["delta_units"])
    assert first_fill["risk_at_execution"]["vega"] == pytest.approx(first_position["vega"])
    assert first_fill["risk_at_execution"]["vega"] < 0
    assert rows[0]["hedge_target"]["shares"] == rows[1]["shares"]
    assert rows[0]["hedge_target"]["vega"] == pytest.approx(rows[0]["vega_product"] + first_fill["risk_at_signal"]["vega"])
    for row in rows:
        positions = row["option_positions"]
        assert row["delta_options_units"] == pytest.approx(sum(position["delta_units"] for position in positions))
        assert row["vega"] == pytest.approx(row["vega_product"] + row["vega_options"])
        assert row["option_hedge"] == pytest.approx(sum(position["value"] for position in positions))
        assert row["pnl_explain"]["residual"] == pytest.approx(0., abs=1e-8)
    assert sum(strategy["bridge"].values()) == pytest.approx(strategy["pnl"])
    assert strategy["option_attribution"]["components"]["residual"] == pytest.approx(0., abs=1e-8)


def test_vanilla_black_matches_monte_carlo_and_put_call_parity():
    today, expiry = date(2024, 1, 2), date(2024, 7, 2)
    call = Vanilla(expiry, 105, "call")
    put = Vanilla(expiry, 105, "put")
    bs = HedgePricer(study(), PriceCache())
    mc = HedgePricer(study(vanilla_engine="mc", paths=8192), PriceCache())
    call_bs = bs.vanilla(call, "TEST.PA", today, 100.)["price"]
    put_bs = bs.vanilla(put, "TEST.PA", today, 100.)["price"]
    assert call_bs - put_bs == pytest.approx(-5)
    output = mc.vanilla(call, "TEST.PA", today, 100.)
    assert output["ic95"][0] - .1 < call_bs < output["ic95"][1] + .1
    smile = HedgePricer(study(market={"model": "localvol", "rate": 0, "dividend": 0}), PriceCache())
    assert smile.vanilla(Vanilla(expiry, 80, "put"), "TEST.PA", today, 100.)["implied_vol"] > .22


def test_stm_put_vega_is_in_euros_per_point_per_unit_and_scales_once():
    today, expiry = date(2024, 1, 2), date(2024, 4, 2)
    spot, strike, vol, rate, dividend = 44.58000183105469, 40.2221, .33790440392624754, .03, .02
    put = Vanilla(expiry, strike, "put", 100)
    request = study(market=dict(rate=rate, dividend=dividend, volatility=vol))
    pricer = HedgePricer(request, PriceCache())
    mark = pricer.vanilla(put, "TEST.PA", today, spot, {"delta", "vega"})
    t = yearfrac(today, expiry)
    d1 = (log(spot / strike) + (rate - dividend + vol**2 / 2) * t) / (vol * sqrt(t))
    exact_vega_per_point = spot * exp(-dividend * t - d1**2 / 2) / sqrt(2 * pi) * sqrt(t) * .01
    assert mark["vega"] == pytest.approx(exact_vega_per_point, rel=.002)
    assert mark["vega"] == pytest.approx(.06868899271351114)
    assert pricer.vanilla(Vanilla(expiry, strike, "call"), "TEST.PA", today, spot, {"vega"})["vega"] == pytest.approx(mark["vega"])
    assert option_trade_risk(mark, -1000, put.multiplier, spot, mark["price"])["vega"] == pytest.approx(-6868.899271351114)


def test_option_limits_count_gross_units_and_joint_shocks_with_the_option_delta():
    day, expiry = date(2024, 1, 2), date(2024, 4, 2)
    put, call = Vanilla(expiry, 95., "put", 100), Vanilla(expiry, 105., "call", 50)
    request = study(rules=[dict(name="Limites", vega_days=5, option_notional_limit=2.,
                               option_stress=dict(spot_move=.15, vol_move=.10, loss_limit=.02))])
    pricer = HedgePricer(request, PriceCache())
    book = Book(request.rules[0], 10_000., 0.)
    guard = OptionGuard(pricer, "TEST.PA", day, 100., book.rule)
    portfolio = {put: -10, call: -1}
    notional, loss = guard.measure(portfolio)
    assert notional == 105_000.
    assert loss > 200.
    candidates = guard.limit(book, portfolio)
    assert guard.breach(*guard.measure(candidates)) == (False, False)
    assert book.option_notional_limits == book.option_stress_limits == 1
    base = pricer.vanilla(put, "TEST.PA", day, 100., {"delta"})
    shocked = pricer.vanilla(put, "TEST.PA", day, 85., volatility_shift=.10)
    assert guard.scenario_moves(put)[1] == pytest.approx(100 * (shocked["price"] - base["price"] + 15 * base["delta"]))


def test_guard_resizes_after_a_spot_gap_and_adjusts_the_associated_stock_target():
    day, expiry = date(2024, 1, 2), date(2024, 4, 2)
    request = study(rules=[dict(name="Cap", vega_days=5, option_notional_limit=.10)])
    pricer = HedgePricer(request, PriceCache())
    contract = Vanilla(expiry, 90., "put")
    risk = pricer.vanilla(contract, "TEST.PA", day, 100., {"delta", "vega"})
    book = Book(request.rules[0], 10_000., 0.)
    book.pending = Intent(day, option_targets={contract: -10}, note_delta_at_signal=-5.,
                          signal_spot=100., option_risks_at_signal={contract: risk})
    execution = day + timedelta(days=1)
    guard = OptionGuard(pricer, "TEST.PA", execution, 125., book.rule)
    execute(book, "TEST.PA", execution, 125., pricer, QuoteBook([]), [], guard=guard)
    assert book.positions == {contract: -8}
    assert book.shares == round(5. + 8. * risk["delta"])
    assert book.option_notional_limits == 1


def test_short_vega_target_uses_the_signed_book_exposure_and_risk_budget():
    from backend.app.core.hedge_study import HedgeVegaTarget

    policy = HedgeVegaTarget(vega_budget=.02, vol_shock=.05)
    favorable = signed_vega_target(policy, 8000, 1_000_000, (.40, .03))
    assert favorable["regime"] == "favorable" and favorable["requested_vega"] == 6000
    assert favorable["target_vega"] == 4000
    adverse = signed_vega_target(policy, -8000, 1_000_000, (.40, .03))
    assert adverse["regime"] == "adverse" and adverse["target_vega"] == -2000
    fallback = signed_vega_target(policy, -8000, 1_000_000, None)
    assert fallback["regime"] == "unavailable" and fallback["target_vega"] == -4000


def test_short_volatility_signal_is_causal_and_does_not_bridge_missing_closes():
    days = [(date(2024, 1, 2) + timedelta(days=i)).isoformat() for i in range(10)]
    closes = [100., 101., 100., 101., 100., 101., 100., 104., 106., 109.]
    key = (5, 1)
    signal = short_volatility_signals({"days": days, "closes": closes}, [key])[key]
    assert days[5] not in signal and signal[days[7]][1] > 0.
    future = short_volatility_signals({"days": days, "closes": closes[:8] + [120., 60.]}, [key])[key]
    assert future[days[7]] == signal[days[7]]
    missing = short_volatility_signals({"days": days, "closes": [*closes[:4], None, *closes[5:]]}, [key])[key]
    assert days[7] not in missing


def test_joint_stress_blocks_extra_vega_orders_but_keeps_the_delta_order():
    request = study(rules=[dict(name="Cible", vega_days=5, vega_target=dict(mode="fixed", portfolio_loss_limit=.01))])
    day = date(2024, 1, 2)
    book = Book(request.rules[0], 10_000., 0.)
    pnl_under_shock = SimpleNamespace(loss=lambda positions, shares: 900. if positions else 300.)
    pricer = HedgePricer(request, PriceCache())
    journal = {}
    signal(book, "TEST.PA", day, 100., 0, True, {"vega": -.02, "delta": .003}, {}, pricer, QuoteBook([]), "XPAR",
           journal=journal, portfolio_shock=pnl_under_shock)
    assert book.pending.option_targets is None and book.pending.spot_size == 30
    decision = journal["vega_decision"]
    assert decision["stress_blocked"] and decision["stress_before"] == decision["stress_planned"] == 300.
    assert decision["stress_candidate"] == 900. and decision["target_vega"] == 40.


def test_full_shock_reprices_the_sold_product_stock_and_options_signed():
    request = study()
    day = date(2024, 1, 2)
    pricer = SimpleNamespace(
        request=request,
        exotic=lambda *args, pricing_spot, volatility_shift: {"price": 1. + (pricing_spot - 100.) / 1000. - volatility_shift},
        vanilla=lambda contract, ticker, day, spot, volatility_shift=0.: {"price": 5. - (spot - 100.) / 10. + volatility_shift},
    )
    shock = PortfolioShock(pricer, None, "TEST.PA", day, 100., ([], []), 1., .10, .05)
    put = Vanilla(date(2024, 4, 2), 95., "put", 2)
    assert shock.loss({}, 10.) == pytest.approx(500.)
    assert shock.loss({put: -10}, 8.) == pytest.approx(499.)


@pytest.mark.parametrize("model", ["heston", "localvol"])
def test_exotic_model_changes_the_launch_and_dates_the_smile(model):
    flat = run_study(study(mode="launch"), TAPE, PriceCache())["cases"][0]["issue"]
    variant = study(
        mode="launch", market={"model": model, "rate": 0, "dividend": 0},
        dated_volatility=[{"ticker": "TEST.PA", "date": "2024-01-02", "level": .32}],
    )
    with_smile = run_study(variant, TAPE, PriceCache())["cases"][0]["issue"]
    assert with_smile["vol_source"] == "dated"
    assert abs(with_smile["desk_price"] - flat["desk_price"]) > .001


def test_stoxx_closings_are_filtered_and_converted_to_decimal(monkeypatch):
    response = httpx.Response(200, request=httpx.Request("GET", hedge_market_vol.VSTOXX_URL), text=(
        "Date;Symbol;Indexvalue\n29.12.2023;V2TX;13.5747\n02.01.2024;V2TX;14.4914\n"
        "03.01.2024;OTHER;30\n04.01.2024;V2TX;14.3099\n"
    ))
    monkeypatch.setattr(hedge_market_vol.httpx, "get", lambda *a, **k: response)
    snapshot = hedge_market_vol.load_vstoxx(date(2024, 1, 2), date(2024, 1, 3))
    assert snapshot["levels"] == {"2024-01-02": pytest.approx(.144914)}
    assert snapshot["provider"] == "STOXX" and snapshot["series"] == "V2TX"
    with pytest.raises(ValueError, match="Aucune clôture"):
        hedge_market_vol.load_vstoxx(date(2024, 1, 3), date(2024, 1, 3))


def test_realized_vol_can_price_any_ticker_and_uses_only_trailing_closes(monkeypatch):
    ticker = "TEST.PA"
    strike = date(2024, 1, 2)
    sessions = session_calendar("XPAR", 2024).sessions_in_range("2023-08-01", "2024-01-04")
    days = [session.date().isoformat() for session in sessions[-63:]]
    prices = [100. * 1.01**index for index in range(61)] + [250., 240.]
    history = {"dates": days, "prices": {ticker: prices}, "sources": {ticker: {"provider": "TEST"}}}

    def adjusted(symbols, start, end, **kwargs):
        assert symbols == [ticker] and kwargs == {"adjusted": True, "raw_history": True}
        assert start < days[0] and end == "2024-01-03"
        return history

    monkeypatch.setattr(hedge_market_vol, "load_hist_prices", adjusted)
    snapshot = hedge_market_vol.load_realized_volatility(ticker, strike, date(2024, 1, 3))
    assert snapshot["levels"]["2024-01-02"] == pytest.approx(.1579566054)
    assert snapshot["levels"]["2024-01-03"] > snapshot["levels"]["2024-01-02"]
    assert "2024-01-04" not in snapshot["levels"]
    tapes = {ticker: {**TAPE[ticker], "realized": snapshot}}
    item = run_study(study(volatility_source="realized", end_date="2024-01-04"), tapes, PriceCache())["cases"][0]
    assert item["issue"]["vol_source"] == "realized"
    assert item["issue"]["volatility_level"] == snapshot["levels"]["2024-01-02"]
    assert item["volatility_usage"] == {"realized": 2, "manual": 1}


def test_hedge_pricer_volatility_matches_session_aware_pricer(monkeypatch):
    ticker = "TEST.PA"
    dates = [session.date().isoformat() for year in (2022, 2023, 2024)
             for session in session_calendar("XPAR", year).sessions_in_range(f"{year}-01-01", f"{year}-12-31")]
    values = {day: 100. * (1.002**index) * (1 + (index % 7) * .007) for index, day in enumerate(dates)}
    calls = []
    omitted = set()

    def adjusted(symbols, start, end, **kwargs):
        assert symbols == [ticker] and kwargs == {"adjusted": True, "raw_history": True}
        calls.append((start, end))
        selected = [day for day in dates if start <= day <= end and day not in omitted]
        return {"dates": selected, "prices": {ticker: [values[day] for day in selected]},
                "sources": {ticker: {"provider": "TEST"}}, "observation_dates": {ticker: selected}}

    monkeypatch.setattr(hedge_market_vol, "load_hist_prices", adjusted)
    monkeypatch.setattr(market_data, "load_hist_prices", adjusted)
    monkeypatch.setattr(market_data, "dividend_profile", lambda *a: {})
    start, end = date(2024, 1, 2), date(2024, 1, 6)
    snapshot = hedge_market_vol.load_pricer_volatility(ticker, start, end)
    assert len(calls) == 1 and snapshot["calendar"] == "XPAR"
    for day, level in snapshot["levels"].items():
        pricer = market_data.load_hist_vol([ticker], asof=day, window_days=252, session_aware=True)
        assert level == pricer["vols"][ticker]
        assert snapshot["observations"][day] == {"date": pricer["asof_effective"], "returns": 252}
    assert snapshot["observations"]["2024-01-06"]["date"] == "2024-01-05"

    tapes = {ticker: {**TAPE[ticker], "pricer": snapshot}}
    item = run_study(study(volatility_source="pricer", end_date="2024-01-04"), tapes, PriceCache())["cases"][0]
    assert item["issue"]["vol_source"] == "pricer"
    assert item["issue"]["volatility_observation"] == {"date": "2024-01-02", "returns": 252}
    for row in item["strategies"][0]["rows"]:
        assert row["volatility_level"] == snapshot["levels"][row["date"]]

    omitted.add("2024-01-04")
    incomplete = hedge_market_vol.load_pricer_volatility(ticker, start, end)
    assert list(incomplete["levels"]) == ["2024-01-02", "2024-01-03"]

    # A missing session drops out when the rolling warm-up moves past it.
    omitted.clear()
    omitted.add("2022-08-22")
    rolling = hedge_market_vol.load_pricer_volatility(ticker, start, date(2024, 3, 1))
    assert "2024-01-02" not in rolling["levels"]
    assert "2024-01-09" in rolling["levels"]
    for day, level in rolling["levels"].items():
        pricer = market_data.load_hist_vol([ticker], asof=day, window_days=252, session_aware=True)
        assert level == pricer["vols"][ticker]

    # A provider may expose an intraday bar before the exchange close. The
    # in-progress bar is ignored on that date, then eligible for later windows.
    omitted.clear()
    from backend.app import runtime
    before_close = lambda: datetime(2024, 1, 4, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(runtime, "business_now", before_close)
    monkeypatch.setattr(hedge_market_vol, "business_now", before_close)
    pending = hedge_market_vol.load_pricer_volatility(ticker, start, end)
    for day, level in pending["levels"].items():
        pricer = market_data.load_hist_vol([ticker], asof=day, window_days=252, session_aware=True)
        assert level == pricer["vols"][ticker]
        assert pending["observations"][day]["date"] == pricer["asof_effective"]
    assert pending["observations"]["2024-01-04"]["date"] == "2024-01-03"


def test_euro_stoxx_50_pricer_volatility_leaves_out_the_returns_across_yahoo_gaps(monkeypatch):
    # Yahoo publishes ^STOXX50E on the SIX calendar: 2 January, Ascension, Whit
    # Monday and 1 August are missing on Eurex sessions. Until 05/12/2026 no
    # date of a study got a Pricer volatility, and the Pricer itself failed.
    ticker = "^STOXX50E"
    dates = [session.date().isoformat() for year in (2022, 2023, 2024)
             for session in session_calendar("XSWX", year).sessions_in_range(f"{year}-01-01", f"{year}-12-31")]
    values = {day: 4000. * (1.002**index) * (1 + (index % 7) * .007) for index, day in enumerate(dates)}

    def adjusted(symbols, start, end, **kwargs):
        selected = [day for day in dates if start <= day <= end]
        return {"dates": selected, "prices": {ticker: [values[day] for day in selected]},
                "sources": {ticker: {"provider": "YAHOO_FINANCE"}}, "observation_dates": {ticker: selected}}

    monkeypatch.setattr(hedge_market_vol, "load_hist_prices", adjusted)
    monkeypatch.setattr(market_data, "load_hist_prices", adjusted)
    monkeypatch.setattr(market_data, "dividend_profile", lambda *a: {})
    snapshot = hedge_market_vol.load_pricer_volatility(ticker, date(2024, 1, 2), date(2024, 1, 6))
    assert snapshot["calendar"] == "XEUR"
    assert {"2023-01-02", "2023-05-18", "2023-05-29", "2023-08-01", "2024-01-02"} <= set(snapshot["provider_gaps"])
    assert list(snapshot["levels"]) == ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-06"]
    for day, level in snapshot["levels"].items():
        pricer = market_data.load_hist_vol([ticker], asof=day, window_days=252, session_aware=True)
        assert not pricer.get("error"), pricer.get("error")
        assert level == pricer["vols"][ticker]
        assert snapshot["observations"][day] == {"date": pricer["asof_effective"], "returns": 252}
    # 2 January 2024 is itself a gap: its window ends on the last published close.
    assert snapshot["observations"]["2024-01-02"]["date"] == "2023-12-29"
    excluded = market_data.load_hist_vol([ticker], asof="2024-01-05", window_days=252, session_aware=True)
    assert excluded["session_qualification"]["excluded_returns"] == [
        "2023-01-03", "2023-05-19", "2023-05-30", "2023-08-02", "2024-01-03"]


def _sx5e_tape(first, last):
    days = [session.date().isoformat() for session in session_calendar("XSWX", 2023).sessions_in_range(first, "2023-12-31")]
    days += [session.date().isoformat() for session in session_calendar("XSWX", 2024).sessions_in_range("2024-01-01", last)]
    return {"days": days, "spots": [4500. + index for index in range(len(days))], "venue": "XEUR",
            "start": first, "end": last}


def test_a_euro_stoxx_50_strike_on_a_yahoo_gap_takes_the_previous_close():
    # Decided by Philippe on 05/12/2026: on a session Yahoo leaves without a
    # close, the strike, a fixing or a mark takes the previous published close.
    ticker = "^STOXX50E"
    request = study(tickers=[ticker], end_date="2024-01-05")
    raw = _sx5e_tape("2023-12-15", "2024-01-10")
    friday = raw["spots"][raw["days"].index("2023-12-29")]
    unfilled = {**raw, "days": list(raw["days"]), "spots": list(raw["spots"])}
    freeze_spot_sessions(unfilled)
    with pytest.raises(ValueError, match="strike de \\^STOXX50E le 2024-01-02"):
        run_study(request, {ticker: unfilled}, PriceCache())

    tape = {**raw, "days": list(raw["days"]), "spots": list(raw["spots"])}
    freeze_spot_sessions(tape)
    fill_provider_gaps(tape, ticker)
    fill = {"date": "2024-01-02", "source_date": "2023-12-29", "close": friday}
    assert tape["provider_gap_fills"] == [fill]
    assert tape["spots"][tape["days"].index("2024-01-02")] == friday
    fill_provider_gaps(tape, ticker)
    assert tape["provider_gap_fills"] == [fill] and tape["days"].count("2024-01-02") == 1

    item = run_study(request, {ticker: tape}, PriceCache())["cases"][0]
    assert item["issue"]["strike_date"] == "2024-01-02" and item["issue"]["spot"] == friday
    assert item["previous_close_fills"] == [fill]


def test_pricer_volatility_failure_names_the_cause_at_both_ends(monkeypatch):
    ticker = "TEST.PA"
    dates = [session.date().isoformat() for session in session_calendar("XPAR", 2024).sessions_in_range("2024-01-02", "2024-01-10")]
    monkeypatch.setattr(hedge_market_vol, "load_hist_prices", lambda *a, **k: {
        "dates": dates, "prices": {ticker: [100. + index for index in range(len(dates))]},
        "sources": {ticker: {"provider": "TEST"}}, "observation_dates": {ticker: dates}})
    with pytest.raises(ValueError) as failure:
        hedge_market_vol.load_pricer_volatility(ticker, date(2023, 12, 20), date(2024, 1, 10))
    message = str(failure.value)
    assert message.startswith(f"Volatilité du Pricer indisponible sur la période de {ticker}. Au 2023-12-20 : aucune clôture")
    assert message.endswith("Au 2024-01-10 : 6 rendements (minimum 20).")


def test_short_volatility_signal_leaves_out_the_return_across_a_provider_gap():
    days = [(date(2024, 5, 6) + timedelta(days=i)).isoformat() for i in range(9)]
    closes = [100., 101., 99., 102., 100., None, 110., 109., 111.]
    key = (3, 1)
    # Day 5 is a known gap: it leaves the grid and the 4 → 6 return is left out.
    snapshot = {"days": days[:5] + days[6:], "closes": closes[:5] + closes[6:], "return_breaks": [5]}
    signal = short_volatility_signals(snapshot, [key])[key]
    squared = lambda left, right: log(right / left) ** 2
    after_gap = sqrt((squared(101., 99.) + squared(99., 102.) + squared(102., 100.)) * 252 / 3)
    assert signal[days[6]] == pytest.approx((after_gap, 0.))
    following = sqrt((squared(99., 102.) + squared(102., 100.) + squared(110., 109.)) * 252 / 3)
    assert signal[days[7]] == pytest.approx((following, following - after_gap))
    # Bridging the gap would count the two-session move 100 → 110 as one session.
    bridged = short_volatility_signals({**snapshot, "return_breaks": []}, [key])[key]
    assert bridged[days[7]][0] > following + .4
    # With the gap kept as a missing close, the windows around it were all lost.
    missing = short_volatility_signals({"days": days, "closes": closes}, [key])[key]
    assert days[6] not in missing and days[7] not in missing


def test_volatility_selection_changes_price_and_records_missing_dates():
    ticker = "^STOXX50E"
    options = dict(tickers=[ticker], end_date="2024-01-04", rules=[{"name": "Produit seul", "delta_days": 0}],
                   dated_volatility=[{"ticker": ticker, "date": "2024-01-02", "level": .35}])
    tapes = {ticker: {**TAPE["TEST.PA"], "vstoxx": {"levels": {"2024-01-02": .144914, "2024-01-04": .143099}}}}
    manual = run_study(study(volatility_source="manual", **options), tapes, PriceCache())["cases"][0]
    imported = run_study(study(volatility_source="imported", **options), tapes, PriceCache())["cases"][0]
    proxy = run_study(study(volatility_source="vstoxx", **options), tapes, PriceCache())["cases"][0]
    assert manual["issue"]["volatility_level"] == .22
    assert imported["issue"]["volatility_level"] == .35
    assert proxy["issue"]["volatility_level"] == .144914
    assert len({case["issue"]["desk_price"] for case in (manual, imported, proxy)}) == 3
    assert proxy["volatility_usage"] == {"vstoxx": 2, "manual": 1}
    assert [(row["vol_source"], row["volatility_level"]) for row in proxy["strategies"][0]["rows"]] == [
        ("vstoxx", .144914), ("manual", .22), ("vstoxx", .143099),
    ]
    with pytest.raises(ValueError, match="Euro Stoxx 50"):
        study(volatility_source="vstoxx")
    with pytest.raises(ValueError, match="Importer des volatilités sur la période"):
        study(volatility_source="imported")


def test_solver_excludes_reserved_tickers_and_unsettled_outcomes_from_training():
    request = study(
        tickers=["TEST.PA", "HOLD.PA"], mode="solve",
        search={"train_min": 3, "holdout_tickers": ["HOLD.PA"], "budget_bp": 100, "objective": "terminal"},
        rules=[{"name": "Bande", "delta_band_bp": 5}],
    )
    from backend.app.core.hedge_search import study_rules

    rules = study_rules(request)

    def case(index, ticker, strike, end, closed=True):
        strategies = []
        for rule in rules:
            benefit = 3 if rule.name == "Bande" else 0
            strategies.append({
                "name": rule.name, "pnl_bp": index + benefit, "cost_bp": 2,
                "spot_orders": 2, "option_orders": 0, "rejected": 0,
            })
        return {"id": f"{ticker}/{index}", "ticker": ticker, "issue": {"strike_date": strike},
                "closed": closed, "end": end, "regime": "low", "strategies": strategies}

    cases = [case(i, "TEST.PA", f"202{i}-01-01", f"202{i}-06-01") for i in range(3)]
    cases += [case(3, "TEST.PA", "2023-01-01", "2025-01-01", False),
              case(4, "HOLD.PA", "2024-01-01", "2024-06-01")]
    output = solve_study(cases, request, rules)
    assert output["training"] == 3
    assert output["rules"][0]["name"] == BASELINE
    assert output["validation"] == [{
        "id": "HOLD.PA/4", "ticker": "HOLD.PA", "regime": "low", "holdout": True,
        "training": 3, "regime_training": 3, "global": "Bande", "regime_rule": "Bande",
    }]
    assert output["held_out"]["global"]["tail_gain_bp"] == 3
    assert not output["held_out"]["global"]["conclusive"]


def test_solver_ranks_drawdown_and_enforces_desk_limits():
    request = study(mode="solve", search={"train_min": 3, "max_vega_bp": 10, "require_no_refusals": True})
    from backend.app.core.hedge_study import HedgeRule

    rules = [HedgeRule(name=name) for name in (BASELINE, "Risque réduit", "Vega résiduel", "Refus")]
    strategies = [dict(name=rule.name, pnl_bp=pnl, drawdown_bp=drawdown, max_vega_bp=vega, rejected=rejected,
                       cost_bp=2, spot_orders=2, option_orders=0)
                  for rule, pnl, drawdown, vega, rejected in zip(rules, (40, 10, 5, 1), (80, 20, 10, 5),
                                                                 (5, 2, 15, 2), (0, 0, 0, 1))]
    cases = [dict(id=str(i), ticker="TEST.PA", closed=True, regime="low", end=f"202{i}-06-01",
                  issue={"strike_date": f"202{i}-01-01"}, strategies=strategies) for i in range(7)]
    result = solve_study(cases, request, rules)
    assert result["objective"] == "drawdown"
    assert [row["name"] for row in result["frontier"] if row["admissible"]] == ["Risque réduit", BASELINE]
    assert {row["name"]: row["breaches"] for row in result["frontier"] if not row["admissible"]} == {
        "Vega résiduel": ["max_vega_bp"], "Refus": ["rejected"],
    }
    assert all(pick["global"] == "Risque réduit" for pick in result["validation"])
    score = result["chronological"]["global"]
    assert score["risk_gain_bp"] == 60 and score["tail_gain_bp"] == -30
    assert score["blocks"] == 4 and not score["conclusive"]


def test_spot_calendar_distinguishes_holiday_from_missing_close():
    tape = {"start": "2023-12-29", "end": "2024-01-05", "venue": "XPAR",
            "days": ["2024-01-02", "2024-01-03", "2024-01-05"], "spots": [100., 98., 96.]}
    freeze_spot_sessions(tape)
    assert "2024-01-01" not in tape["spot_sessions"] and "2024-01-04" in tape["spot_sessions"]
    request = study(launches=["2024-01-01"], end_date="2024-01-03")
    result = run_study(request, {"TEST.PA": tape}, PriceCache())["cases"][0]
    assert result["requested_launch"] == "2024-01-01"
    assert result["issue"]["strike_date"] == "2024-01-02" and result["spot_calendar"] == "XPAR"
    with pytest.raises(ValueError, match="Clôture manquante ou invalide.*2024-01-04, séance ouverte"):
        run_study(study(end_date="2024-01-05"), {"TEST.PA": tape}, PriceCache())
    with pytest.raises(ValueError, match="pour le strike.*2024-01-04"):
        run_study(study(launches=["2024-01-04"], end_date="2024-01-05"), {"TEST.PA": tape}, PriceCache())


@pytest.mark.parametrize("position,target,other_leg,bid,slippage", [
    (0, -5, False, 0., 0.), (5, 0, False, 0., 0.), (5, 0, True, 0., 0.), (0, -5, False, .1, 25.),
])
def test_option_sell_without_executable_bid_rejects_whole_order(position, target, other_leg, bid, slippage):
    day, expiry = date(2024, 1, 3), date(2024, 2, 2)
    contract, replacement = Vanilla(expiry, 90., "put", 100.), Vanilla(expiry, 89., "put", 100.)
    quotes = [OptionQuote(ticker="TEST.PA", date=day, expiry=expiry, strike=strike, kind="put",
                          bid=bid if strike == 90. else 1., ask=1., multiplier=100.) for strike in (90., 89.)]
    request = study(option_execution="quotes", option_quotes=quotes, costs={"option_slippage_pct": slippage},
                    rules=[dict(name="Vega", delta_days=0, vega_days=5)])
    previous = {contract: position} if position else {}
    targets = {contract: target} if target else {}
    if other_leg:
        targets[replacement] = 5
    book = Book(request.rules[0], 10_000., 0., positions=previous.copy(), pending=Intent(day, option_targets=targets))
    orders = []
    execute(book, "TEST.PA", day, 98., SimpleNamespace(request=request), QuoteBook(quotes), orders)
    assert book.positions == previous and book.cash == 10_000. and book.fees == 0.
    assert len(orders) == 1 and orders[0]["kind"] == "rejected" and "prix acheteur" in orders[0]["reason"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop worker transport")
def test_windows_worker_completes_an_archived_hedge_study_without_spawn(tmp_path, monkeypatch):
    from sqlmodel import Session, SQLModel, create_engine

    from backend.app.core.compute import hedge_worker
    from backend.app.db.models import HedgeStudyRun
    from backend.tests.integrity_fixtures import seeded_session

    def reject_spawn(*args, **kwargs):
        pytest.fail("The Windows desktop worker must avoid multiprocessing.Process")

    monkeypatch.setattr(hedge_worker.get_context("spawn"), "Process", reject_spawn)
    monkeypatch.setattr(hedge_worker, "HEDGE_TIMEOUT_SECONDS", 45.)
    monkeypatch.setenv("STRUCTURA_DATA_DIR", str(tmp_path))
    engine = create_engine(f"sqlite:///{tmp_path / 'structura.db'}")
    try:
        SQLModel.metadata.create_all(engine)
        tape = {**TAPE["TEST.PA"], "spot_sessions": TAPE["TEST.PA"]["days"],
                "start": "2023-12-01", "end": "2024-04-08"}
        with seeded_session(engine) as session:
            parent = HedgeStudyRun(owner_id=1, label="Source", status="completed", progress="",
                                   request_json=study().model_dump_json(), tape_json=json.dumps({"TEST.PA": tape}))
            session.add(parent)
            session.flush()
            job = HedgeStudyRun(owner_id=1, parent_id=parent.id, label="Rejeu", status="queued", progress="",
                                request_json=study(parent_id=parent.id).model_dump_json())
            session.add(job)
            session.flush()
            job_id = job.id
            session.commit()

        assert hedge_worker.run_hedge_process(job_id, lambda: False) is None
        with Session(engine) as session:
            job = session.get(HedgeStudyRun, job_id)
            assert job.status == "completed", job.progress
            strategies = json.loads(job.result_json)["cases"][0]["strategies"]
            assert {strategy["name"] for strategy in strategies} == {"Produit seul", "Delta quotidien"}
            assert all(strategy["pnl"] is not None for strategy in strategies)
    finally:
        engine.dispose()


def test_api_keeps_market_and_reuses_marks_in_a_new_saved_run(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlmodel import Session, SQLModel, create_engine, select

    from backend.app.api import hedge_studies as api
    from backend.app.db.models import AuditEvent, HedgePriceRecord, HedgeStudyRun, Underlying
    from backend.tests.integrity_fixtures import seeded_session

    engine = create_engine(f"sqlite:///{tmp_path / 'hedge.db'}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    with seeded_session(engine) as session:
        session.add(Underlying(ticker="TEST.PA", label="Titre de test"))
        session.add(Underlying(ticker="^STOXX50E", label="Euro Stoxx 50"))
        session.commit()
    app = FastAPI()
    app.include_router(api.router)
    actor = SimpleNamespace(id=1)
    app.dependency_overrides[api.get_current_pricer] = lambda: actor

    def sessions():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[api.get_session] = sessions
    calls = []
    vstoxx_calls = []

    def tape(_, ticker):
        calls.append(ticker)
        return {**TAPE["TEST.PA"], "spot_sessions": TAPE["TEST.PA"]["days"], "start": "2023-12-01", "end": "2024-04-08"}

    def vstoxx(start, end):
        vstoxx_calls.append((start, end))
        return {"series": "V2TX", "provider": "STOXX", "levels": {"2024-01-02": .144914},
                "start": start.isoformat(), "end": end.isoformat()}

    monkeypatch.setattr(api.hedge_studies, "load_tape", tape)
    monkeypatch.setattr(api.hedge_studies, "load_vstoxx", vstoxx)

    def complete(client, inputs):
        response = client.post("/api/hedge-studies", json=inputs.model_dump(mode="json"))
        assert response.status_code == 202, response.text
        path = f"/api/hedge-studies/{response.json()['id']}"
        deadline = monotonic() + 15
        while monotonic() < deadline:
            row = client.get(path).json()
            if row["status"] not in {"queued", "running"}:
                assert row["status"] == "completed", row
                return row
            sleep(.05)
        pytest.fail("L’étude ne se termine pas.")

    try:
        with TestClient(app) as client:
            original = complete(client, study())
            request = study(
                parent_id=original["id"], rules=[{"name": "Autre règle", "delta_days": 5}],
                costs={"order_fee": 2},
            )
            replay = complete(client, request)
            assert replay["result"]["evaluated_rules"] == replay["request"]["rules"]
            assert replay["result"]["cache"]["computed"] == 0
            assert replay["result"]["tape_fingerprint"] == original["result"]["tape_fingerprint"]
            assert calls == ["TEST.PA"]
            proxy_request = study(tickers=["^STOXX50E"], volatility_source="vstoxx", mode="launch")
            proxy = complete(client, proxy_request)
            proxy_replay = complete(client, proxy_request.model_copy(update={"parent_id": proxy["id"]}))
            assert proxy_replay["result"]["tape_fingerprint"] == proxy["result"]["tape_fingerprint"]
            assert proxy_replay["result"]["cases"][0]["issue"]["volatility_level"] == .144914
            assert proxy_replay["result"]["market_sources"]["^STOXX50E"]["volatility"]["provider"] == "STOXX"
            assert len(vstoxx_calls) == 1 and calls == ["TEST.PA", "^STOXX50E"]
            actor.id = 2
            original_path = f"/api/hedge-studies/{original['id']}"
            assert client.get(original_path).status_code == 404
            assert client.delete(original_path).status_code == 404
            assert client.get("/api/hedge-studies").json() == []
            actor.id = 1
            with monkeypatch.context() as settings:
                settings.setattr(api, "consultation_mode", lambda: True)
                assert client.delete(original_path).status_code == 403
            with Session(engine) as session:
                active_variant = HedgeStudyRun(owner_id=1, parent_id=original["id"], label="Variante active", status="queued",
                                               progress="En attente", request_json=request.model_dump_json())
                session.add(active_variant)
                session.commit()
                active_id = active_variant.id
                marks = len(session.exec(select(HedgePriceRecord.key)).all())
            assert client.delete(f"/api/hedge-studies/{active_id}").status_code == 409
            refusal = client.delete(original_path)
            assert refusal.status_code == 409 and "variante" in refusal.json()["detail"]
            with Session(engine) as session:
                session.get(HedgeStudyRun, active_id).status = "cancelled"
                session.commit()

            assert client.delete(original_path).status_code == 204
            assert client.delete(original_path).status_code == 404
            assert client.get(original_path).status_code == 404
            assert original["id"] not in {row["id"] for row in client.get("/api/hedge-studies").json()}
            assert client.post("/api/hedge-studies", json=request.model_dump(mode="json")).status_code == 404
            assert client.get(f"/api/hedge-studies/{replay['id']}").json() == replay
            with Session(engine) as session:
                deleted = session.get(HedgeStudyRun, original["id"])
                assert (deleted.request_json, deleted.tape_json, deleted.result_json) == ("{}", None, None)
                assert len(session.exec(select(HedgePriceRecord.key)).all()) == marks
                event = session.exec(select(AuditEvent).where(AuditEvent.action == "HEDGE_STUDY_DELETE")).one()
                assert event.object_id == original["id"] and event.actor_user_id == 1
    finally:
        api.hedge_studies.shutdown()
        engine.dispose()
