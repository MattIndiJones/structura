"""Desk conventions of the hedge backtest: fixing execution, dated carry, synthetic index future, FTP."""

from datetime import date, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlmodel import Session, SQLModel, create_engine

from backend.app.core.calendars import is_business_day
from backend.app.core.hedge_pricing import DividendTape, HedgePricer, PriceCache, RateHistory
from backend.app.core.hedge_study import HedgeStudyRequest
from backend.app.db.models import Underlying
from backend.app.services import hedge_rates
from backend.app.services.hedge_studies import (
    catalogue_asset_class, load_cash_dividend_tapes, load_rate_tapes, run_study,
)


def study(**changes):
    market = {"rate": 0, "dividend": 0, **changes.pop("market", {})}
    return HedgeStudyRequest.model_validate({
        "tickers": ["TEST.PA"], "launches": ["2024-01-02"], "end_date": "2024-04-08",
        "terms": {"months": 6, "observation_months": 3, "nominal": 10_000},
        "rules": [{"name": "Produit seul", "delta_days": 0}, {"name": "Delta quotidien"}],
        "paths": 1024, "grid": 52, **changes, "market": market,
    })


DAYS = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-04-02", "2024-04-03", "2024-04-04", "2024-04-05", "2024-04-08"]
SPOTS = [100., 98., 101., 105., 102., 102., 101., 100.]
TAPE = {"TEST.PA": {"days": DAYS, "spots": SPOTS, "venue": "XPAR"}}

WINTER_TARGET_DAYS = [date(2024, 1, 3) + timedelta(days=offset) for offset in range(90)]
ECB = {"provider": "ECB", "start": "2024-01-02", "end": "2024-04-08", "tenors": [.25, 1., 5.],
       "overnight": {"2023-12-29": .039, "2024-01-02": .039,
                     **{day.isoformat(): .038 for day in WINTER_TARGET_DAYS if is_business_day(day, "EUR")},
                     "2024-04-02": .039},
       "curve": {"2023-12-29": [.03, .03, .03], "2024-01-02": [.03, .028, .025],
                 "2024-01-03": [.035, .033, .03], "2024-04-02": [.037, .034, .031]}}


def yahoo(rows, start="2022-12-28", **extra):
    return {"provider": "YAHOO_FINANCE", "start": start, "end": "2024-04-08", "rows": rows, **extra}


def rows_by_day(strategy):
    return {row["date"]: row for row in strategy["rows"]}


# ---------------- M2 · execution in the fixing close ----------------

def test_fixing_execution_trades_the_strike_and_the_recall_in_their_own_close():
    cache = PriceCache()
    lagged = run_study(study(compute_pnl_explain=True), TAPE, cache)["cases"][0]["strategies"][1]
    fixed = run_study(study(fixing_execution=True, compute_pnl_explain=True), TAPE, cache)["cases"][0]["strategies"][1]
    late, now = rows_by_day(lagged), rows_by_day(fixed)

    assert late["2024-01-02"]["shares"] == 0 and late["2024-01-03"]["orders"][0]["signal"] == "2024-01-02"
    opening = now["2024-01-02"]["orders"]
    assert [(order["date"], order["signal"], order["kind"]) for order in opening] == [("2024-01-02", "2024-01-02", "spot")]
    assert now["2024-01-02"]["shares"] == opening[0]["quantity"] != 0
    # The strike close costs only its friction: the hedge is bought at the price the delta was computed on.
    assert now["2024-01-02"]["pnl"] == pytest.approx(fixed["bridge"]["margin"] - opening[0]["cost"])
    assert now["2024-01-02"]["change"] == pytest.approx(-opening[0]["cost"])

    # The recall fixing (2024-04-02) unwinds in its own close instead of the next session.
    assert late["2024-04-02"]["shares"] != 0 and late["2024-04-03"]["shares"] == 0
    assert now["2024-04-02"]["shares"] == 0
    assert ("2024-04-02", "2024-04-02") in {(order["date"], order["signal"]) for order in now["2024-04-02"]["orders"]}
    assert not now["2024-04-03"]["orders"]

    for strategy in (lagged, fixed):
        assert strategy["pnl"] == pytest.approx(strategy["bridge"]["margin"] + sum(row["change"] for row in strategy["rows"]))
        for row in strategy["rows"]:
            assert abs(row["pnl_explain"]["residual"]) < 1e-8
        assert sum(row["pnl_explain"]["costs"] for row in strategy["rows"]) == pytest.approx(strategy["bridge"]["cost"])


