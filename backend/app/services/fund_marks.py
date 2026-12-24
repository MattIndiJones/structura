"""Dated mark evidence and risk inputs reused by fund and portfolio runs."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import math

import pandas as pd
from fastapi import HTTPException
from sqlmodel import Session, select

from ..core.amc_prices import fx_quote_to, is_gbx_ticker
from ..core.deal_valuation import MtmRequest, mtm_core
from ..core.market_policy import freshness
from ..core.valuation_context import canonical_fingerprint
from ..core.valuation_runs import current_fixings_match, stage_valuation_run
from ..core.venue_closures import venue_calendar
from ..db.fund_models import FundExternalMark
from ..db.models import Deal, ValuationRun
from .exotic_product_booking import is_native_scheduled_deal
from .market_data import load_hist_prices
from .market_history import local_history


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


class FundMarks:
    def __init__(self, session: Session, fund_id: int, currency: str, as_of: date,
                 market_cutoff: datetime, deal_ids: set[int], portfolio_ids: set[int],
                 load_market: bool = False, refresh: bool = False):
        self.session = session
        self.currency = currency
        self.as_of = as_of
        self.market_cutoff = utc(market_cutoff)
        self.load_market = load_market
        self.refresh = refresh
        self.fx = {}
        self.equity_cache = {}
        self.archives: dict[int, list[ValuationRun]] = {}
        self.external: dict[tuple[int, str], FundExternalMark] = {}
        if deal_ids:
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
            self.fx[currency] = fx_quote_to(currency, self.currency, asof=self.as_of)
        return number(self.fx[currency].get("rate"))

    def convert(self, value: float | None, currency: str) -> float | None:
        if value is None:
            return None
        if value == 0:
            return 0.0
        rate = self.exchange(currency)
        return value * rate if rate is not None else None

    def equity(self, ticker: str, currency: str) -> tuple[float | None, dict]:
        key = ticker, currency
        if key not in self.equity_cache:
            self.equity_cache[key] = self._equity(ticker, currency)
        return self.equity_cache[key]

    def _equity(self, ticker: str, currency: str) -> tuple[float | None, dict]:
        start = (self.as_of - timedelta(days=14)).isoformat()
        series, source = local_history(ticker, start, self.as_of.isoformat(), False)
        valid = None if series is None or series.empty else series.loc[:pd.Timestamp(self.as_of)].sort_index()
        observed = valid.index[-1].date() if valid is not None and not valid.empty else None
        close = number(valid.iloc[-1]) if observed is not None else None
        quality = freshness(observed, self.as_of, "history", venue_calendar(ticker, source))
        if self.load_market and (not quality["qualified"] or close is None):
            data = load_hist_prices([ticker], start, self.as_of.isoformat(), adjusted=False, allow_partial=True)
            prices = data.get("prices", {}).get(ticker) or []
            if prices:
                source = data.get("sources", {}).get(ticker) or {}
                observed = dated(data.get("effective_dates", {}).get(ticker) or data.get("asof_effective"))
                close = number(prices[-1])
                quality = freshness(observed, self.as_of, "history", venue_calendar(ticker, source))
        observed_currency = str(source.get("currency") or source.get("quote_currency") or "").upper()
        # Native chart-scale pence are not GBP. Imported equity tickets use pounds.
        if observed_currency and observed_currency != currency and not (
                observed_currency in {"GBX", "GBP"} and currency == "GBP" and is_gbx_ticker(ticker, currency)):
            return None, {**quality, "status": "CURRENCY_MISMATCH", "observed_currency": observed_currency}
        if close is not None and currency == "GBP" and is_gbx_ticker(ticker, currency):
            close /= 100
        evidence = {**quality, "source": source.get("storage") or "historique local",
                    "provider": source.get("provider"), "snapshot": source.get("snapshot"),
                    "observation_date": observed.isoformat() if observed else None, "currency": currency,
                    "currency_evidence": observed_currency or "DEVISE DU TICKET"}
        return (close if quality["qualified"] and close is not None and close > 0 else None), evidence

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
            return run, payload
        return None, {}

    def deal(self, deal: Deal, actor_id: int, refresh: bool) -> tuple[ValuationRun | None, dict, str | None]:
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
            with self.session.begin_nested():
                payload, context = mtm_core(deal, self.session, 4000, body)
                if context is None:
                    return None, {}, "La valorisation attend la résolution de l’événement."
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
