"""Owned background work, reproducible tapes and persistent marks for hedge studies."""

from __future__ import annotations

from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import hashlib
import json
import logging
from math import isfinite
from pathlib import Path
from threading import Event, Lock
from time import monotonic

from sqlalchemy.dialects.sqlite import insert
from sqlalchemy import text
from sqlmodel import Session, select

from ..core.calendars import OBSERVATION_CODES
from ..core.hedge_backtest import QuoteBook, replay_issuance
from ..core.hedge_book import replay_book
from ..core.hedge_pnl import add_archived_option_attribution
from ..core.hedge_pricing import DividendTape, HedgePricer, PRICING_VERSION, PriceCache, RateHistory
from ..core.hedge_search import historical_regime_observation, solve_study, study_rules
from ..core.hedge_study import HedgeStudyRequest
from ..core.valuation_context import canonical_fingerprint, canonical_json
from ..core.venue_closures import venue_calendar
from ..db.models import HedgePriceRecord, HedgeStudyRun, Underlying
from ..db.underlyings_seed import seeded_asset_class
from .calibration_sessions import calibration_session_days, provider_gap_days, return_breaks
from .hedge_market_vol import load_pricer_volatility, load_realized_volatility, load_short_volatility_tape, load_vstoxx
from .hedge_rates import load_ecb_rates, overnight_publications
from .market_data import load_hist_prices, load_yahoo_cash_dividends, stored_yahoo_fixing_metadata


logger = logging.getLogger(__name__)
ACTIVE = ("queued", "running")
DELETED = "deleted"
MAX_JOBS = 6
MAX_MARKS_PER_OWNER = 100_000
BACKTEST_ENGINE_FILES = (
    "hedge_backtest.py", "hedge_book.py", "hedge_pricing.py", "hedge_study.py", "hedge_pnl.py",
    "hedge_search.py", "hedge_vega_target.py", "venue_closures.py",
)
BACKTEST_MARKET_FILES = ("calibration_sessions.py", "hedge_market_vol.py", "hedge_rates.py", "market_data.py", "market_history.py")
HISTORICAL_VOLATILITY_SOURCES = {"pricer", "vstoxx", "realized"}
# A trailing twelve-month yield at the first strike needs the detachments of the year before it.
TRAILING_DIVIDEND_LOOKBACK_DAYS = 370
_lock = Lock()
_jobs = {}
_executor = None


class Cancelled(Exception):
    pass


class StudyQueueFull(Exception):
    pass


class StudyParentUnavailable(Exception):
    pass


def load_tape(request, ticker):
    start = min(request.launches) - timedelta(days=14)
    end = request.end_date
    if request.mode == "launch":
        end = min(end, max(request.launches) + timedelta(days=10))
    raw = load_hist_prices([ticker], start.isoformat(), end.isoformat(), adjusted=False, raw_history=True)
    if raw.get("error"):
        raise ValueError(f"{ticker} — {raw['error']}")
    source = dict(raw.get("sources", {}).get(ticker, {}))
    if source.get("provider") in {"YAHOO", "YAHOO_FINANCE"} and not source.get("split_coverage"):
        stored = stored_yahoo_fixing_metadata(ticker)
        if not source.get("currency") and stored.get("currency"):
            source["currency"] = stored["currency"]
        if stored.get("split_events"):
            source["split_events"] = {**stored["split_events"], **source.get("split_events", {})}
        if stored.get("split_coverage"):
            source["split_coverage"] = stored["split_coverage"]
        if not source.get("unit_basis") and stored.get("unit_basis"):
            source["unit_basis"] = stored["unit_basis"]
    venue = venue_calendar(ticker, source)
    if venue not in OBSERVATION_CODES:
        raise ValueError(f"Calendrier d’observation indisponible pour {ticker}.")
    days, spots = raw.get("dates", []), raw.get("prices", {}).get(ticker, [])
    if not days or len(days) != len(spots):
        raise ValueError(f"Historique nu indisponible pour {ticker}.")
    if source.get("currency") and source["currency"].upper() != "EUR":
        raise ValueError(f"{ticker} — devise de cotation {source['currency']}, EUR requis.")
    return {
        "days": days, "spots": spots, "venue": venue, "source": source, "start": start.isoformat(),
        "end": end.isoformat(),
    }