def test_fixing_execution_leaves_an_unhedged_book_untouched():
    cache = PriceCache()
    plain = run_study(study(), TAPE, cache)["cases"][0]["strategies"][0]
    fixed = run_study(study(fixing_execution=True), TAPE, cache)["cases"][0]["strategies"][0]
    assert fixed["pnl"] == plain["pnl"] and fixed["spot_orders"] == 0


# ---------------- M3 · dated dividend yield per underlying ----------------

def dividend_tape(rows, **extra):
    return {"TEST.PA": {**TAPE["TEST.PA"], "cash_dividends_yahoo": yahoo(rows, **extra)}}


def test_trailing_yield_reads_twelve_months_of_detachments_over_the_unadjusted_close():
    rows = [{"ticker": "TEST.PA", "ex_date": "2023-01-02", "amount": 9.},   # leaves the window on 2024-01-02
            {"ticker": "TEST.PA", "ex_date": "2023-06-01", "amount": 3.},
            {"ticker": "TEST.PA", "ex_date": "2024-01-03", "amount": 2.}]
    request = study(cash_dividend_source="yahoo", dividend_yield_source="trailing")
    tape = dividend_tape(rows)["TEST.PA"]
    pricer = HedgePricer(request, PriceCache(), dividend_tapes={
        "TEST.PA": DividendTape.from_tape(request, "TEST.PA", tape, "equity")})
    assert pricer.dividend_yield("TEST.PA", date(2024, 1, 2)) == pytest.approx(3. / 100.)
    assert pricer.dividend_yield("TEST.PA", date(2024, 1, 4)) == pytest.approx(5. / 101.)
    # A day without a session reads the last unadjusted close.
    assert pricer.dividend_yield("TEST.PA", date(2024, 1, 6)) == pytest.approx(5. / 101.)
    assert pricer.dividend_source("TEST.PA") == "trailing"

    imported = study(cash_dividend_source="yahoo", dividend_yield_source="trailing",
                     cash_dividends=[{"ticker": "TEST.PA", "ex_date": "2023-06-01", "payment_date": "2023-06-05", "amount": 4.}])
    corrected = HedgePricer(imported, PriceCache(), dividend_tapes={
        "TEST.PA": DividendTape.from_tape(imported, "TEST.PA", tape, "equity")})
    assert corrected.dividend_yield("TEST.PA", date(2024, 1, 2)) == pytest.approx(4. / 100.)


def test_trailing_yield_reaches_the_issue_price_and_a_ticker_yield_overrides_it():
    rows = [{"ticker": "TEST.PA", "ex_date": "2023-06-01", "amount": 5.}]
    cache = PriceCache()
    flat = run_study(study(cash_dividend_source="yahoo"), dividend_tape(rows), cache)["cases"][0]["issue"]
    trailing = run_study(study(cash_dividend_source="yahoo", dividend_yield_source="trailing"),
                         dividend_tape(rows), cache)["cases"][0]["issue"]
    assert flat["carry"]["dividend_yield"] == 0 and trailing["carry"]["dividend_yield"] == pytest.approx(.05)
    # An assumption entered on screen must move the price, not only show up in the inputs.
    assert trailing["desk_price"] < flat["desk_price"]

    override = run_study(study(cash_dividend_source="yahoo", dividend_yield_source="trailing",
                               ticker_dividends=[{"ticker": "TEST.PA", "dividend": .02}]),
                         dividend_tape(rows), cache)["cases"][0]["issue"]
    assert override["carry"]["dividend_source"] == "ticker" and override["carry"]["dividend_yield"] == .02
    assert flat["desk_price"] > override["desk_price"] > trailing["desk_price"]


