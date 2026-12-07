"""Market and pricing regressions found in the December hedge audit."""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from backend.app.core.hedge_pricing import DividendTape, HedgePricer, PriceCache, RateHistory, Vanilla
from backend.app.core.hedge_pricing import _price_implementation
from backend.app.core.hedge_study import HedgeStudyRequest
from backend.app.core.fixing_finality import session_calendar
from backend.app.services import hedge_market_vol, hedge_studies, market_data
from backend.app.services.hedge_rates import overnight_publications


STRIKE = date(2024, 1, 2)
TICKER = "TEST.PA"
DAYS = ["2024-01-02", "2024-02-02", "2024-02-05", "2024-02-06", "2024-02-07"]
TAPE = {"days": DAYS, "spots": [100., 120., 120., 120., 120.], "venue": "XPAR"}


def study(**changes):
    return HedgeStudyRequest.model_validate({
        "tickers": [TICKER], "launches": [STRIKE], "end_date": DAYS[-1],
        "terms": {"family": "call", "months": 1}, "market": {"rate": .03, "dividend": 0.},
        "rules": [{"name": "Produit seul", "delta_days": 0}], "paths": 1024, "grid": 52,
        **changes,
    })


def test_imported_dividends_with_distinct_payment_dates_both_enter_pricing():
    rows = [{"ticker": TICKER, "ex_date": "2023-08-03", "payment_date": day, "amount": amount}
            for day, amount in [("2023-08-04", 2.), ("2023-08-07", 3.)]]
    request = study(cash_dividend_source="yahoo", dividend_yield_source="trailing", cash_dividends=rows)
    tape = {**TAPE, "cash_dividends_yahoo": {
        "first_observation": "2022-12-29", "last_observation": "2024-02-07",
        "rows": [{"ex_date": "2023-08-03", "amount": 1.}],
    }}
    dividends = {TICKER: DividendTape.from_tape(request, TICKER, tape, "equity")}
    assert HedgePricer(request, PriceCache(), dividend_tapes=dividends).dividend_yield(TICKER, STRIKE) == .05


def test_yahoo_truncated_detachments_cannot_produce_a_zero_trailing_yield(monkeypatch):
    frame = pd.DataFrame({"Close": [101.], "Dividends": [0.]}, index=pd.to_datetime([STRIKE]))
    instrument = SimpleNamespace(history=lambda **_: frame, get_history_metadata=lambda: {"currency": "EUR"})
    monkeypatch.setattr(market_data, "_HAS_YF", True)
    monkeypatch.setattr(market_data.yf, "Ticker", lambda _: instrument)
    request = study(cash_dividend_source="yahoo", dividend_yield_source="trailing")
    tapes = {TICKER: {**TAPE, "asset_class": "equity"}}
    hedge_studies.load_cash_dividend_tapes(request, tapes, {}, lambda: None, lambda _: None)
    assert tapes[TICKER]["cash_dividends_yahoo"]["first_observation"] == STRIKE.isoformat()
    with pytest.raises(ValueError, match="trop court"):
        hedge_studies.run_study(request, tapes, PriceCache())


def test_market_volatility_only_after_final_fixing_does_not_qualify_the_case():
    request = study(volatility_source="imported", dated_volatility=[
        {"ticker": TICKER, "date": "2024-02-05", "level": .28},
    ])
    with pytest.raises(ValueError, match="valorisé une note en vie"):
        hedge_studies.run_study(request, {TICKER: TAPE}, PriceCache())


def test_realized_60_does_not_bridge_an_absent_session(monkeypatch):
    sessions = session_calendar("XPAR", 2024).sessions_in_range("2023-08-01", STRIKE.isoformat())
    days = [session.date().isoformat() for session in sessions[-63:]]
    days.pop(-2)
    sample = {"dates": days, "prices": {TICKER: [100. * 1.01**i for i in range(len(days))]}}
    monkeypatch.setattr(hedge_market_vol, "load_hist_prices", lambda *args, **kwargs: sample)
    with pytest.raises(ValueError, match="clôture.s. manquante"):
        hedge_market_vol.load_realized_volatility(TICKER, STRIKE, STRIKE)