def _qualifies_tape(tape, request):
    if not tape or not tape.get("days"):
        return False
    desired_end = request.end_date
    if request.mode == "launch":
        desired_end = min(desired_end, max(request.launches) + timedelta(days=10))
    return tape["start"] <= min(request.launches).isoformat() and tape["end"] >= desired_end.isoformat()


def _dated_snapshot(tape, source, start, end):
    snapshot = tape.get(source)
    if (snapshot and not snapshot.get("error")
            and snapshot.get("start", "9999") <= start.isoformat()
            and snapshot.get("end", "") >= end.isoformat()):
        return snapshot
    return None


def fill_provider_gaps(tape, ticker):
    """Carry the last published close onto the feed's known gap sessions.

    The index is computed on those days but the provider publishes no close
    (^STOXX50E at Yahoo on Swiss holidays). Decided by Philippe on 05/12/2026:
    a strike, a fixing or a mark on such a day takes the previous close. Each
    substitution is kept with the tape, then reported by the case."""
    if tape.get("error") or not tape.get("days"):
        return
    days, spots = list(tape["days"]), list(tape["spots"])
    first, last = date.fromisoformat(days[0]), date.fromisoformat(tape["end"])
    gaps = provider_gap_days(ticker, tape["venue"], first, last) - set(days)
    if not gaps:
        return
    fills = {fill["date"]: fill for fill in tape.get("provider_gap_fills", [])}
    for gap in sorted(gaps):
        index = bisect_left(days, gap)
        if not index:
            continue
        previous = days[index - 1]
        source = fills[previous]["source_date"] if previous in fills else previous
        days.insert(index, gap)
        spots.insert(index, spots[index - 1])
        fills[gap] = {"date": gap, "source_date": source, "close": spots[index]}
    tape["days"], tape["spots"] = days, spots
    tape["provider_gap_fills"] = sorted(fills.values(), key=lambda fill: fill["date"])


def freeze_spot_sessions(tape):
    """Keep the exchange calendar alongside the observed closes for offline replay."""
    if tape.get("error") or "spot_sessions" in tape:
        return
    first, last = date.fromisoformat(tape["start"]), date.fromisoformat(tape["end"])
    tape["spot_sessions"] = [day.date().isoformat() for day, _ in calibration_session_days(tape["venue"], first, last)]


REGIME_FIELDS = ("regime_start", "regime_end", "regime_days", "regime_spots", "regime_sessions",
                 "regime_return_breaks", "regime_source", "regime_error")


def load_regime_tapes(request, tapes, old_tapes, check, progress):
    if request.mode != "solve":
        return
    first = min(request.launches) - timedelta(days=520)
    start_text = first.isoformat()
    for ticker, tape in tapes.items():
        check()
        if tape.get("error"):
            continue
        sessions = tape.get("spot_sessions", tape["days"])
        last_index = bisect_left(sessions, max(request.launches).isoformat())
        last_strike = sessions[last_index] if last_index < len(sessions) else (
            sessions[-1] if sessions else request.end_date.isoformat()
        )
        end = min(request.end_date, date.fromisoformat(last_strike)) - timedelta(days=1)
        end_text = end.isoformat()
        old = old_tapes.get(ticker, {})
        if (all(name in old for name in REGIME_FIELDS) and old["regime_start"] <= start_text
                and old["regime_end"] >= end_text and not old["regime_error"]):
            tape.update({name: old[name] for name in REGIME_FIELDS})
            continue
        progress(f"{ticker} · Chargement des clôtures ajustées pour les régimes")
        history = load_hist_prices([ticker], start_text, end_text, adjusted=True, raw_history=True)
        source = history.get("sources", {}).get(ticker, {})
        expected = {session.date().isoformat() for session, _ in calibration_session_days(tape["venue"], first, end)}
        actual = set(history.get("observation_dates", {}).get(ticker, history.get("dates", [])))
        closes = {day: price for day, price in zip(history.get("dates", []), history.get("prices", {}).get(ticker, []))
                  if day in actual and day in expected and price and isfinite(price) and price > 0}
        known_gaps = (provider_gap_days(ticker, tape["venue"], first, end) & expected) - closes.keys()
        days = sorted(closes)
        breaks = return_breaks(days, sorted(expected - closes.keys()))
        tape.update(
            regime_start=start_text, regime_end=end_text, regime_days=days,
            regime_spots=[closes[day] for day in days], regime_sessions=sorted(expected - known_gaps),
            regime_return_breaks=[days[index] for index in breaks], regime_source=source,
            regime_error=history.get("error") or (None if days else "Clôtures ajustées indisponibles pour les régimes."),
        )


