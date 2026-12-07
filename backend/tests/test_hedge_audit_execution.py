"""Invariants from the hedge replay execution and settlement audit."""

from datetime import date
from math import expm1
from types import SimpleNamespace

import pytest

from backend.app.core.hedge_book import _stress_hedge, _stress_product
from backend.app.core.hedge_pricing import HedgePricer, PriceCache, Vanilla, yearfrac
from backend.app.core.hedge_study import HedgeStudyRequest
from backend.app.services.hedge_studies import run_study

DAYS = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-04-02", "2024-04-03", "2024-04-04", "2024-04-05", "2024-04-08"]
SPOTS = [100., 98., 101., 105., 102., 102., 101., 100.]
TAPE = {"TEST.PA": {"days": DAYS, "spots": SPOTS, "venue": "XPAR"}}


def study(**changes):
    market = {"rate": 0, "dividend": 0, **changes.pop("market", {})}
    return HedgeStudyRequest.model_validate({
        "tickers": ["TEST.PA"], "launches": ["2024-01-02"], "end_date": "2024-04-08",
        "terms": {"months": 6, "observation_months": 3, "nominal": 10_000},
        "rules": [{"name": "Produit seul", "delta_days": 0}, {"name": "Delta quotidien"}],
        "paths": 1024, "grid": 52, **changes, "market": market,
    })


def rows_by_day(strategy):
    return {row["date"]: row for row in strategy["rows"]}


def replay(request, tape=TAPE):
    return run_study(request, tape, PriceCache())


def with_previous_close(day):
    rank = DAYS.index(day)
    return {"TEST.PA": {**TAPE["TEST.PA"], "spot_sessions": DAYS,
                        "spots": [*SPOTS[:rank], SPOTS[rank - 1], *SPOTS[rank + 1:]],
                        "provider_gap_fills": [{"date": day, "source_date": DAYS[rank - 1],
                                                "price": SPOTS[rank - 1]}]}}


def test_missing_observed_close_retains_the_order_until_the_next_observed_close():
    gap = "2024-01-03"
    result = replay(study(), with_previous_close(gap))
    rows = rows_by_day(result["cases"][0]["strategies"][1])
    assert rows[gap]["market_session"] and not rows[gap]["execution_session"]
    assert rows[gap]["close_source"] == "previous_close" and not rows[gap]["orders"]
    following = rows["2024-01-04"]
    assert following["deferred_review"] == {"delta": True, "vega": False}
    [trade] = following["orders"]
    assert (trade["kind"], trade["signal"], trade["mid"]) == ("spot", "2024-01-02", 101.0)


def test_recalled_on_previous_close_the_book_unwinds_on_next_observed_close():
    gap = "2024-04-02"
    request = study(launches=["2024-01-02", "2024-01-03"], book=True, fixing_execution=True)
    result = replay(request, with_previous_close(gap))
    rows = rows_by_day(result["cases"][0]["strategies"][1])
    assert rows[gap]["fixing"] and not rows[gap]["active"]
    assert rows[gap]["shares"] and not rows[gap]["orders"]
    [trade] = [order for order in rows["2024-04-03"]["orders"] if order["kind"] == "spot"]
    assert trade["contractual_date"] == gap and trade["mid"] == 102.
    assert rows["2024-04-03"]["shares"] == 0.
    portfolio = result["book"]
    book_row = next(row for row in portfolio["days"] if row["date"] == gap)
    assert book_row["sessions"] == ["TEST.PA"]
    assert book_row["execution_sessions"] == []
    assert book_row["close_sources"] == {"TEST.PA": "previous_close"}
    assert not rows_by_day(portfolio["strategies"][1])[gap]["orders"]


def test_fixing_liquidates_in_one_trade_and_does_not_charge_a_round_trip():
    request = study(fixing_execution=True, compute_pnl_explain=True, costs={"order_fee": 2.})
    result = replay(request)["cases"][0]["strategies"][1]
    rows = rows_by_day(result)
    fixing = rows["2024-04-02"]
    previous = rows["2024-01-04"]
    [trade] = [order for order in fixing["orders"] if order["kind"] == "spot"]
    assert fixing["superseded_order"] and trade["quantity"] == -previous["shares"]
    assert trade["cost"] == pytest.approx(2. + abs(trade["quantity"]) * 105 * request.costs.spot_half_spread_bp / 10000)
    assert fixing["pnl_explain"]["residual"] == pytest.approx(0., abs=1e-8)