def test_trailing_yield_refuses_a_missing_or_short_detachment_history():
    request = study(cash_dividend_source="yahoo", dividend_yield_source="trailing")
    with pytest.raises(ValueError, match="rendement glissant impossible"):
        run_study(request, dividend_tape([], error="Historique Yahoo des détachements indisponible."), PriceCache())
    with pytest.raises(ValueError, match="trop court"):
        run_study(request, dividend_tape([], start="2023-06-01"), PriceCache())
    with pytest.raises(ValueError, match="encaisser aussi les dividendes"):
        study(dividend_yield_source="trailing")
    with pytest.raises(ValueError, match="au plus un rendement"):
        study(ticker_dividends=[{"ticker": "OTHER.PA", "dividend": .02}])


def test_trailing_dividend_tape_starts_a_year_before_the_first_strike(monkeypatch):
    calls = []

    def load(ticker, start, end, *, expected_currency=None):
        calls.append((start, end))
        return {"provider": "YAHOO_FINANCE", "rows": []}

    monkeypatch.setattr("backend.app.services.hedge_studies.load_yahoo_cash_dividends", load)
    tapes = {"TEST.PA": dict(TAPE["TEST.PA"])}
    load_cash_dividend_tapes(study(cash_dividend_source="yahoo", dividend_yield_source="trailing", mode="launch"),
                             tapes, {}, lambda: None, lambda _: None)
    assert calls == [(date(2022, 12, 28), date(2024, 1, 12))]
    assert tapes["TEST.PA"]["cash_dividends_yahoo"]["start"] == "2022-12-28"


# ---------------- M3 · index hedged by a synthetic future ----------------

INDEX = "^STOXX50E"


def index_study(**changes):
    return study(tickers=[INDEX], market={"dividend": .03}, compute_pnl_explain=True, fixing_execution=True,
                 cash_dividends=[{"ticker": INDEX, "ex_date": "2024-01-03", "payment_date": "2024-01-03", "amount": 1.}],
                 **changes)


def test_index_future_receives_the_pricing_yield_instead_of_cash_detachments():
    tape = {INDEX: dict(TAPE["TEST.PA"])}           # no asset class frozen: the catalogue seed answers "index"
    cache = PriceCache()
    future = run_study(index_study(index_hedge="synthetic_future"), tape, cache)["cases"][0]
    spot = run_study(index_study(), tape, cache)["cases"][0]

    hedged = future["strategies"][1]
    rows = rows_by_day(hedged)
    held = rows["2024-01-02"]["shares"] or rows["2024-01-03"]["shares"]
    assert held
    # Carry from 03/01 to 04/01 on the shares held overnight, at the pricing yield.
    expected = rows["2024-01-03"]["shares"] * .03 * 98. / 365.25
    assert rows["2024-01-04"]["pnl_explain"]["dividends"] == pytest.approx(expected)
    assert rows["2024-01-03"]["dividend_cash"] == 0.
    assert hedged["dividend_carry"] == pytest.approx(sum(row["pnl_explain"]["dividends"] for row in hedged["rows"]))
    assert future["dividend_data"]["index_hedge"] == "synthetic_future"
    assert [row["ex_date"] for row in future["dividend_data"]["ignored_rows"]] == ["2024-01-03"]
    assert future["issue"]["carry"]["index_hedge"] == "synthetic_future"

    cash = spot["strategies"][1]
    assert cash["dividend_carry"] is None and spot["dividend_data"]["ignored_rows"] == []
    assert rows_by_day(cash)["2024-01-03"]["pnl_explain"]["dividends"] != 0.
    for strategy in (hedged, cash):
        for row in strategy["rows"]:
            assert abs(row["pnl_explain"]["residual"]) < 1e-8


def test_an_equity_keeps_its_cash_dividends_under_the_index_future_convention():
    request = study(market={"dividend": .03}, index_hedge="synthetic_future", fixing_execution=True,
                    cash_dividends=[{"ticker": "TEST.PA", "ex_date": "2024-01-03", "payment_date": "2024-01-03", "amount": 1.}])
    case = run_study(request, {"TEST.PA": {**TAPE["TEST.PA"], "asset_class": "equity"}}, PriceCache())["cases"][0]
    assert case["dividend_data"]["index_hedge"] == "spot"
    assert rows_by_day(case["strategies"][1])["2024-01-03"]["dividend_cash"] != 0.


