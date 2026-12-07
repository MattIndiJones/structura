"""Dated euro rates from the ECB Data Portal, frozen with a hedge study's market tape."""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from math import isfinite

import httpx

from ..core.calendars import add_business_days


ECB_API = "https://data-api.ecb.europa.eu/service/data"
ESTR_SERIES = "EST/B.EU000A2X2A25.WT"
EONIA_SERIES = "EON/D.EONIA_TO.RATE"
ESTR_START = date(2019, 10, 1)
# The ECB's fallback since 2 October 2019: EONIA = €STR + 8.5 bp. Before €STR, the carry reads EONIA − 8.5 bp.
EONIA_SPREAD = .00085
# Svensson spot rates of the euro area AAA government curve, continuously compounded, in percent.
CURVE_SERIES = "YC/B.U2.EUR.4F.G_N_A.SV_C_YM."
CURVE_TENORS = {"3M": .25, "6M": .5, "1Y": 1., "2Y": 2., "3Y": 3., "5Y": 5., "7Y": 7., "10Y": 10.}
LOOKBACK_DAYS = 10


def overnight_publications(effective_dates):
    """Map overnight reference dates to standard publication dates."""
    publications = {}
    for value in effective_dates:
        day = date.fromisoformat(value)
        published = add_business_days(day, 1, "EUR") if day >= ESTR_START else day
        publications[value] = published.isoformat()
    return publications


def _fetch(series, start, end):
    try:
        response = httpx.get(f"{ECB_API}/{series}", timeout=60., follow_redirects=True, params={
            "format": "csvdata", "detail": "dataonly",
            "startPeriod": start.isoformat(), "endPeriod": end.isoformat(),
        })
        if response.status_code == 404:  # SDMX answers "no results" with a 404
            return []
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise ValueError("Taux BCE indisponibles auprès du portail de données de la BCE.") from error
    reader = csv.DictReader(StringIO(response.text.lstrip("﻿")))
    if not {"KEY", "TIME_PERIOD", "OBS_VALUE"} <= set(reader.fieldnames or []):
        raise ValueError("Format des taux BCE non reconnu.")
    rows = []
    for row in reader:
        try:
            day, value = date.fromisoformat(row["TIME_PERIOD"]), float(row["OBS_VALUE"]) / 100
        except (TypeError, ValueError):
            continue
        if isfinite(value):
            rows.append((row["KEY"].rsplit(".", 1)[-1], day, value))
    return rows


def load_ecb_rates(start: date, end: date) -> dict:
    """Overnight carry (€STR, or EONIA − 8.5 bp before October 2019) and the AAA zero curve, in decimals."""
    first = start - timedelta(days=LOOKBACK_DAYS)
    overnight = {}
    if first < ESTR_START:
        for _, day, value in _fetch(EONIA_SERIES, first, min(end, ESTR_START - timedelta(days=1))):
            overnight[day.isoformat()] = round(value - EONIA_SPREAD, 8)
    if end >= ESTR_START:
        for _, day, value in _fetch(ESTR_SERIES, max(first, ESTR_START), end):
            overnight[day.isoformat()] = round(value, 8)

    pillars = {}
    for code, day, value in _fetch(CURVE_SERIES + "+".join(f"SR_{tenor}" for tenor in CURVE_TENORS), first, end):
        tenor = code.removeprefix("SR_")
        if tenor in CURVE_TENORS:
            pillars.setdefault(day.isoformat(), {})[tenor] = round(value, 8)
    curve = {day: [values[tenor] for tenor in CURVE_TENORS]
             for day, values in pillars.items() if len(values) == len(CURVE_TENORS)}
    if not overnight or not curve:
        raise ValueError("Aucun taux BCE publié sur la période demandée.")
    return {
        "provider": "ECB", "start": start.isoformat(), "end": end.isoformat(),
        "overnight_series": [EONIA_SERIES, ESTR_SERIES], "eonia_spread": EONIA_SPREAD,
        "curve_series": CURVE_SERIES + "SR_*", "tenors": list(CURVE_TENORS.values()),
        "overnight": dict(sorted(overnight.items())), "curve": dict(sorted(curve.items())),
        "overnight_publications": overnight_publications(sorted(overnight)),
        "overnight_carry": "REALIZED_EFFECTIVE_TARGET_ACT_360",
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
    }
