"""Observed volatility proxies and their archived dated levels."""

from bisect import bisect_left, bisect_right
import csv
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from math import isfinite, log

import httpx
import numpy as np

from ..core.calibration import MIN_RETURNS, calibration_history_start, rms_volatility
from ..runtime import business_now
from .calibration_sessions import calibration_calendar, calibration_session_days, provider_gap_days, return_breaks
from .market_data import calibration_venue_reference, load_hist_prices


VSTOXX_URL = "https://www.stoxx.com/document/Indices/Current/HistoricalData/h_v2tx.txt"
REALIZED_WINDOW = 60
PRICER_WINDOW = 252


def load_short_volatility_tape(ticker, start, end, warmup_sessions):
    first = calibration_history_start(start, warmup_sessions)
    history = load_hist_prices([ticker], first.isoformat(), end.isoformat(), adjusted=True, raw_history=True)
    if history.get("error") or not history.get("prices", {}).get(ticker):
        raise ValueError(f"Clôtures ajustées indisponibles pour le signal court de {ticker}.")
    source = dict(history.get("sources", {}).get(ticker, {}))
    calendar = calibration_calendar(ticker, source, calibration_venue_reference)
    actual = set(history.get("observation_dates", {}).get(ticker, history["dates"]))
    closes = {day: price for day, price in zip(history["dates"], history["prices"][ticker])
              if day in actual and price and isfinite(price) and price > 0.}
    days = [label.date().isoformat() for label, _ in calibration_session_days(calendar, first, end)]
    # Known provider gaps leave the grid; the return spanning one is left out.
    gaps = (provider_gap_days(ticker, calendar, first, end) & set(days)) - actual
    days = [day for day in days if day not in gaps]
    return {"start": start.isoformat(), "end": end.isoformat(), "warmup_sessions": warmup_sessions,
            "provider": source.get("provider"), "calendar": calendar, "days": days,
            "closes": [closes.get(day) for day in days], "provider_gaps": sorted(gaps),
            "return_breaks": return_breaks(days, sorted(gaps))}


def load_pricer_volatility(ticker, start, end, *, check=lambda: None):
    """Prepare exact dated Pricer windows from one qualified series of log returns."""
    warmup = calibration_history_start(start, PRICER_WINDOW)
    history = load_hist_prices([ticker], warmup.isoformat(), end.isoformat(), adjusted=True, raw_history=True)
    days, prices = history.get("dates", []), history.get("prices", {}).get(ticker, [])
    if history.get("error") or not days or len(days) != len(prices):
        raise ValueError(f"Historique ajusté indisponible pour la volatilité du Pricer de {ticker}.")
    actual = set(history.get("observation_dates", {}).get(ticker, days))
    if not actual:
        raise ValueError(f"Historique de clôtures insuffisant pour la volatilité du Pricer de {ticker}.")
    observed = sorted(actual)
    source = dict(history.get("sources", {}).get(ticker, {}))
    calendar = calibration_calendar(ticker, source, calibration_venue_reference)
    provider = source.get("provider") or history.get("provider") or "Cours ajustés"
    clock = business_now()
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    expected = []
    pending = set()
    for label, exchange in calibration_session_days(calendar, date.fromisoformat(observed[0]), end):
        day = label.date()
        local_now = clock.astimezone(exchange.tz)
        if day == local_now.date() and clock < exchange.session_close(label).to_pydatetime():
            pending.add(day.isoformat())
        expected.append(day.isoformat())
    # Known provider gaps are not missing closes; the return spanning one is
    # left out, exactly as services/calibration_sessions does for the Pricer.
    gaps = sorted((provider_gap_days(ticker, calendar, date.fromisoformat(observed[0]), end)
                   & set(expected)) - actual)
    sessions = set(expected) - set(gaps)
    missing = sorted(sessions - actual)
    valid_days, closes = [], []
    for day, close in zip(days, prices):
        if day in sessions and close and float(close) > 0.:
            valid_days.append(day)
            closes.append(float(close))
    # kept_ends[j]: position in valid_days of the close ending the j-th kept return.
    kept_ends, kept = [], []
    for index in range(1, len(closes)):
        if bisect_right(gaps, valid_days[index - 1]) < bisect_left(gaps, valid_days[index]):
            continue
        kept_ends.append(index)
        kept.append(log(closes[index] / closes[index - 1]))
    returns = np.asarray(kept)
    qualified_days = [day for day in days if day in sessions]

    levels, observations, reasons = {}, {}, {}

    for offset in range((end - start).days + 1):
        check()
        asof = start + timedelta(days=offset)
        day = asof.isoformat()
        lower = calibration_history_start(asof, PRICER_WINDOW).isoformat()
        first_observed = bisect_left(observed, lower)
        if first_observed >= len(observed) or observed[first_observed] > day:
            reasons[day] = f"aucune clôture de {ticker} entre le {lower} et le {day}"
            continue
        first = observed[first_observed]
        upper = (asof - timedelta(days=1)).isoformat() if day in pending else day
        # A window starts at the first genuine observation inside the warm-up.
        # The Pricer requires all expected closes from that day onward.
        left_gap, right_gap = bisect_left(missing, first), bisect_right(missing, upper)
        if left_gap < right_gap:
            reasons[day] = (f"{right_gap - left_gap} clôture(s) manquante(s) sur une séance ouverte "
                            f"({calendar}), première le {missing[left_gap]}")
            continue
        left, right = bisect_left(valid_days, lower), bisect_right(valid_days, upper)
        stop = bisect_right(kept_ends, right - 1)
        count = min(PRICER_WINDOW, stop - bisect_left(kept_ends, left + 1))
        if count < MIN_RETURNS:
            reasons[day] = f"{max(0, count)} rendements (minimum {MIN_RETURNS})"
            continue
        try:
            level = rms_volatility(returns[stop - count:stop], ticker)
        except ValueError as exc:
            reasons[day] = str(exc)
            continue
        levels[day] = level
        observations[day] = {"date": qualified_days[bisect_right(qualified_days, upper) - 1], "returns": count}

    if not levels:
        raise ValueError(pricer_volatility_failure(ticker, reasons))
    return {"provider": provider, "calendar": calendar, "series": ticker, "window": PRICER_WINDOW, "estimator": "RMS_LOG_RETURNS",
            "annualization": 252, "start": start.isoformat(), "end": end.isoformat(),
            "levels": levels, "observations": observations, "provider_gaps": gaps}