def backtest_fingerprint(cache):
    core = Path(__file__).resolve().parents[1] / "core"
    services = Path(__file__).resolve().parent
    paths = [Path(__file__), *(core / name for name in BACKTEST_ENGINE_FILES),
             *(services / name for name in BACKTEST_MARKET_FILES)]
    sources = {path.name: hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() for path in paths}
    return canonical_fingerprint([cache.implementation, sources])


def load_volatility_tapes(request, tapes, old_tapes, check, progress):
    source = request.selected_volatility_source
    if source not in HISTORICAL_VOLATILITY_SOURCES:
        return
    start = min(request.launches)
    end = request.end_date
    if request.mode == "launch":
        end = min(end, max(request.launches) + timedelta(days=10))
    shared = None
    if source == "vstoxx":
        shared = next((snapshot for tape in old_tapes.values()
                       if (snapshot := _dated_snapshot(tape, source, start, end))), None)
    for ticker, tape in tapes.items():
        check()
        if tape.get("error"):
            continue
        try:
            if source == "vstoxx":
                if shared is None:
                    progress("Chargement des clôtures VSTOXX")
                    shared = load_vstoxx(start, end)
                tape[source] = shared
            else:
                snapshot = _dated_snapshot(old_tapes.get(ticker, {}), source, start, end)
                if source == "realized" and snapshot and not snapshot.get("session_qualified"):
                    snapshot = None
                if snapshot is None:
                    if source == "pricer":
                        progress(f"{ticker} · Préparation de la volatilité du Pricer (252 séances)")
                        snapshot = load_pricer_volatility(ticker, start, end, check=check)
                    else:
                        progress(f"{ticker} · Préparation de la volatilité réalisée (60 séances)")
                        snapshot = load_realized_volatility(ticker, start, end, check=check)
                tape[source] = snapshot
        except ValueError as exc:
            tape["volatility_error"] = str(exc)
    check()


def _study_end(request):
    if request.mode == "launch":
        return min(request.end_date, max(request.launches) + timedelta(days=10))
    return request.end_date


def catalogue_asset_class(session, ticker):
    """Index or equity as the catalogue states it; the seed answers for an uncatalogued symbol."""
    classes = set(session.exec(select(Underlying.asset_class).where(Underlying.ticker == ticker)).all())
    return next((value for value in ("index", "equity") if value in classes), seeded_asset_class(ticker))


def load_rate_tapes(request, tapes, old_tapes, check, progress):
    if request.rates_source != "ecb":
        return
    start, end = min(request.launches), _study_end(request)
    shared = next((snapshot for tape in old_tapes.values()
                   if (snapshot := _dated_snapshot(tape, "ecb_rates", start, end)) and not snapshot.get("error")), None)
    for tape in tapes.values():
        check()
        if tape.get("error"):
            continue
        if shared is None:
            progress("Chargement des taux BCE (€STR et courbe AAA)")
            try:
                shared = load_ecb_rates(start, end)
            except ValueError as exc:
                shared = {"start": start.isoformat(), "end": end.isoformat(), "provider": "ECB", "error": str(exc)}
        if not shared.get("error") and "overnight_publications" not in shared:
            shared = {**shared, "overnight_publications": overnight_publications(shared["overnight"]),
                      "overnight_carry": "REALIZED_EFFECTIVE_TARGET_ACT_360"}
        tape["ecb_rates"] = shared
    check()


