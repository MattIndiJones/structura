"""Netted book of a hedge campaign: one sleeve per underlying and rule on the net delta and vega."""

from datetime import date, timedelta
from math import exp, sin

import pytest

from backend.app.core.hedge_book import SCENARIOS, tail_risk
from backend.app.core.hedge_pricing import HedgePricer, PriceCache, issue
from backend.app.core.hedge_study import HedgeStudyRequest
from backend.app.services import hedge_studies
from backend.app.services.hedge_studies import run_study


def _tape():
    days, spots = [], []
    day, rank = date(2024, 1, 2), 0
    while day <= date(2024, 6, 28):
        if day.weekday() < 5 and (day.month, day.day) not in {(3, 29), (4, 1), (5, 1)}:
            days.append(day.isoformat())
            spots.append(round(100 * exp(.06 * sin(rank / 7.) - .0008 * rank), 4))
            rank += 1
        day += timedelta(days=1)
    return {"TEST.PA": {"days": days, "spots": spots, "venue": "XPAR"}}


TAPE = _tape()
NOMINAL = 1_000_000


def study(**changes):
    return HedgeStudyRequest.model_validate({
        "tickers": ["TEST.PA"], "launches": ["2024-01-02", "2024-01-16"], "end_date": "2024-06-28",
        "terms": {"months": 3, "observation_months": 3, "nominal": NOMINAL},
        "market": {"rate": 0, "dividend": 0},
        "rules": [{"name": "Produit seul", "delta_days": 0}, {"name": "Delta quotidien"}],
        "paths": 1024, "grid": 52, "book": True, **changes,
    })


@pytest.fixture(scope="module")
def cache():
    return PriceCache()


@pytest.fixture(scope="module")
def lagged(cache):
    return run_study(study(), TAPE, cache)


@pytest.fixture(scope="module")
def fixed(cache):
    return run_study(study(fixing_execution=True), TAPE, cache)


def strategy(result, name):
    return next(item for item in result["book"]["strategies"] if item["name"] == name)


def test_unhedged_book_is_the_sum_of_its_issuances(lagged):
    book = lagged["book"]
    alone = strategy(lagged, "Produit seul")
    assert [line["id"] for line in book["issuances"]] == [case["id"] for case in lagged["cases"]]
    assert alone["margin"] == pytest.approx(sum(case["issue"]["margin"] for case in lagged["cases"]))
    # Without carry the treasury adds nothing: the book is exactly its issuances.
    assert alone["pnl"] == pytest.approx(alone["isolated"]["pnl"], abs=1e-6)
    for item in book["strategies"]:
        assert sum(item["bridge"].values()) == pytest.approx(item["pnl"], abs=1e-6)
        assert item["pnl"] == pytest.approx(sum(row["change"] for row in item["rows"]), abs=1e-6)
        assert item["market_pnl"] == pytest.approx(sum(row["market_change"] for row in item["rows"]), abs=1e-6)
        assert item["margin"] == pytest.approx(sum(row["new_margin"] for row in book["days"]))


def test_sleeve_holds_the_net_delta_of_the_live_issuances(lagged):
    book = lagged["book"]
    hedge = strategy(lagged, "Delta quotidien")
    shared = book["days"]
    rows = hedge["rows"]
    overlap = 0
    for before, today, row in zip(shared, shared[1:], rows[1:]):
        if today["started"] or today["ended"] or before["started"] or before["ended"]:
            continue
        net = -before["delta_product"]["TEST.PA"] / (before["spots"]["TEST.PA"] * .01)
        # Yesterday's close signal fills at today's close: the sleeve now holds yesterday's net target.
        assert row["shares"]["TEST.PA"] == round(net)
        overlap += before["live"] == 2
    assert overlap > 5
    assert hedge["spot_orders"] < hedge["isolated"]["spot_orders"]
    assert hedge["cost"] < hedge["isolated"]["cost"]


def test_fixing_execution_trades_each_issue_delta_in_its_own_close(cache, fixed):
    book = fixed["book"]
    rows = {row["date"]: row for row in strategy(fixed, "Delta quotidien")["rows"]}
    request = study(fixing_execution=True)
    pricer = HedgePricer(request, cache)
    second = fixed["cases"][1]["issue"]
    strike = date.fromisoformat(second["strike_date"])
    tape = TAPE["TEST.PA"]
    start = tape["days"].index(strike.isoformat())
    issuance = issue(request, "TEST.PA", strike, second["spot"], "XPAR")
    delta = pricer.exotic(issuance, "TEST.PA", strike, second["spot"], tape["days"][start:start + 1],
                          tape["spots"][start:start + 1], {"delta"})["delta"]
    day, before = strike.isoformat(), tape["days"][start - 1]
    [opening] = [order for order in rows[day]["orders"] if order["kind"] == "spot"]
    assert opening["date"] == opening["contractual_date"] == day
    before_book = next(row for row in book["days"] if row["date"] == before)
    planned = round(-before_book["delta_product"]["TEST.PA"] / (tape["spots"][start - 1] * .01))
    assert rows[day]["shares"]["TEST.PA"] == round(planned + delta * NOMINAL)
    assert opening["quantity"] == rows[day]["shares"]["TEST.PA"] - rows[before]["shares"]["TEST.PA"]

    last_end = max(line["end"] for line in book["issuances"])
    assert rows[last_end]["shares"]["TEST.PA"] == 0
    assert all(line["settled"] for line in book["issuances"])


