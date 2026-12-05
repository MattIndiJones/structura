"""Owned background work, reproducible tapes and persistent marks for hedge studies."""

from __future__ import annotations

from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import hashlib
import json
import logging
from pathlib import Path
from threading import Event, Lock
from time import monotonic

from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, select

from ..core.calendars import OBSERVATION_CODES
from ..core.hedge_backtest import QuoteBook, replay_issuance
from ..core.hedge_book import replay_book
from ..core.hedge_pnl import add_archived_option_attribution
from ..core.hedge_pricing import DividendTape, HedgePricer, PRICING_VERSION, PriceCache, RateHistory
from ..core.hedge_search import historical_regime, solve_study, study_rules
from ..core.hedge_study import HedgeStudyRequest
from ..core.valuation_context import canonical_fingerprint, canonical_json
from ..core.venue_closures import venue_calendar
from ..db.models import HedgePriceRecord, HedgeStudyRun, Underlying
from ..db.underlyings_seed import seeded_asset_class
from .calibration_sessions import calibration_session_days, provider_gap_days
from .hedge_market_vol import load_pricer_volatility, load_realized_volatility, load_short_volatility_tape, load_vstoxx
from .hedge_rates import load_ecb_rates
from .market_data import load_hist_prices, load_yahoo_cash_dividends


logger = logging.getLogger(__name__)
ACTIVE = ("queued", "running")
DELETED = "deleted"
MAX_JOBS = 6
BACKTEST_ENGINE_FILES = ("hedge_backtest.py", "hedge_pricing.py", "hedge_study.py", "hedge_pnl.py", "hedge_search.py", "hedge_vega_target.py")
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
    source = raw.get("sources", {}).get(ticker, {})
    venue = venue_calendar(ticker, source)
    if venue not in OBSERVATION_CODES:
        raise ValueError(f"Calendrier d’observation indisponible pour {ticker}.")
    days, spots = raw.get("dates", []), raw.get("prices", {}).get(ticker, [])
    if not days or len(days) != len(spots):
        raise ValueError(f"Historique nu indisponible pour {ticker}.")
    adjusted = {}
    if request.mode == "solve":
        adjusted = load_hist_prices([ticker], (min(request.launches) - timedelta(days=520)).isoformat(),
                                    min(max(request.launches), end).isoformat(), adjusted=True, raw_history=True)
    return {
        "days": days, "spots": spots, "venue": venue, "source": source, "start": start.isoformat(),
        "end": end.isoformat(), "regime_days": adjusted.get("dates") or [],
        "regime_spots": adjusted.get("prices", {}).get(ticker, []),
        "regime_source": adjusted.get("sources", {}).get(ticker, {}),
        "regime_error": adjusted.get("error"),
    }


def _qualifies_tape(tape, request):
    if not tape or not tape.get("days"):
        return False
    desired_end = request.end_date
    if request.mode == "launch":
        desired_end = min(desired_end, max(request.launches) + timedelta(days=10))
    return (tape["start"] <= min(request.launches).isoformat()
            and tape["end"] >= desired_end.isoformat()
            and (request.mode != "solve" or bool(tape["regime_days"])))


def _dated_snapshot(tape, source, start, end):
    snapshot = tape.get(source)
    if snapshot and snapshot["start"] <= start.isoformat() and snapshot["end"] >= end.isoformat():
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


def backtest_fingerprint(cache):
    core = Path(__file__).resolve().parents[1] / "core"
    paths = [Path(__file__), *(core / name for name in BACKTEST_ENGINE_FILES)]
    sources = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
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
                if snapshot is None:
                    if source == "pricer":
                        progress(f"{ticker} · Préparation de la volatilité du Pricer (252 séances)")
                        snapshot = load_pricer_volatility(ticker, start, end, check=check)
                    else:
                        progress(f"{ticker} · Préparation de la volatilité réalisée (60 séances)")
                        snapshot = load_realized_volatility(ticker, start, end)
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
        if snapshot is None:
            progress(f"{ticker} · Chargement des détachements Yahoo Finance")
            bounds = {"start": start.isoformat(), "end": end.isoformat()}
            try:
                data = load_yahoo_cash_dividends(ticker, start, end, expected_currency=tape.get("source", {}).get("currency"))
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


def run_study(request, tapes, cache, check=lambda: None, progress=lambda _message: None):
    rules = study_rules(request)
    quotes = QuoteBook(request.option_quotes if request.option_execution == "quotes" else [])
    volatility_source = request.selected_volatility_source
    volatility_snapshots = {ticker: tape[volatility_source] for ticker, tape in tapes.items() if volatility_source in tape}
    rate_snapshot = next((tape["ecb_rates"] for tape in tapes.values() if "ecb_rates" in tape), None)
    rates = RateHistory(rate_snapshot) if request.rates_source == "ecb" else None
    asset_classes = {ticker: tape.get("asset_class") or seeded_asset_class(ticker) for ticker, tape in tapes.items()}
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
                if volatility_source in HISTORICAL_VOLATILITY_SOURCES and tape.get("volatility_error"):
                    raise ValueError(tape["volatility_error"])
                case = replay_issuance(request, tape, ticker, requested, pricer, rules, quotes, check,
                                       advance, detail=request.mode != "solve" and total <= 4 or not cases)
                if request.volatility_source and volatility_source != "manual":
                    source = "dated" if volatility_source == "imported" else volatility_source
                    if not case["volatility_usage"].get(source):
                        raise ValueError(f"Aucune volatilité de la source choisie n’est disponible sur les arrêtés de {ticker}.")
                regime, level = historical_regime(tape, case["issue"]["strike_date"])
                case.update(regime=regime, realized_vol=level)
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
        "option_execution": request.option_execution,
        "evaluated_rules": [rule.model_dump(mode="json") for rule in rules],
        "market_assumptions": "dated_and_manual" if volatility_source == "imported" else volatility_source,
        "conventions": {
            "fixing_execution": request.fixing_execution, "rates_source": request.rates_source,
            "funding_convention": request.funding_convention, "dividend_yield_source": request.dividend_yield_source,
            "index_hedge": request.index_hedge,
            "rates": ({key: value for key, value in rate_snapshot.items() if key not in {"overnight", "curve"}}
                      if rates else None),
        },
        "market_sources": {
            ticker: {
                **{key: tape.get(key) for key in ("venue", "source", "regime_source", "regime_error")},
                "asset_class": asset_classes[ticker],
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
    return result


def detail(row, *, with_result=False):
    result = {"id": row.id, "parent_id": row.parent_id, "label": row.label, "status": row.status,
              "progress": row.progress, "created_at": row.created_at.isoformat()}
    if with_result:
        result.update(request=json.loads(row.request_json),
                      result=add_archived_option_attribution(json.loads(row.result_json)) if row.result_json else None)
    return result


def _worker(engine, run_id, stop):
    def check():
        if stop.is_set():
            raise Cancelled()

    with Session(engine) as session:
        row = session.get(HedgeStudyRun, run_id)
        owner_id = row.owner_id
        request = HedgeStudyRequest.model_validate_json(row.request_json)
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
        future = _executor.submit(_worker, session.get_bind(), run_id, stop)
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