def load_cash_dividend_tapes(request, tapes, old_tapes, check, progress):
    trailing = request.dividend_yield_source == "trailing"
    if not trailing and (request.cash_dividend_source != "yahoo" or request.mode == "launch"):
        return
    start, end = min(request.launches), _study_end(request)
    if trailing:
        start -= timedelta(days=TRAILING_DIVIDEND_LOOKBACK_DAYS)
    for ticker, tape in tapes.items():
        check()
        if tape.get("error"):
            continue
        snapshot = _dated_snapshot(old_tapes.get(ticker, {}), "cash_dividends_yahoo", start, end)
        if trailing and snapshot and not snapshot.get("first_observation"):
            snapshot = None
        if snapshot is None:
            progress(f"{ticker} · Chargement des détachements Yahoo Finance")
            bounds = {"start": start.isoformat(), "end": end.isoformat()}
            try:
                data = load_yahoo_cash_dividends(ticker, start, end, expected_currency=tape.get("source", {}).get("currency"))
                if observed := data.pop("observed_days", None):
                    observed_set = set(observed)
                    expected = {session.date().isoformat() for session, _ in calibration_session_days(tape["venue"], start, end)}
                    gaps = provider_gap_days(ticker, tape["venue"], start, end)
                    data["observation_gaps"] = sorted(expected - observed_set - gaps)
                snapshot = {**bounds, **data}
            except ValueError as exc:
                snapshot = {**bounds, "provider": "YAHOO_FINANCE", "rows": [], "error": str(exc)}
        tape["cash_dividends_yahoo"] = snapshot
    check()


def load_short_volatility_tapes(request, tapes, old_tapes, check, progress):
    configs = [rule.vega_target for rule in request.rules if rule.vega_days and rule.vega_target
               and rule.vega_target.mode == "adaptive"]
    if not configs or request.mode == "launch":
        return
    warmup = max(config.window_sessions + config.trend_sessions for config in configs)
    start, end = min(request.launches), request.end_date
    for ticker, tape in tapes.items():
        check()
        if tape.get("error"):
            continue
        snapshot = _dated_snapshot(old_tapes.get(ticker, {}), "short_volatility", start, end)
        if snapshot is None or snapshot.get("warmup_sessions", 0) < warmup:
            progress(f"{ticker} · Préparation de la volatilité courte ajustée")
            try:
                snapshot = load_short_volatility_tape(ticker, start, end, warmup)
            except ValueError as exc:
                snapshot = {"error": str(exc)}
        tape["short_volatility"] = snapshot


def _action_evidence(tape):
    source = tape.get("source", {})
    dividends = tape.get("cash_dividends_yahoo", {})
    dividend_coverage = dividends.get("split_coverage") or []
    gaps = dividends.get("observation_gaps", ())
    supported_dividend_intervals = []
    for first, last in dividend_coverage:
        for gap in (day for day in gaps if first <= day <= last):
            previous = (date.fromisoformat(gap) - timedelta(days=1)).isoformat()
            if first <= previous:
                supported_dividend_intervals.append([first, previous])
            first = (date.fromisoformat(gap) + timedelta(days=1)).isoformat()
        if first <= last:
            supported_dividend_intervals.append([first, last])
    return {
        "currency": source.get("currency") or dividends.get("currency"),
        "unit_basis": source.get("unit_basis"),
        "split_events": {**(source.get("split_events") or {}), **(dividends.get("split_events") or {})},
        "split_coverage": [*(source.get("split_coverage") or []), *supported_dividend_intervals],
    }