def test_vega_rule_trades_one_option_sleeve_on_the_net_vega(cache):
    result = run_study(study(rules=[{"name": "Delta + vega", "vega_days": 5, "vega_band_bp": 1}],
                             fixing_execution=True), TAPE, cache)
    hedge = strategy(result, "Delta + vega")
    assert hedge["option_orders"] and hedge["option_orders"] < hedge["isolated"]["option_orders"]
    shared = {row["date"]: row for row in result["book"]["days"]}
    trades = [(row, order) for row in hedge["rows"] for order in row["orders"] if order["kind"] == "option"]
    sized = [(row, order) for row, order in trades if row["options"].get("TEST.PA")]
    assert len(sized) >= 3
    for row, order in sized:
        # Sized at the review close against the book's net vega, filled at the next session.
        assert row["options"]["TEST.PA"] * shared[order["signal"]]["vega_product"]["TEST.PA"] < 0
    held = [row for row in hedge["rows"] if row["date"] >= trades[0][0]["date"] and shared[row["date"]]["live"]]
    residual = sum(abs(row["vega"]["TEST.PA"]) for row in held)
    assert residual < .6 * sum(abs(shared[row["date"]]["vega_product"]["TEST.PA"]) for row in held)


def test_month_end_stress_revalues_every_live_issuance(cache, lagged):
    book = lagged["book"]
    request = study()
    pricer = HedgePricer(request, cache)
    tape = TAPE["TEST.PA"]
    stress = book["stresses"][0]
    day = date.fromisoformat(stress["date"])
    assert stress["date"] == "2024-01-31"
    position = tape["days"].index(stress["date"])
    spot = tape["spots"][position]
    expected = 0.
    for case in lagged["cases"]:
        facts = case["issue"]
        strike = date.fromisoformat(facts["strike_date"])
        start = tape["days"].index(facts["strike_date"])
        history = tape["days"][start:position + 1], tape["spots"][start:position + 1]
        issuance = issue(request, "TEST.PA", strike, facts["spot"], "XPAR")
        base = pricer.exotic(issuance, "TEST.PA", day, spot, *history, ())["price"]
        shocked = pricer.exotic(issuance, "TEST.PA", day, spot, *history, (), pricing_spot=spot * .9)["price"]
        expected += NOMINAL * (base - shocked)
    assert stress["product"]["spot_-10"]["TEST.PA"] == pytest.approx(expected)
    assert stress["rules"]["Produit seul"]["spot_-10"] == pytest.approx(expected)
    shares = next(row for row in strategy(lagged, "Delta quotidien")["rows"] if row["date"] == stress["date"])["shares"]
    assert stress["rules"]["Delta quotidien"]["spot_-10"] == pytest.approx(expected - .1 * spot * shares["TEST.PA"])
    assert set(stress["product"]) == {key for key, _, _ in SCENARIOS}
    assert {row["date"][:7] for row in book["stresses"]} >= {"2024-01", "2024-02", "2024-03"}


def test_book_vega_is_bucketed_by_residual_maturity(lagged):
    measured = [row for row in lagged["book"]["days"] if row["vega_buckets"]]
    assert measured and len(measured) < len(lagged["book"]["days"])
    for row in measured:
        assert sum(row["vega_buckets"]["TEST.PA"]) == pytest.approx(row["vega_product"]["TEST.PA"])
        # Three-month issues all sit in the first bucket.
        assert row["vega_buckets"]["TEST.PA"][1:] == [0., 0., 0.]


def test_book_is_only_built_when_requested_for_several_issuances(cache):
    assert "book" not in run_study(study(book=False), TAPE, cache)
    assert "book" not in run_study(study(launches=["2024-01-02"]), TAPE, cache)
    assert HedgeStudyRequest.model_validate({**study().model_dump(mode="json", exclude={"book"})}).book is False


def test_book_failure_is_reported_without_losing_the_issuances(cache, monkeypatch):
    def broken(*_args, **_kwargs):
        raise ValueError("Clôture manquante")

    monkeypatch.setattr(hedge_studies, "replay_book", broken)
    result = run_study(study(), TAPE, cache)
    assert result["book"] == {"error": "Clôture manquante"} and len(result["cases"]) == 2


def test_tail_risk_reads_the_empirical_tail():
    changes = [float(value) for value in range(-50, 150)]
    risk = tail_risk(changes)
    assert risk["observations"] == 200
    assert risk["var99"] == 48.  # third worst of 200
    assert risk["es975"] == pytest.approx(48.)  # mean of the five worst
    assert risk["var99_tail_observations"] == 3
    assert risk["es975_tail_observations"] == 5
    assert tail_risk([]) == {"var99": None, "es975": None, "observations": 0,
                             "var99_tail_observations": 0, "es975_tail_observations": 0}
    assert tail_risk([5., 6.])["var99"] == 0.
