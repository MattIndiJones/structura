"""Shared durable provider observations, separate from pricing assumptions."""
from __future__ import annotations
from datetime import datetime, timezone
from hashlib import sha256
import json
from contextlib import nullcontext

import numpy as np
import pandas as pd

from ..runtime import data_path
from ..core import market_policy
from ..core import market_storage
from ..core.venue_closures import closures_between, quote_gaps, venue_calendar, weekday_closures


def _carry_age(index, origins, closures):
    """Calendar days since the last quote, minus the venue's weekday closures."""
    age = (index.to_series()-origins).dt.days
    known = origins.notna().to_numpy()
    if closures is not None and closures.size and known.any():
        closed = closures_between(closures, origins[known], index[known], include_upto=True)
        age[known] = age[known].to_numpy()-closed
    return age


def _path(ticker, adjusted):
    root = data_path("market_history", "adjusted" if adjusted else "unadjusted")
    return root / (sha256(ticker.upper().encode()).hexdigest()+".parquet")


def clean_series(series):
    out = pd.to_numeric(series, errors="coerce").copy()
    out.index = pd.to_datetime(out.index).tz_localize(None).normalize()
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out.where(np.isfinite(out) & (out > 0)).dropna()


def store_history(ticker, series, adjusted, requested_start, requested_end, *, transaction=None,
                  full_history=False, provider_metadata=None):
    path = _path(ticker, adjusted)
    frame = market_storage.validate_frame(series.to_frame('close'))
    with (nullcontext(transaction) if transaction else market_storage.transaction()) as pending:
        stored = pending.path(path)
        scope = {}
        metadata = dict(provider_metadata or {})
        if stored.exists() and not adjusted and not full_history:
            old = market_storage.validate_frame(pd.read_parquet(stored))
            scope = {key: old.attrs[key] for key in ("history_scope", "full_history_requested_end", "full_history_checked_at")
                     if key in old.attrs}
            frame = pd.concat([old, frame]).loc[lambda x: ~x.index.duplicated(keep="last")].sort_index()
            requested_start = min(requested_start, old.attrs.get("requested_start", requested_start))
            requested_end = max(requested_end, old.attrs.get("requested_end", requested_end))
            for key in ("currency", "unit_basis", "exchange", "timezone"):
                if key in old.attrs:
                    metadata.setdefault(key, old.attrs[key])
            if old.attrs.get("split_coverage"):
                coverage = (*old.attrs["split_coverage"], *metadata.get("split_coverage", []))
                metadata["split_coverage"] = sorted({tuple(bounds) for bounds in coverage})
                metadata["split_events"] = {**old.attrs.get("split_events", {}), **metadata.get("split_events", {})}
        frame.attrs.update(ticker=ticker, provider="YAHOO_FINANCE", adjusted=bool(adjusted),
                           price_type="ADJUSTED_CLOSE" if adjusted else "UNADJUSTED_CLOSE",
                           requested_start=requested_start, requested_end=requested_end,
                           fetched_at=datetime.now(timezone.utc).isoformat(), finality="UNVERIFIED_PROVIDER_BAR")
        if full_history:
            scope = dict(history_scope="MAX_AVAILABLE_REQUESTED", full_history_requested_end=requested_end,
                         full_history_checked_at=frame.attrs["fetched_at"])
        frame.attrs.update({**scope, **metadata})
        pending.parquet(path, frame)