def _check_action_units(request, tape, ticker, evidence, start, end, rules):
    spot_source = tape.get("source", {})
    provider = str(spot_source.get("provider", "")).upper()
    real_source = (provider and not provider.startswith(("SYNTHETIC", "SCENARIO", "TEST"))
                   and spot_source.get("storage") != "SCENARIO")
    asset_class = tape.get("asset_class") or seeded_asset_class(ticker)
    trailing = request.dividend_yield_source == "trailing" and not any(
        row.ticker.upper() == ticker for row in request.ticker_dividends
    )
    dividend_start = (date.fromisoformat(start) - timedelta(days=364)).isoformat() if trailing else start
    imported = [row.ex_date.isoformat() for row in request.cash_dividends
                if row.ticker.upper() == ticker and dividend_start <= row.ex_date.isoformat() <= end
                and (request.mode != "launch" or trailing)]
    quoted = request.option_execution == "quotes" and any(rule.vega_days for rule in rules)
    prove_units = asset_class != "index" and real_source and (quoted or imported)
    if prove_units:
        start = min([start, *imported])
    for day, ratio in sorted(evidence["split_events"].items()):
        if start <= day <= end and ratio != 1.:
            raise ValueError(f"{ticker} — split du {day} (ratio {ratio:g}) : unités contractuelles historiques non reconstituées.")
    if prove_units:
        coverage = evidence["split_coverage"]
        days = calibration_session_days(tape["venue"], date.fromisoformat(start), date.fromisoformat(end))
        for session, _ in days:
            day = session.date().isoformat()
            if not any(first <= day <= last for first, last in coverage):
                raise ValueError(f"{ticker} — unités historiques des options ou dividendes invérifiables : "
                                 f"couverture des splits absente au {day}.")


def _replay_case(request, tape, ticker, requested, pricer, rules, quotes, check, advance, detail, facts):
    volatility_source = request.selected_volatility_source
    require_observed_vol = request.volatility_source is not None and volatility_source != "manual"
    source = "dated" if volatility_source == "imported" else volatility_source

    def replay(scope):
        case = replay_issuance(scope, tape, ticker, requested, pricer, rules, quotes, check, advance, detail=detail)
        _check_action_units(scope, tape, ticker, facts, case["issue"]["strike_date"], case["end"], rules)
        case["volatility_marks"] = sum(case["volatility_usage"].values())
        if require_observed_vol and not case["volatility_usage"].get(source):
            raise ValueError(f"Aucune volatilité de la source choisie n’a valorisé une note en vie sur {ticker}.")
        return case

    try:
        case = replay(request)
    except ValueError as terminal_error:
        horizon_days = request.search.validation_horizon_days if request.mode == "solve" else None
        sessions = tape.get("spot_sessions", tape["days"])
        start = bisect_left(sessions, requested.isoformat())
        if horizon_days is None or start == len(sessions):
            raise
        cutoff = date.fromisoformat(sessions[start]) + timedelta(days=horizon_days)
        if cutoff >= request.end_date:
            raise
        # A data problem after the cutoff cannot determine eligibility at the cutoff.
        case = replay(request.model_copy(update={"end_date": cutoff}))
        case["terminal_error"] = str(terminal_error)

    horizon = case.get("solver_horizon")
    if horizon and require_observed_vol and not horizon["volatility_usage"].get(source):
        case["solver_horizon"] = None
        case["solver_horizon_error"] = f"Aucune volatilité de la source choisie pendant l’horizon de {ticker}."
    return case