def test_catalogue_asset_class_prefers_the_catalogue_then_the_seed():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine, tables=[Underlying.__table__])
    with Session(engine) as session:
        session.add(Underlying(ticker="ABC.PA", label="ABC", group_name="Banques", asset_class="equity"))
        session.add(Underlying(ticker="IDX", label="Indice", group_name="Indices maison", asset_class="index"))
        session.commit()
        assert catalogue_asset_class(session, "IDX") == "index"
        assert catalogue_asset_class(session, "ABC.PA") == "equity"
        assert catalogue_asset_class(session, INDEX) == "index"
        assert catalogue_asset_class(session, "ZZZ.PA") == "unknown"


# ---------------- M4 · dated ECB curve and overnight carry ----------------

def ecb_tape():
    return {"TEST.PA": {**TAPE["TEST.PA"], "ecb_rates": ECB}}


def test_rate_history_reads_the_last_publication_and_refuses_a_stale_one():
    history = RateHistory(ECB)
    assert history.curve(date(2024, 1, 2)) == [[.25, .03], [1., .028], [5., .025]]
    assert history.curve(date(2024, 1, 6)) == [[.25, .035], [1., .033], [5., .03]]
    assert history.overnight(date(2024, 1, 4)) == .038
    with pytest.raises(ValueError, match="absent au 15/01/2024"):
        history.curve(date(2024, 1, 15))
    with pytest.raises(ValueError, match="indisponibles"):
        RateHistory({"error": "Taux BCE indisponibles auprès du portail de données de la BCE."})


def test_ecb_curve_prices_the_issue_carries_cash_overnight_and_explains_the_curve_move():
    cache = PriceCache()
    flat = run_study(study(), TAPE, cache)["cases"][0]
    case = run_study(study(rates_source="ecb", compute_pnl_explain=True), ecb_tape(), cache)["cases"][0]
    assert case["issue"]["carry"]["curve"] == [[.25, .03], [1., .028], [5., .025]]
    assert case["issue"]["carry"]["short_rate"] == .03
    assert case["issue"]["desk_price"] < flat["issue"]["desk_price"]

    alone = case["strategies"][0]
    rows = rows_by_day(alone)
    cash = rows["2024-01-02"]["cash"]
    # The 2 January reference rate carries the cash to 3 January, ACT/360.
    assert rows["2024-01-03"]["pnl_explain"]["funding"] == pytest.approx(cash * .039 / 360)
    # The curve rose 50 bp between the two closes: a short note gains, and the move is not theta.
    assert rows["2024-01-03"]["pnl_explain"]["rates"] > 0
    assert rows["2024-01-04"]["pnl_explain"]["rates"] == 0
    for strategy in case["strategies"]:
        for row in strategy["rows"]:
            assert abs(row["pnl_explain"]["residual"]) < 1e-8


def test_rate_source_validation():
    with pytest.raises(ValueError, match="vider cette dernière"):
        study(rates_source="ecb", market={"yield_curve": [[1, .02], [2, .025]]})
    with pytest.raises(ValueError, match="06/09/2004"):
        study(rates_source="ecb", launches=["2004-01-02"], end_date="2004-12-31")
    with pytest.raises(ValueError, match="absents du marché figé"):
        run_study(study(rates_source="ecb"), TAPE, PriceCache())


def ecb_response(series):
    def get(url, *, params, **_):
        if url.endswith(hedge_rates.EONIA_SERIES):
            text = ("KEY,FREQ,TIME_PERIOD,OBS_VALUE\n"
                    "EON.D.EONIA_TO.RATE,D,2019-09-27,-0.452\nEON.D.EONIA_TO.RATE,D,2019-09-30,-0.451\n")
        elif url.endswith(hedge_rates.ESTR_SERIES):
            text = "KEY,FREQ,TIME_PERIOD,OBS_VALUE\nEST.B.EU000A2X2A25.WT,B,2019-10-01,-0.549\n"
        else:
            text = "KEY,TIME_PERIOD,OBS_VALUE\n" + "".join(
                f"YC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_{tenor},{day},{value}\n"
                for day, value in (("2019-09-30", -0.6), ("2019-10-01", -0.65))
                for tenor in hedge_rates.CURVE_TENORS if (day, tenor) != ("2019-10-01", "10Y"))
        series.append((url.rsplit("/", 1)[-1], params["startPeriod"], params["endPeriod"]))
        return httpx.Response(200, text=text, request=httpx.Request("GET", url))
    return get