@market_storage.consistent_read
def local_history(ticker, start, end, adjusted, *, prefer_full=False):
    """Select a complete local basis before considering an external fetch."""
    from .common_market import catalogue, configured_root, price_series
    if root := configured_root():
        try:
            manifest, shared = price_series(root, ticker.upper(), catalogue(root), adjusted)
        except (OSError, ValueError, KeyError):
            return None, {}
        return shared, {**manifest["metadata"], "storage": "QISTRA_COMMON_MARKET",
                        "snapshot": manifest["version"], "requested_start": manifest["start"],
                        "requested_end": manifest["end"], "finality": "UNVERIFIED_PROVIDER_BAR"}
    candidates = []
    path = market_storage.current_path(_path(ticker, adjusted))
    if path.exists():
        try:
            frame = pd.read_parquet(path)
            series = clean_series(frame["close"])
            candidates.append((series, {**frame.attrs, "storage": "MARKET_HISTORY", "record_id": path.name}))
        except (OSError, ValueError, KeyError):
            pass
    from ..core import amc_prices
    for key, symbol in amc_prices._load_ticker_map().items():
        if symbol.upper() != ticker.upper():
            continue
        try:
            frame = amc_prices.load_prices(key)
            field = "close" if adjusted else "price_close"
            if field not in frame or not str(frame.attrs.get("source", "")).startswith("yahoo:"):
                continue
            series = clean_series(frame[field])
            # AMC stores London stocks in GBP; restore provider pence here.
            if amc_prices.is_gbx_ticker(ticker, frame.attrs.get("currency", "")):
                series = series*100
            if series.empty:
                continue
            candidates.append((series, {"provider": "YAHOO_FINANCE", "storage": "AMC_PRICES", "field": field,
                            "currency": frame.attrs.get("currency"),
                            "adjusted": bool(adjusted), "requested_start": frame.attrs.get("requested_start", series.index.min().date().isoformat()),
                            "requested_end": frame.attrs.get("requested_end", series.index.max().date().isoformat()),
                            "fetched_at": frame.attrs.get("fetched_at"), "finality": "UNVERIFIED_PROVIDER_BAR"}))
        except (OSError, ValueError, KeyError):
            continue
    def coverage(candidate):
        series, source = candidate
        observed = series.loc[(series.index >= pd.Timestamp(start)) & (series.index <= pd.Timestamp(end))]
        if observed.empty:
            return False, False, pd.Timestamp.min, 0
        effective = observed.index[-1]
        complete = (source.get('requested_start', start) <= start
                    and market_policy.freshness(effective.date(), end, 'history', venue_calendar(ticker, source))['qualified'])
        maximum_requested = (prefer_full and source.get("history_scope") == "MAX_AVAILABLE_REQUESTED"
                             and source.get("full_history_requested_end", "") >= end)
        return maximum_requested, complete, effective, len(observed)
    return max(candidates, key=coverage) if candidates else (None, {})


def _profile_path(ticker, asof, window):
    key = json.dumps([ticker.upper(), asof, float(window)])
    return data_path("market_history", "dividends", sha256(key.encode()).hexdigest()+".json")


def local_profile(ticker, asof, window):
    path = market_storage.current_path(_profile_path(ticker, asof, window))
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return {**value, "storage": "MARKET_HISTORY"} if value.get("ok") else None
    except (OSError, ValueError):
        return None


def store_profile(ticker, asof, window, value, *, transaction=None):
    path = _profile_path(ticker, asof, window)
    with (nullcontext(transaction) if transaction else market_storage.transaction()) as pending:
        pending.json(path, value)