def pricer_volatility_failure(ticker, reasons):
    """Name the cause at both ends of the period: the first day alone hid it."""
    text = f"Volatilité du Pricer indisponible sur la période de {ticker}."
    if not reasons:
        return f"{text} Historique de clôtures insuffisant."
    first, last = min(reasons), max(reasons)
    text += f" Au {first} : {reasons[first]}."
    if reasons[last] != reasons[first]:
        text += f" Au {last} : {reasons[last]}."
    return text


def load_realized_volatility(ticker, start, end):
    warmup = calibration_history_start(start, REALIZED_WINDOW)
    start_text, end_text = start.isoformat(), end.isoformat()
    history = load_hist_prices([ticker], warmup.isoformat(), end_text, adjusted=True, raw_history=True)
    if history.get("error"):
        raise ValueError(f"Historique ajusté indisponible pour la vol réalisée de {ticker}.")
    raw = zip(history.get("dates", []), history.get("prices", {}).get(ticker, []))
    closes = sorted({day: close for day, close in raw if close and 0 < close < np.inf}.items())
    levels = {}
    if len(closes) > REALIZED_WINDOW:
        dates, prices = zip(*closes)
        log_returns = np.diff(np.log(prices))
        windows = np.lib.stride_tricks.sliding_window_view(log_returns, REALIZED_WINDOW)
        realized = np.sqrt(np.mean(windows ** 2, axis=1) * 252)
        levels = {day: float(vol) for day, vol in zip(dates[REALIZED_WINDOW:], realized)
                  if start_text <= day <= end_text and .02 <= vol <= 1.5}
    if not levels:
        raise ValueError(f"Vol réalisée indisponible sur la période de {ticker} avec {REALIZED_WINDOW} rendements valides.")
    source = history.get("sources", {}).get(ticker) or {}
    return {"series": ticker, "provider": source.get("provider") or history.get("provider") or "Cours ajustés",
            "window": REALIZED_WINDOW, "estimator": "RMS_LOG_RETURNS", "annualization": 252,
            "start": start_text, "end": end_text, "levels": levels}


def load_vstoxx(start, end):
    try:
        response = httpx.get(VSTOXX_URL, timeout=15., follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise ValueError("Historique VSTOXX indisponible auprès de STOXX.") from error

    reader = csv.DictReader(StringIO(response.text.lstrip("\ufeff")), delimiter=";")
    if not {"Date", "Symbol", "Indexvalue"} <= set(reader.fieldnames or []):
        raise ValueError("Format de l’historique VSTOXX non reconnu.")
    levels = {}
    for row in reader:
        if row["Symbol"] != "V2TX":
            continue
        try:
            day = datetime.strptime(row["Date"], "%d.%m.%Y").date()
            volatility = float(row["Indexvalue"]) / 100
        except (TypeError, ValueError):
            continue
        if start <= day <= end and .02 <= volatility <= 1.5:
            levels[day.isoformat()] = volatility
    if not levels:
        raise ValueError("Aucune clôture VSTOXX publiée sur la période demandée.")
    return {"series": "V2TX", "provider": "STOXX", "url": VSTOXX_URL,
            "start": start.isoformat(), "end": end.isoformat(), "levels": levels,
            "retrieved_at": datetime.now(timezone.utc).isoformat()}