def test_ecb_loader_splices_eonia_and_estr_and_keeps_only_complete_curves(monkeypatch):
    series = []
    monkeypatch.setattr(hedge_rates.httpx, "get", ecb_response(series))
    snapshot = hedge_rates.load_ecb_rates(date(2019, 10, 1), date(2019, 10, 1))
    assert snapshot["overnight"] == {"2019-09-27": round(-.00452 - .00085, 8), "2019-09-30": round(-.00451 - .00085, 8),
                                     "2019-10-01": -.00549}
    assert list(snapshot["curve"]) == ["2019-09-30"] and snapshot["curve"]["2019-09-30"][0] == -.006
    assert [name for name, *_ in series][:2] == [hedge_rates.EONIA_SERIES.rsplit("/", 1)[-1], "B.EU000A2X2A25.WT"]

    tapes = {"TEST.PA": {}, "OTHER.PA": {}, "BAD.PA": {"error": "absent"}}
    request = study(rates_source="ecb", tickers=["TEST.PA", "OTHER.PA", "BAD.PA"])
    monkeypatch.setattr("backend.app.services.hedge_studies.load_ecb_rates", lambda start, end: {**ECB, "loaded": True})
    load_rate_tapes(request, tapes, {}, lambda: None, lambda _: None)
    assert tapes["TEST.PA"]["ecb_rates"] is tapes["OTHER.PA"]["ecb_rates"] and "ecb_rates" not in tapes["BAD.PA"]
    reused = {"TEST.PA": {}}
    monkeypatch.setattr("backend.app.services.hedge_studies.load_ecb_rates", lambda *_: pytest.fail("reload"))
    load_rate_tapes(request, reused, tapes, lambda: None, lambda _: None)
    assert reused["TEST.PA"]["ecb_rates"]["loaded"]


def test_ecb_loader_reports_an_unreachable_portal(monkeypatch):
    def fail(*_, **__):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(hedge_rates.httpx, "get", fail)
    tapes = {"TEST.PA": {}}
    load_rate_tapes(study(rates_source="ecb"), tapes, {}, lambda: None, lambda _: None)
    assert "indisponibles" in tapes["TEST.PA"]["ecb_rates"]["error"]
    with pytest.raises(ValueError, match="indisponibles"):
        run_study(study(rates_source="ecb"), {"TEST.PA": {**TAPE["TEST.PA"], **tapes["TEST.PA"]}}, PriceCache())


# ---------------- M5 · funds transfer pricing ----------------

def test_ftp_keeps_the_funding_margin_that_ois_carry_gives_back():
    cache = PriceCache()
    results = {}
    for spread in (0., .01):
        for convention in ("ois", "ftp"):
            case = run_study(study(funding_convention=convention, market={"issuer_spread": spread}), TAPE, cache)["cases"][0]
            results[spread, convention] = case["issue"]["margin"], case["strategies"][0]
    margin_gain = results[.01, "ois"][0] - results[0., "ois"][0]
    assert margin_gain > 0
    # Under OIS carry the note's accretion at rate + spread takes back what the spread added at issue.
    assert results[.01, "ois"][1]["pnl"] == pytest.approx(results[0., "ois"][1]["pnl"])
    ftp = results[.01, "ftp"][1]
    assert results[0., "ftp"][1]["funding_ftp"] == 0 and results[.01, "ois"][1]["funding_ftp"] == 0
    assert ftp["funding_ftp"] > 0
    # With a zero cash rate, FTP is the only difference; recalled at three months, it keeps part of the spread.
    assert ftp["pnl"] - results[.01, "ois"][1]["pnl"] == pytest.approx(ftp["funding_ftp"])
    assert 0 < ftp["funding_ftp"] < margin_gain
    assert ftp["bridge"]["funding"] == pytest.approx(ftp["funding"] - ftp["borrow"])