def test_ftp_after_recall_uses_settlement_and_pending_cashflows_retain_dv01():
    request = study(fixing_execution=True, funding_convention="ftp", compute_dv01=True,
                    market={"funding_curve": [[.02, .001], [.10, .02], [.50, .04]]},
                    rules=[{"name": "No hedge", "delta_days": 0}])
    cache = PriceCache()
    result = run_study(request, TAPE, cache)["cases"][0]
    pricer = HedgePricer(request, cache)
    strategy = result["strategies"][0]
    rows = strategy["rows"]
    actual_pay = date.fromisoformat(result["lifecycle"][-1]["payment_date"])
    final_pay = date.fromisoformat(result["issue"]["payment_date"])
    expected_ftp = 0.
    for before, after in zip(rows, rows[1:]):
        previous_day, day = date.fromisoformat(before["date"]), date.fromisoformat(after["date"])
        liabilities = ((-before["note"], final_pay), (-before["pending_note"], actual_pay))
        expected_ftp += sum(amount * expm1(pricer.funding_spread(yearfrac(previous_day, payment))
                                          * yearfrac(previous_day, day)) for amount, payment in liabilities)
    assert strategy["funding_ftp"] == pytest.approx(expected_ftp, abs=1e-8)
    recall = rows_by_day(strategy)["2024-04-02"]
    assert recall["dv01"] == pytest.approx(recall["dv01_debt"]) and recall["dv01"] > 0.
    assert rows_by_day(strategy)[actual_pay.isoformat()]["dv01"] == 0.


def test_book_risk_and_cash_components_reconcile_at_each_close():
    request = study(fixing_execution=True, book=True, launches=["2024-01-02", "2024-01-03"],
                    terms={"family": "phoenix", "months": 6, "observation_months": 3,
                           "nominal": 10_000, "autocall": 1.1},
                    market={"rate": .035})
    result = replay(request)
    portfolio = result["book"]
    assert "error" not in portfolio
    unhedged, daily = portfolio["strategies"]
    for row in daily["rows"]:
        assert sum(row["pnl_components"].values()) == pytest.approx(row["change"], abs=1e-8)
        assert sum(order["kind"] == "spot" for order in row["orders"]) <= 1
    on_fixing = next(row for row in portfolio["days"] if row["date"] == "2024-04-02")
    on_payment = next(row for row in portfolio["days"] if row["date"] == "2024-04-05")
    assert on_fixing["live_note"] + on_fixing["pending_note"] == pytest.approx(on_fixing["note"])
    assert on_fixing["pending_note"] == pytest.approx(-199.9425, abs=.001)
    assert on_payment["note_cash"] == pytest.approx(-200.)
    assert sum(unhedged["bridge"].values()) == pytest.approx(unhedged["pnl"], abs=1e-8)


def test_held_option_does_not_extend_unrelated_strategy_carry():
    delta = {"name": "Daily delta"}
    vega = {"name": "Vega", "delta_days": 0, "vega_days": 30}
    quotes = [{"ticker": "TEST.PA", "date": day, "expiry": "2024-07-02", "strike": 90.,
               "kind": "put", "bid": 2., "ask": 2.2, "multiplier": 1.}
              for day in ("2024-01-02", "2024-01-03", "2024-04-08")]
    both = replay(study(fixing_execution=True, option_execution="quotes", option_quotes=quotes,
                        rules=[delta, vega], market={"rate": .035}))["cases"][0]
    alone = replay(study(fixing_execution=True, rules=[delta], market={"rate": .035}))["cases"][0]
    daily, traded_vega = both["strategies"]
    assert traded_vega["option_orders"] == 2 and traded_vega["rejected"] > 0
    assert both["closed"] and both["end"] == traded_vega["end"] == "2024-04-08"
    assert daily["end"] == alone["end"] == "2024-04-05"
    for key in ("pnl", "funding", "cost"):
        assert daily[key] == pytest.approx(alone["strategies"][0][key], abs=1e-8)


def test_joint_term_stress_respects_each_instrument_remaining_maturity():
    day, short, long = date(2024, 1, 2), date(2024, 7, 2), date(2025, 7, 2)
    lines = [SimpleNamespace(issuance=SimpleNamespace(maturity=maturity), price=.99, nominal=100.)
             for maturity in (short, long)]
    legs = {"TEST.PA": SimpleNamespace(
        opened=True, spot=100., live=lambda: lines, history=lambda _line: ([], []),
    )}
    rb = SimpleNamespace(sleeves={"TEST.PA": SimpleNamespace(
        shares=5., positions={Vanilla(short, 100., "put", 10.): 2, Vanilla(long, 100., "put", 10.): -1},
    )})
    pricer = SimpleNamespace(
        exotic=lambda *_args, volatility_shift, **_kwargs: {"price": .99 + volatility_shift},
        vanilla=lambda *_args, volatility_shift=0.: {"price": 2. + 100. * volatility_shift},
    )
    product = _stress_product(pricer, legs, day)
    hedge = _stress_hedge(rb, pricer, legs, day)
    assert product["crash_spot_-20_term_vol"]["TEST.PA"] == pytest.approx(-15.)
    assert hedge["crash_spot_-20_term_vol"] == pytest.approx(-100. + 200. - 50.)
    assert hedge["crash_spot_-20_vol_+5"] == pytest.approx(-100. + 100. - 50.)