def run_study(request, tapes, cache, check=lambda: None, progress=lambda _message: None):
    rules = study_rules(request)
    quotes = QuoteBook(request.option_quotes if request.option_execution == "quotes" else [])
    volatility_source = request.selected_volatility_source
    volatility_snapshots = {ticker: tape[volatility_source] for ticker, tape in tapes.items() if volatility_source in tape}
    rate_snapshot = next((tape["ecb_rates"] for tape in tapes.values() if "ecb_rates" in tape), None)
    rates = RateHistory(rate_snapshot) if request.rates_source == "ecb" else None
    asset_classes = {ticker: tape.get("asset_class") or seeded_asset_class(ticker) for ticker, tape in tapes.items()}
    action_evidence = {ticker: _action_evidence(tape) for ticker, tape in tapes.items()}
    dividend_tapes = {ticker: DividendTape.from_tape(request, ticker, tape, asset_classes[ticker])
                      for ticker, tape in tapes.items() if not tape.get("error")}
    pricer = HedgePricer(request, cache, volatility_snapshots, rates=rates, dividend_tapes=dividend_tapes)
    cases, exclusions = [], []
    number = 0
    total = len(request.tickers) * len(request.launches)
    for symbol in request.tickers:
        ticker = symbol.upper()
        for requested in sorted(request.launches):
            check()
            number += 1
            message = f"{ticker} · {requested} · émission {number}/{total}"
            progress(message)
            days = 0

            def advance():
                nonlocal days
                days += 1
                if days % 10 == 0:
                    progress(f"{message} · {days} arrêtés")

            try:
                tape = tapes[ticker]
                if tape.get("error"):
                    raise ValueError(tape["error"])
                facts = action_evidence[ticker]
                currencies = (tape.get("source", {}).get("currency"), tape.get("cash_dividends_yahoo", {}).get("currency"))
                if mismatch := next((ccy for ccy in currencies if ccy and ccy.upper() != "EUR"), None):
                    raise ValueError(f"{ticker} — devise de marché {mismatch}, EUR requis.")
                if volatility_source in HISTORICAL_VOLATILITY_SOURCES and tape.get("volatility_error"):
                    raise ValueError(tape["volatility_error"])
                detail = request.mode != "solve" and total <= 4 or not cases
                case = _replay_case(request, tape, ticker, requested, pricer, rules, quotes, check, advance, detail, facts)
                strike = case["issue"]["strike_date"]
                regime, level, regime_asof = historical_regime_observation(tape, strike)
                case.update(regime=regime, realized_vol=level, regime_asof=regime_asof)
                if any(c["ticker"] == ticker and c["issue"]["strike_date"] == case["issue"]["strike_date"] for c in cases):
                    raise ValueError("Cette date ramène au même strike qu’une autre émission du titre.")
                cases.append(case)
            except ValueError as exc:
                exclusions.append({"ticker": ticker, "launch": requested.isoformat(), "reason": str(exc)})
    if not cases:
        raise ValueError(exclusions[0]["reason"] if exclusions else "Aucune émission exploitable.")
    if request.mode == "solve":
        progress("Validation chronologique et sous-jacents réservés")
    book = None
    if request.book and request.mode == "backtest" and len(cases) > 1:
        progress("Book netté des émissions")
        try:
            book = replay_book(request, tapes, cases, pricer, rules, quotes, check, progress)
        except ValueError as exc:
            book = {"error": str(exc)}
    result = {
        "version": PRICING_VERSION, "cases": cases, "exclusions": exclusions,
        "cache": {"reused": cache.hits, "computed": cache.misses},
        "campaign": {
            "requested": total, "replayed": len(cases), "excluded": len(exclusions),
            "status": "partial" if exclusions else "complete",
        },
        "option_execution": request.option_execution,
        "evaluated_rules": [rule.model_dump(mode="json") for rule in rules],
        "market_assumptions": "dated_and_manual" if volatility_source == "imported" else volatility_source,
        "conventions": {
            "fixing_execution": request.fixing_execution, "rates_source": request.rates_source,
            "funding_convention": request.funding_convention, "dividend_yield_source": request.dividend_yield_source,
            "index_hedge": request.index_hedge,
            "rates": ({key: value for key, value in rate_snapshot.items()
                       if key not in {"overnight", "curve", "overnight_publications"}}
                      if rates else None),
        },
        "market_sources": {
            ticker: {
                **{key: tape.get(key) for key in ("venue", "source", "regime_source", "regime_error")},
                "asset_class": asset_classes[ticker],
                "quote_units": action_evidence[ticker],
                **({"volatility": {key: value for key, value in tape[volatility_source].items()
                                   if key not in {"levels", "observations"}}}
                   if volatility_source in tape else {}),
            }
            for ticker, tape in tapes.items()
        },
        "solver": solve_study(cases, request, rules) if request.mode == "solve" else None,
    }
    if book is not None:
        result["book"] = book
    elif request.book and request.mode == "backtest":
        result["book_unavailable"] = "Le book nécessite au moins deux émissions rejouées."
    return result