def align_history(tickers, series, start, end, adjusted, sources, failures, allow_partial=False):
    """Align bounded carry without manufacturing leading or suspended prices."""
    frame = pd.DataFrame(series).sort_index()
    frame.index = pd.to_datetime(frame.index)
    frame = frame.loc[(frame.index >= pd.Timestamp(start)) & (frame.index <= pd.Timestamp(end))]
    origins = pd.DataFrame({tk: pd.Series(s.index, index=s.index) for tk, s in series.items()}).reindex(frame.index).ffill()
    # Ages and gaps exclude the weekday closures of each security's venue:
    # Easter on Euronext is not a missing quote (core/venue_closures.py).
    calendars = {tk: venue_calendar(tk, sources.get(tk)) for tk in series}
    closures = {tk: weekday_closures(calendars[tk], min(s.index.min(), pd.Timestamp(start)),
                                     max(s.index.max(), pd.Timestamp(end)))
                for tk, s in series.items() if not s.empty}
    publication_errors, publication_calendars = {}, {}
    for ticker, values in series.items():
        source = sources.get(ticker, {})
        if source.get('kind') != 'published_index' or source.get('storage') != 'QISTRA_COMMON_MARKET' or values.empty:
            continue
        from .calibration_sessions import publication_sessions
        try:
            name, expected = publication_sessions(ticker, source, values.index.min().date(), pd.Timestamp(end).date())
            missing = expected - {day.date().isoformat() for day in values.index}
            if missing:
                raise ValueError('Publications attendues absentes : ' + ', '.join(sorted(missing)[:10]))
            publication_calendars[ticker] = name
            closures[ticker] = np.array([day.to_datetime64() for day in pd.date_range(values.index.min(), end)
                                        if day.weekday() < 5 and day.date().isoformat() not in expected], dtype='datetime64[ns]')
        except ValueError as error:
            publication_errors[ticker] = str(error)
    ages = pd.DataFrame({tk: _carry_age(frame.index, origins[tk], closures.get(tk)) for tk in frame})
    maximum = market_policy.HISTORY_MAX_AGE_DAYS
    bounded = frame.ffill().where(ages <= (maximum if maximum is not None else 0))
    for ticker in publication_calendars:
        bounded[ticker] = frame[ticker]  # Published index levels are never carried to another asset's sessions.
    excluded, included, effective, last_quality = [], [], {}, {}
    for ticker in tickers:
        if ticker not in series or series[ticker].empty:
            excluded.append(dict(ticker=ticker, reason=failures.get(ticker, "NO_OBSERVATIONS")))
            continue
        effective[ticker] = series[ticker].index.max().date().isoformat()
        quality = market_policy.freshness(effective[ticker], end, "history", calendars.get(ticker))
        last_quality[ticker] = quality
        bad = ages[ticker].notna() & (ages[ticker] > (maximum if maximum is not None else 0))
        gaps = quote_gaps(series[ticker].index, closures[ticker])
        long_gaps = int((gaps > (maximum if maximum is not None else 0)).sum())
        if ticker in publication_errors or not quality["qualified"] or bad.any() or long_gaps:
            excluded.append(dict(ticker=ticker, reason=publication_errors.get(ticker) or (quality["status"] if not quality["qualified"] else "UNBOUNDED_HISTORY_GAP"),
                                 freshness=quality, invalid_rows=int(bad.sum()), long_gaps=long_gaps))
        else:
            included.append(ticker)
    prices = bounded[included].dropna() if included else pd.DataFrame()
    dates = [d.date().isoformat() for d in prices.index]
    payload = dict(dates=dates, prices={tk: [float(x) for x in prices[tk]] for tk in included},
                   n_obs=len(dates), requested_start=start, requested_end=end, requested_tickers=list(tickers),
                   missing=[row["ticker"] for row in excluded], missing_reasons={row["ticker"]:row for row in excluded},
                   provider="YAHOO_FINANCE", adjusted=bool(adjusted),
                   price_type="ADJUSTED_CLOSE" if adjusted else "UNADJUSTED_CLOSE",
                   asof_effective=dates[-1] if dates else None, effective_dates=effective,
                   freshness=last_quality, sources=sources, finality="UNVERIFIED_PROVIDER_BAR",
                   coverage=dict(requested=list(tickers), included=included, excluded=excluded,
                                 complete=not excluded and bool(dates), allow_partial=bool(allow_partial)),
                   source_observation_dates={tk:[x.date().isoformat() for x in origins.loc[prices.index,tk]] for tk in included},
                   carry_age_days={tk:[int(x) for x in ages.loc[prices.index,tk]] for tk in included},
                   closure_calendars={tk: publication_calendars.get(tk, calendars.get(tk)) for tk in included})
    carried = {tk:sum(x > 0 for x in payload["carry_age_days"][tk]) for tk in included}
    payload["warnings"] = ([dict(code="BOUNDED_CARRY", carried_rows=carried,
                                 message="Clôtures reportées : dates sources et anciennetés disponibles ; finalité non certifiée.")]
                           if any(carried.values()) else [])
    if excluded:
        payload["warnings"].append(dict(code="INCOMPLETE_HISTORY", excluded=excluded,
                                         message="Périmètre historique incomplet ou hors politique."))
    if not dates or (excluded and not allow_partial):
        payload["error"] = "Historique incomplet ou hors politique : " + ", ".join(
            f"{row['ticker']} ({row['reason']})" for row in excluded)
        if not allow_partial:
            payload["prices"] = {}
    elif dates[0] > start:
        payload["start_effective"] = dates[0]
        payload["rows_dropped_incomplete"] = int((frame.index < prices.index.min()).sum())
        payload["note"] = f"Historique commun à partir du {dates[0]} ; aucun cours antérieur inventé."
    return payload


