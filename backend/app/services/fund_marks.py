"""Dated mark evidence and risk inputs reused by fund and portfolio runs."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import json
import math
import re
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import HTTPException
from sqlmodel import Session, select

from ..core import amc_prices, market_storage
from ..core.deal_valuation import MtmRequest, mtm_core
from ..core.fixing_finality import INDEX_SESSIONS, session_calendar
from ..core.market_policy import freshness
from ..core.valuation_context import canonical_fingerprint
from ..core.valuation_runs import current_fixings_match, stage_valuation_run
from ..core.venue_closures import venue_calendar
from ..db.fund_models import FundExternalMark
from ..db.models import Deal, DealEvent, OfficialFixingVersion, ValuationRun
from .exotic_product_booking import is_native_scheduled_deal
from .market_history import align_history, local_history


def dated(value: str | date | None) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value) if value else None
    except (ValueError, TypeError):
        return None


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def number(value) -> float | None:
    try:
        converted = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return converted if math.isfinite(converted) else None


def json_dict(value: str | None) -> dict:
    try:
        result = json.loads(value or "{}")
    except (ValueError, TypeError):
        return {}
    return result if isinstance(result, dict) else {}


def _observation_time(source: dict) -> datetime | None:
    stamps = []
    for key in ("observed_at", "published_at"):
        if source.get(key):
            stamp = datetime.fromisoformat(str(source[key]).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("Horodatage de marché sans fuseau.")
            stamps.append(utc(stamp))
    return max(stamps, default=None)


def _daily_clock(day: date, ticker: str, source: dict) -> tuple[datetime | None, str]:
    venue = venue_calendar(ticker, source)
    if not venue:
        return datetime.combine(day + timedelta(days=1), time.min, timezone.utc), "UTC_DAY_END"
    try:
        calendar = session_calendar(venue, day.year)
        if not calendar.is_session(day.isoformat()):
            return None, "NON_SESSION"
        index_session = INDEX_SESSIONS.get((ticker, source.get("exchange")))
        if index_session and index_session[2]:
            return utc(datetime.combine(day, time(*index_session[2]), ZoneInfo(index_session[1]))), "SESSION_CLOSE"
        return utc(calendar.session_close(day.isoformat()).to_pydatetime()), "SESSION_CLOSE"
    except (ValueError, KeyError, ImportError):
        return None, "VENUE_CLOCK_UNAVAILABLE"


def _eligible_bar(day: date, ticker: str, source: dict, cutoff: datetime) -> tuple[bool, dict]:
    eligible_at, basis = _daily_clock(day, ticker, source)
    try:
        observed_at = _observation_time(source)
    except ValueError:
        return False, {"cutoff_status": "INVALID_SOURCE_TIMESTAMP"}
    if basis == "UTC_DAY_END" and observed_at is not None:
        eligible_at, basis = observed_at, "SOURCE_TIMESTAMP"
    elif eligible_at is not None and observed_at is not None:
        eligible_at = max(eligible_at, observed_at)
    return eligible_at is not None and eligible_at <= cutoff, {
        "cutoff_status": basis if eligible_at is not None and eligible_at <= cutoff else "NOT_ELIGIBLE_AT_CUTOFF",
        "cutoff_basis": basis,
        "eligible_at": eligible_at.isoformat() if eligible_at is not None else None,
        "observed_at": observed_at.isoformat() if observed_at is not None else None,
    }


def _local_bars(ticker: str, start: str, end: str, cutoff: datetime):
    series, source = local_history(ticker, start, end, False)
    if series is None or series.empty:
        return pd.Series(dtype=float), source, {}
    timestamp_day = dated(source.get("observation_date")) or series.index.max().date()
    clocks = {key: source[key] for key in ("observed_at", "published_at") if key in source}
    basis = {key: value for key, value in source.items() if key not in clocks}
    valid = series.loc[start:end].sort_index().dropna()
    rejected = []
    evidence = {}
    # Prior daily closes are already beyond their maximum intraday horizon.
    # A recorded later publication still has to be qualified for its own bar.
    for stamp in valid.index[(valid.index.date >= cutoff.date()) | (valid.index.date == timestamp_day)]:
        day = stamp.date()
        metadata = {**basis, **clocks} if day == timestamp_day else basis
        eligible, details = _eligible_bar(day, ticker, metadata, cutoff)
        evidence[day.isoformat()] = details
        if not eligible:
            rejected.append(stamp)
    return valid.drop(rejected), basis, evidence


def local_equity_mark(ticker: str, currency: str, as_of: date, cutoff: datetime) -> dict:
    valid, source, clocks = _local_bars(ticker, (as_of - timedelta(days=14)).isoformat(),
                                        as_of.isoformat(), cutoff)
    observed = valid.index[-1].date() if not valid.empty else None
    close = number(valid.iloc[-1]) if observed is not None else None
    quality = freshness(observed, as_of, "history", venue_calendar(ticker, source))
    currency_evidence = str(source.get("currency") or source.get("quote_currency") or "").upper()
    pence = currency == "GBP" and amc_prices.is_gbx_ticker(ticker, currency)
    if currency_evidence and currency_evidence != currency and not (pence and currency_evidence == "GBX"):
        quality.update(status="CURRENCY_MISMATCH", qualified=False)
    if close is not None and pence:
        close /= 100
    clock = clocks.get(observed.isoformat() if observed else as_of.isoformat())
    if clock is None and observed is not None:
        _, clock = _eligible_bar(observed, ticker, source, cutoff)
    skipped = {day: details for day, details in clocks.items()
               if details["cutoff_status"] in {"NOT_ELIGIBLE_AT_CUTOFF", "INVALID_SOURCE_TIMESTAMP"}}
    return {
        **quality, **(clock or {}), "source": source.get("storage") or "historique local",
        "provider": source.get("provider"), "snapshot": source.get("snapshot"),
        "record_id": source.get("record_id"), "observation_date": observed.isoformat() if observed else None,
        "currency": currency, "currency_evidence": currency_evidence or "DEVISE DU TICKET",
        "rejected_at_cutoff": skipped,
        "close": close if quality["qualified"] and close is not None and close > 0 else None,
    }


def local_deal_bars(ticker: str, start: str, end: str, cutoff: datetime):
    values, source, clocks = _local_bars(ticker, start, end, cutoff)
    day = values.index[-1].date() if not values.empty else None
    clock = (clocks.get(day.isoformat()) or _eligible_bar(day, ticker, source, cutoff)[1]) if day else {}
    evidence = {
        **clock, "observation_date": day.isoformat() if day else None,
        "close": float(values.iloc[-1]) if day else None,
        "provider": source.get("provider"), "snapshot": source.get("snapshot"),
        "record_id": source.get("record_id"), "storage": source.get("storage"),
        "series_hash": canonical_fingerprint([
            [stamp.date().isoformat(), float(value)] for stamp, value in values.items()
        ]),
    }
    return values, source, evidence


def local_fx_mark(source: str, target: str, as_of: date, cutoff: datetime) -> dict:
    src, dst = source.upper().strip(), target.upper().strip()
    base = {"from_ccy": src, "to_ccy": dst, "requested_asof": as_of.isoformat(), "rate": None}
    if not src or src == dst:
        return {**base, "rate": 1.0, "qualified": True, "status": "NO_CONVERSION", "age_days": 0,
                "effective_date": as_of.isoformat(), "provider": None}
    missing = {**base, **freshness(None, as_of, "reporting_fx"), "source": "FX_LOCAL_CACHE"}
    if not re.fullmatch(r"[A-Z]{3}", src) or not re.fullmatch(r"[A-Z]{3}", dst):
        return {**missing, "status": "INVALID_CURRENCY_PAIR"}
    for pair, inverse in ((src + dst, False), (dst + src, True)):
        path = market_storage.current_path(amc_prices._FX_STORE / f"{pair}.parquet")
        try:
            local = market_storage.validate_frame(pd.read_parquet(path), ("rate",))
        except (OSError, ValueError, KeyError):
            continue
        series = local["rate"].dropna().sort_index()
        series.index = pd.to_datetime(series.index).tz_localize(None)
        if series.empty:
            continue
        timestamp_day = dated(local.attrs.get("observation_date")) or series.index[-1].date()
        for stamp, value in series.loc[:as_of.isoformat()].iloc[::-1].items():
            day = stamp.date()
            eligible, clock = _eligible_bar(day, "", local.attrs if day == timestamp_day else {}, cutoff)
            if not eligible:
                continue
            quality = freshness(day, as_of, "reporting_fx")
            value = number(value)
            if not quality["qualified"] or value is None or value <= 0:
                break
            return {
                **base, **quality, **clock, "rate": 1.0 / value if inverse else value, "raw_rate": value,
                "source": "FX_LOCAL_CACHE", "provider": local.attrs.get("provider") or "YAHOO_FINANCE",
                "record_id": path.name, "cached_pair": pair, "inverse": inverse,
            }
    return missing


def archive_observed_before(run: ValuationRun, payload: dict, cutoff: datetime) -> bool:
    market = json_dict(run.market_data_json).get("market_used") or payload.get("market_used") or {}
    data = market.get("data") or {}
    for field in ("contractual_history", "statistical_history"):
        history = data.get(field) or {}
        try:
            available_at = _observation_time(history)
        except ValueError:
            return False
        if available_at is not None and available_at > cutoff:
            return False
        for ticker, raw_day in (history.get("effective_dates") or {}).items():
            day = dated(raw_day)
            if day is None:
                return False
            if day < cutoff.date():
                continue
            source = (history.get("sources") or {}).get(ticker) or {}
            if available_at is not None:
                source = {"observed_at": available_at.isoformat(), **source}
            if not _eligible_bar(day, ticker, source, cutoff)[0]:
                return False
    return True


class FundMarks:
    def __init__(self, session: Session, fund_id: int, currency: str, as_of: date,
                 market_cutoff: datetime, deal_ids: set[int], portfolio_ids: set[int],
                 refresh: bool = False, market_inputs: dict | None = None, deal_bars: dict | None = None):
        self.session = session
        self.currency = currency
        self.as_of = as_of
        self.market_cutoff = utc(market_cutoff)
        self.refresh = refresh
        self.market_inputs = market_inputs or {}
        self.deal_bars = deal_bars or {}
        self.fx = {}
        self.archives: dict[int, list[ValuationRun]] = {}
        self.external: dict[tuple[int, str], FundExternalMark] = {}
        self.late_fixings = set()
        if deal_ids:
            fixings = select(OfficialFixingVersion.deal_id).join(
                DealEvent, DealEvent.current_fixing_version_id == OfficialFixingVersion.id,
            ).where(
                DealEvent.deal_id.in_(deal_ids), DealEvent.event_date <= as_of.isoformat(),
                OfficialFixingVersion.observed_at > self.market_cutoff.replace(tzinfo=None),
            )
            self.late_fixings.update(session.exec(fixings))
            for run in session.exec(select(ValuationRun).where(
                    ValuationRun.deal_id.in_(deal_ids),
                    ValuationRun.run_type.in_(("MTM", "GREEKS", "NATIVE_TEMPLATE_MTM", "EXOTIC_MTM")),
                ).order_by(ValuationRun.created_at.desc(), ValuationRun.id.desc())):
                self.archives.setdefault(run.deal_id, []).append(run)
        if portfolio_ids:
            for mark in session.exec(select(FundExternalMark).where(
                    FundExternalMark.fund_id == fund_id,
                    FundExternalMark.as_of_date == as_of,
                    FundExternalMark.portfolio_id.in_(portfolio_ids),
                    FundExternalMark.observed_at <= self.market_cutoff.replace(tzinfo=None),
                ).order_by(FundExternalMark.observed_at.desc(), FundExternalMark.id.desc())):
                self.external.setdefault((mark.portfolio_id, mark.position_key), mark)

    def exchange(self, currency: str) -> float | None:
        if currency not in self.fx:
            self.fx[currency] = self.market_inputs.get("fx", {}).get(currency) or local_fx_mark(
                currency, self.currency, self.as_of, self.market_cutoff)
        return number(self.fx[currency].get("rate"))

    def convert(self, value: float | None, currency: str) -> float | None:
        if value is None:
            return None
        if value == 0:
            return 0.0
        rate = self.exchange(currency)
        return value * rate if rate is not None else None

    def equity(self, ticker: str, currency: str) -> tuple[float | None, dict]:
        evidence = self.market_inputs.get("equities", {}).get(f"{ticker}|{currency}") or local_equity_mark(
            ticker, currency, self.as_of, self.market_cutoff)
        return evidence["close"], evidence

    def external_value(self, portfolio_id: int, key: str, currency: str,
                       quantity: float, units: set[str]) -> tuple[float | None, dict | None]:
        mark = self.external.get((portfolio_id, key))
        if mark is None:
            return None, None
        evidence = {"id": mark.id, "source": mark.source, "observed_at": utc(mark.observed_at).isoformat(),
                    "quote_type": mark.quote_type, "unit": mark.unit, "currency": mark.currency}
        if mark.currency != currency or mark.unit not in units | {"amount"}:
            return None, {**evidence, "status": "INCOMPARABLE"}
        value = number(mark.value)
        if value is None:
            return None, {**evidence, "status": "INVALIDE"}
        if mark.unit == "percent":
            value *= quantity / 100
        elif mark.unit == "per_share":
            value *= quantity
        elif quantity < 0:
            value = -value
        return value, evidence

    def matching_run(self, deal: Deal, kind: str) -> tuple[ValuationRun | None, dict]:
        if deal.id in self.late_fixings:
            return None, {}
        for run in self.archives.get(deal.id, ()):
            if run.run_type != kind or run.contract_version != deal.contract_version:
                continue
            payload = json_dict(run.result_json)
            if dated(payload.get("valuation_date")) != self.as_of:
                continue
            # Draft corrections can invalidate a payoff. Previously published
            # funds keep the already captured result and never reselect here.
            if not current_fixings_match(self.session, run):
                continue
            if not archive_observed_before(run, payload, self.market_cutoff):
                continue
            if not self._archive_market_matches(run):
                continue
            return run, payload
        return None, {}

    def _archive_market_matches(self, run: ValuationRun) -> bool:
        if json_dict(run.diagnostics_json).get("purpose") != "fund_close":
            return True
        market = json_dict(run.market_data_json).get("market_used") or {}
        data = market.get("data") or {}
        pinned = data.get("fund_market_inputs")
        if pinned is None:
            # Old computed archives remain readable. A new fund close needs
            # its own observed-market proof before reusing such an estimate.
            return data.get("price_type") == "KNOWN_CASHFLOW"
        current = self.market_inputs.get("deal_history", {})
        return all(proof == current.get(ticker) for ticker, proof in pinned.items())

    def _local_deal_history(self, tickers, start: str, end: str) -> dict:
        histories, sources, observations = {}, {}, {}
        for ticker in tickers:
            values, source, evidence = self.deal_bars.get(ticker) or local_deal_bars(
                ticker, start, end, self.market_cutoff)
            values = values.loc[start:end]
            if values.empty:
                continue
            histories[ticker] = values
            sources[ticker] = source
            observations[ticker] = evidence
        return {
            **align_history(tickers, histories, start, end, False, sources, {}),
            "fund_market_inputs": observations,
        }

    def deal(self, deal: Deal, actor_id: int, refresh: bool) -> tuple[ValuationRun | None, dict, str | None]:
        if deal.id in self.late_fixings:
            return None, {}, "Une constatation contractuelle utilisée est postérieure à la coupure du fonds."
        run, payload = self.matching_run(deal, "MTM")
        # A Greeks archive already contains the baseline valuation and the
        # same immutable market context, so no rerun is necessary for it.
        if run is None:
            greek_run, greeks = self.matching_run(deal, "GREEKS")
            if greek_run is not None and number(greeks.get("mtm_reference")) is not None:
                context = json_dict(greek_run.context_json)
                # Greeks archive did not serialize already-settled coupons.
                # Only a true MTM supplies that evidence for the cash book.
                if not refresh and not context.get("unsettled_cash_flows"):
                    return greek_run, {**greeks, "mtm": greeks["mtm_reference"], "partial_cash_history": True}, None
        if run is not None and not self.refresh:
            return run, payload, None
        if is_native_scheduled_deal(deal):
            archives = [candidate.id for candidate in self.archives.get(deal.id, ())
                        if candidate.run_type in {"NATIVE_TEMPLATE_MTM", "EXOTIC_MTM"}
                        and candidate.contract_version == deal.contract_version]
            return None, {"native_archive_ids": archives}, (
                "Archives natives de recette ou de marché du booking non qualifiées comme valeur courante."
                if archives else "Valorisation native hors des données de marché qualifiées du pilote.")
        if not refresh:
            return None, {}, "Aucun MtM interne validé pour cet arrêté."
        try:
            body = MtmRequest(valuation_date=self.as_of)
            captured_history = {}

            def load_prices(tickers, start, end):
                result = self._local_deal_history(tickers, start, end)
                captured_history.update(result["fund_market_inputs"])
                return result

            with self.session.begin_nested():
                payload, context = mtm_core(deal, self.session, 4000, body, load_prices=load_prices)
                if context is None:
                    return None, {}, "La valorisation attend la résolution de l’événement."
                payload["market_used"]["data"]["fund_market_inputs"] = captured_history
                run, payload = stage_valuation_run(
                    self.session, deal, actor_id, "MTM", context, payload,
                    diagnostics={"request": body.model_dump(mode="json"), "purpose": "fund_close"},
                )
        except HTTPException as error:
            detail = error.detail if isinstance(error.detail, str) else error.detail.get("message", "MtM refusé.")
            return None, {}, detail
        except (OSError, ValueError):
            return None, {}, "Les données disponibles ne permettent pas le MtM interne."
        self.archives.setdefault(deal.id, []).insert(0, run)
        return run, payload, None


def mark_context(run: ValuationRun | None) -> dict | None:
    if run is None:
        return None
    context = json_dict(run.context_json)
    return context if context and canonical_fingerprint(context) == run.context_hash else None