def detail(row, *, with_result=False):
    result = {"id": row.id, "parent_id": row.parent_id, "label": row.label, "status": row.status,
              "progress": row.progress, "created_at": row.created_at.isoformat()}
    if with_result:
        result.update(request=json.loads(row.request_json),
                      result=add_archived_option_attribution(json.loads(row.result_json)) if row.result_json else None)
    return result


def trim_mark_cache(session, owner_id, implementation, limit=MAX_MARKS_PER_OWNER):
    """Keep the per-owner cache bounded, evicting older implementations first."""
    count = session.execute(text("SELECT count(*) FROM hedge_price_records WHERE owner_id = :owner"),
                            {"owner": owner_id}).scalar_one()
    if count > limit:
        session.execute(text("""
            DELETE FROM hedge_price_records
            WHERE owner_id = :owner AND key IN (
                SELECT key FROM hedge_price_records WHERE owner_id = :owner
                ORDER BY key LIKE :current_generation, rowid LIMIT :excess
            )
        """), {"owner": owner_id, "current_generation": implementation + "/%", "excess": count - limit})
        session.commit()


def _worker(engine, run_id, stopping):
    def check():
        if stopping():
            raise Cancelled()

    with Session(engine) as session:
        row = session.get(HedgeStudyRun, run_id)
        if row is None or row.status not in ACTIVE:
            return
        owner_id = row.owner_id
        pending = []

        def flush():
            if pending:
                session.execute(insert(HedgePriceRecord).on_conflict_do_nothing(), pending)
                pending.clear()
            session.commit()

        def read(key):
            value = session.get(HedgePriceRecord, (owner_id, key))
            return json.loads(value.payload) if value else None

        def write(key, value):
            pending.append({"owner_id": owner_id, "key": key, "payload": canonical_json(value)})
            if len(pending) >= 128:
                flush()

        last_progress = 0.

        def update(message, *, force=False):
            nonlocal last_progress
            check()
            now = monotonic()
            if force or now - last_progress >= 1.:
                row.progress = message
                session.add(row)
                flush()
                last_progress = now

        try:
            check()
            request = HedgeStudyRequest.model_validate_json(row.request_json)
            row.status, row.progress = "running", "Chargement des historiques"
            session.add(row)
            session.commit()
            tapes = {}
            old_tapes = {}
            parent = session.get(HedgeStudyRun, request.parent_id) if request.parent_id else None
            if parent and parent.owner_id == owner_id and parent.tape_json and request.reuse_market:
                old_tapes = json.loads(parent.tape_json)
            for symbol in request.tickers:
                check()
                ticker = symbol.upper()
                old_tape = old_tapes.get(ticker)
                if _qualifies_tape(old_tape, request):
                    tapes[ticker] = {key: value for key, value in old_tape.items() if key != "volatility_error"}
                else:
                    try:
                        tapes[ticker] = load_tape(request, ticker)
                    except ValueError as exc:
                        tapes[ticker] = {"error": str(exc)}
                try:
                    freeze_spot_sessions(tapes[ticker])
                    fill_provider_gaps(tapes[ticker], ticker)
                except ValueError as exc:
                    tapes[ticker] = {"error": f"Calendrier de cotation indisponible pour {ticker} : {exc}"}
            for ticker, tape in tapes.items():
                if not tape.get("error"):
                    tape.setdefault("asset_class", catalogue_asset_class(session, ticker))
            load_volatility_tapes(request, tapes, old_tapes, check, lambda message: update(message, force=True))
            load_regime_tapes(request, tapes, old_tapes, check, lambda message: update(message, force=True))
            load_rate_tapes(request, tapes, old_tapes, check, lambda message: update(message, force=True))
            load_cash_dividend_tapes(request, tapes, old_tapes, check, lambda message: update(message, force=True))
            load_short_volatility_tapes(request, tapes, old_tapes, check, lambda message: update(message, force=True))
            row.tape_json = canonical_json(tapes)
            session.add(row)
            session.commit()
            last_progress = 0.
            cache = PriceCache(read, write)
            result = run_study(request, tapes, cache, check, update)
            result["tape_fingerprint"] = canonical_fingerprint(tapes)
            result["backtest_fingerprint"] = backtest_fingerprint(cache)
            result["pricing_fingerprint"] = cache.implementation
            if old_tapes:
                bands = {
                    "spot": ("days", "spots", "spot_sessions", "provider_gap_fills", "source", "venue"),
                    "régime": ("regime_days", "regime_spots", "regime_sessions", "regime_return_breaks"),
                    "volatilité": (request.selected_volatility_source,),
                    "volatilité courte": ("short_volatility",),
                    "taux": ("ecb_rates",),
                    "dividendes": ("cash_dividends_yahoo",),
                }
                result["market_reuse"] = {
                    ticker: {name: "reused" if all(tape.get(key) == old_tapes.get(ticker, {}).get(key)
                                                   for key in keys) else "changed"
                             for name, keys in bands.items() if any(tape.get(key) for key in keys)}
                    for ticker, tape in tapes.items() if not tape.get("error")
                }
            row.result_json = canonical_json(result)
            row.status, row.progress = "completed", "Calcul terminé"
        except Cancelled:
            row.status, row.progress = "cancelled", "Calcul annulé"
        except ValueError as exc:
            row.status, row.progress = "failed", str(exc)
        except Exception:
            logger.exception("Hedge study %s failed", run_id)
            session.rollback()
            pending.clear()
            row.status, row.progress = "failed", "Erreur de calcul. Consulter le journal de Structura."
        session.add(row)
        flush()
        if row.status == "completed":
            try:
                trim_mark_cache(session, owner_id, cache.implementation)
            except Exception:
                session.rollback()
                logger.exception("Could not trim the hedge pricing cache for study %s", run_id)