def test_solve_variant_completes_only_its_stale_regime_tape(monkeypatch):
    request = study(mode="solve", launches=["2024-06-03"], end_date="2024-06-07")
    spot = {**TAPE, "start": "2024-01-02", "end": "2024-06-07", "spot_sessions": ["2024-06-03"]}
    old = {TICKER: {**spot, "regime_days": ["2024-01-02"], "regime_spots": [100.]}}
    assert hedge_studies._qualifies_tape(old[TICKER], request)
    requests = []

    def adjusted(symbols, first, last, **kwargs):
        requests.append((symbols, last, kwargs))
        return {"dates": ["2024-05-30", "2024-05-31"], "prices": {TICKER: [100., 101.]}}

    monkeypatch.setattr(hedge_studies, "load_hist_prices", adjusted)
    tapes = {TICKER: dict(spot)}
    hedge_studies.load_regime_tapes(request, tapes, old, lambda: None, lambda _: None)
    assert requests == [([TICKER], "2024-06-02", {"adjusted": True, "raw_history": True})]
    assert tapes[TICKER]["regime_days"][-1] == "2024-05-31"
    variant = {TICKER: dict(spot)}
    hedge_studies.load_regime_tapes(request, variant, tapes, lambda: None, lambda _: None)
    assert len(requests) == 1
    assert variant[TICKER]["regime_days"] == tapes[TICKER]["regime_days"]


@pytest.mark.parametrize(("source", "message"), [
    ({"currency": "USD"}, "EUR requis"),
    ({"currency": "EUR", "split_events": {"2024-02-02": 2.}}, "split du 2024-02-02"),
])
def test_replay_rejects_mismatched_currencies_and_unprocessed_splits(source, message):
    with pytest.raises(ValueError, match=message):
        hedge_studies.run_study(study(), {TICKER: {**TAPE, "source": source}}, PriceCache())


def test_real_equity_import_requires_a_certified_split_window():
    request = study(cash_dividends=[
        {"ticker": TICKER, "ex_date": "2024-02-02", "payment_date": "2024-02-05", "amount": 1.},
    ])
    source = {"provider": "YAHOO_FINANCE", "currency": "EUR"}
    tape = {**TAPE, "source": source, "asset_class": "equity"}
    with pytest.raises(ValueError, match="couverture des splits absente"):
        hedge_studies.run_study(request, {TICKER: tape}, PriceCache())
    source["split_coverage"] = [[DAYS[0], DAYS[-1]]]
    result = hedge_studies.run_study(request, {TICKER: tape}, PriceCache())
    assert result["market_sources"][TICKER]["quote_units"]["split_coverage"] == [[DAYS[0], DAYS[-1]]]


def test_pricing_fingerprint_depends_on_actual_rates_implementation(monkeypatch):
    original = Path.read_bytes
    before = PriceCache().implementation

    def patched(path):
        content = original(path)
        return content + b"\n" if path.name == "rates.py" else content

    _price_implementation.cache_clear()
    try:
        monkeypatch.setattr(Path, "read_bytes", patched)
        assert PriceCache().implementation != before
    finally:
        _price_implementation.cache_clear()


def test_ecb_carry_compounds_all_effective_rates_and_keeps_publication_lag():
    overnight = {"2024-03-28": .01, "2024-04-02": .03}
    history = RateHistory({"tenors": [], "curve": {}, "overnight": overnight})
    expected = (1 + .01 * 5 / 360) * (1 + .03 / 360) - 1
    assert history.cash_return(date(2024, 3, 28), date(2024, 4, 3), 0.) == pytest.approx(expected)
    assert overnight_publications(overnight) == {"2024-03-28": "2024-04-02", "2024-04-02": "2024-04-03"}


def test_ssvi_vega_reduces_the_bump_when_parallel_shift_breaks_calendar():
    request = study(
        volatility_source="imported", market={"model": "localvol", "rate": 0, "dividend": 0},
        dated_volatility=[{"ticker": TICKER, "date": STRIKE, "level": .22,
                           "atm_nodes": [[.5, .30], [1., .213]]}],
    )
    pricer = HedgePricer(request, PriceCache())
    contract = Vanilla(date(2024, 7, 2), 100., "call")
    result = pricer.vanilla(contract, TICKER, STRIKE, 100., {"vega"})
    assert result["implied_vol"] == pytest.approx(.30)
    assert result["vega"] > 0


def test_bs_vanilla_requires_an_explicit_mc_for_stochastic_rates():
    pricer = HedgePricer(study(market={"rate_volatility": .04}), PriceCache())
    with pytest.raises(ValueError, match="Monte Carlo"):
        pricer.vanilla(Vanilla(date(2024, 7, 2), 100., "call"), TICKER, STRIKE, 100.)