def align_backtest_history(tickers, series, start, end, adjusted, sources, failures, allow_partial=False):
    """A genuine common axis, with independent source dates retained for diagnostics.

    The backtest resolves missing required observations explicitly. Neither the
    global freshness rule nor an implicit previous-close fill applies here.
    """
    tickers = list(dict.fromkeys(tickers))
    bounded = {tk: clean_series(value).loc[start:end] for tk, value in series.items() if tk in tickers}
    observed = {tk: {day.date().isoformat(): float(value) for day, value in values.items()}
                for tk, values in bounded.items()}
    missing = [tk for tk in tickers if not observed.get(tk)]
    included = [tk for tk in tickers if tk not in missing]
    excluded = [{"ticker": tk, "reason": failures.get(tk, "NO_OBSERVATIONS")} for tk in missing]
    common = (sorted(set.intersection(*(set(observed[tk]) for tk in included)))
              if included and (not missing or allow_partial) else [])
    payload = dict(
        dates=common, prices={tk: [observed[tk][day] for day in common] for tk in tickers if tk not in missing},
        observation_dates={tk: sorted(values) for tk, values in observed.items()},
        first_dates={tk: min(values) for tk, values in observed.items() if values},
        effective_dates={tk: max(values) for tk, values in observed.items() if values},
        requested_start=start, requested_end=end, start_effective=common[0] if common else None,
        end_effective=common[-1] if common else None, adjusted=bool(adjusted),
        price_type="ADJUSTED_CLOSE" if adjusted else "UNADJUSTED_CLOSE",
        sources=sources, missing=missing, missing_reasons={row['ticker']: row for row in excluded},
        warnings=([{"code": "INCOMPLETE_HISTORY", "excluded": excluded,
                    "message": "Univers réduit : historiques absents explicitement exclus."}] if excluded else []),
        coverage={"requested": tickers, "included": included, "excluded": excluded,
                  "complete": not missing and bool(common), "allow_partial": bool(allow_partial)},
        alignment="GENUINE_COMMON_OBSERVATIONS", finality="UNVERIFIED_PROVIDER_BAR",
    )
    if missing and (not allow_partial or not included):
        payload["error"] = "Historique absent pour : " + ", ".join(missing)
    elif not common:
        payload["error"] = "Aucune date de cours valide commune aux sous-jacents dans la période demandée."
    return payload


@market_storage.consistent_read
def backtest_history_bounds(tickers, end):
    """Read existing private observations only; opening the form never downloads."""
    series, sources = {}, {}
    for ticker in dict.fromkeys(tickers):
        values, source = local_history(ticker, "1900-01-01", end, False)
        if values is not None:
            series[ticker], sources[ticker] = values, source
    result = align_backtest_history(tickers, series, "1900-01-01", end, False, sources, {})
    return {key: result[key] for key in ("first_dates", "effective_dates", "start_effective", "end_effective", "missing")} | {
        "available": result["coverage"]["complete"], "local_only": True,
        "message": result.get("error", "Début commun déterminé depuis les cours locaux non ajustés."),
    }


@market_storage.consistent_read
def storage_status(ticker, asof):
    bases = {}
    for adjusted, field in ((False, "unadjusted"), (True, "adjusted")):
        series, source = local_history(ticker, "1900-01-01", asof, adjusted)
        if series is None or series.empty:
            bases[field] = dict(available=False, qualified=False, status="MISSING")
            continue
        series = series.loc[series.index <= pd.Timestamp(asof)]
        effective = series.index[-1].date().isoformat() if not series.empty else None
        quality = market_policy.freshness(effective, asof, "history", venue_calendar(ticker, source))
        maximum = market_policy.HISTORY_MAX_AGE_DAYS
        closures = (weekday_closures(venue_calendar(ticker, source), series.index.min(), series.index.max())
                    if not series.empty else None)
        gaps = quote_gaps(series.index, closures) if closures is not None else pd.Series([], dtype=float)
        long_gaps = int((gaps > (maximum if maximum is not None else 0)).sum())
        bases[field] = dict(available=not series.empty, rows=len(series), source=source,
                            date_min=series.index.min().date().isoformat() if not series.empty else None,
                            date_max=effective, freshness=quality, long_gaps=long_gaps,
                            qualified=quality["qualified"] and not long_gaps,
                            status="HISTORY_GAPS" if long_gaps else quality["status"])
    usable = all(row["qualified"] for row in bases.values())
    available = any(row["available"] for row in bases.values())
    present = [row for row in bases.values() if row["available"]]
    return dict(ticker=ticker, bases=bases, available=available, consumer_available=usable,
                rows=min((row["rows"] for row in present), default=0),
                date_min=max((row["date_min"] for row in present), default=None),
                date_max=min((row["date_max"] for row in present), default=None),
                cache_status="ok" if usable else "unqualified" if available else "missing",
                consumers=["PAYOFF_UNADJUSTED", "REALIZED_ADJUSTED"],
                finality="UNVERIFIED_PROVIDER_BAR")