def _dispatch(engine, run_id, stopping):
    from ..core.compute.hedge_worker import run_hedge_process
    from ..db.database import engine as application_engine

    if engine is not application_engine:
        # A caller's test engine and its fixtures are local to the current process.
        _worker(engine, run_id, stopping)
        return
    try:
        outcome = run_hedge_process(run_id, stopping)
        if outcome is None:
            return
    except Exception:
        logger.exception("Could not run hedge study process %s", run_id)
        outcome = "failed", "Processus de calcul de couverture indisponible"
    with Session(engine) as session:
        row = session.get(HedgeStudyRun, run_id)
        if row and row.status in ACTIVE:
            row.status, row.progress = outcome
            session.add(row)
            session.commit()


def submit(session, request, owner_id):
    global _executor
    with _lock:
        if len(_jobs) >= MAX_JOBS:
            raise StudyQueueFull()
        if request.parent_id:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            parent_id = session.exec(select(HedgeStudyRun.id).where(
                HedgeStudyRun.id == request.parent_id,
                HedgeStudyRun.owner_id == owner_id, HedgeStudyRun.status != DELETED,
            )).first()
            if parent_id is None:
                raise StudyParentUnavailable()
        row = HedgeStudyRun(owner_id=owner_id, parent_id=request.parent_id,
                            label=request.label.strip() or "Étude de couverture", status="queued",
                            progress="En attente de calcul", request_json=request.model_dump_json())
        session.add(row)
        session.commit()
        session.refresh(row)
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hedge-study")
        stop = Event()
        run_id = row.id
        _jobs[run_id] = stop
        future = _executor.submit(_dispatch, session.get_bind(), run_id, stop.is_set)
    future.add_done_callback(lambda _: _forget(run_id))
    return row


def _forget(run_id):
    with _lock:
        _jobs.pop(run_id, None)


def cancel(run_id):
    with _lock:
        stop = _jobs.get(run_id)
        if stop is not None:
            stop.set()
        return stop is not None


def recover(engine):
    with Session(engine) as session:
        for row in session.exec(select(HedgeStudyRun).where(HedgeStudyRun.status.in_(ACTIVE))):
            row.status, row.progress = "interrupted", "Calcul interrompu par l’arrêt du serveur"
        session.commit()


def shutdown():
    global _executor
    with _lock:
        executor, _executor = _executor, None
        for stop in _jobs.values():
            stop.set()
    if executor:
        executor.shutdown()
