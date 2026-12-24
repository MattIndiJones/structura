"""Read-only linear hedge analysis on an immutable fund publication."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import floor, fsum, isclose

from sqlmodel import Session, select

from ..db.fund_models import FundPublication, FundRun
from ..db.models import ValuationRun
from .fund_marks import dated, json_dict, mark_context, number


DELTA_UNIT = "+1 % spot"
MAX_HEDGE_UNITS = 1_000_000_000


@dataclass(frozen=True)
class _CashProjection:
    balance: Decimal | None
    minimum: Decimal | None = None
    minimum_date: date | None = None

    def evidence(self, currency, settlement_date):
        return {
            "currency": currency, "settlement_date": settlement_date.isoformat(),
            "minimum_balance": float(self.minimum) if self.minimum is not None else None,
            "minimum_date": self.minimum_date.isoformat() if self.minimum_date is not None else None,
        }


def _cash_projection(row, as_of):
    """Rebuild the spendable cash ladder from the archived local obligations."""
    if row is None:
        return _CashProjection(Decimal(0), Decimal(0), as_of)
    if (raw_balance := number(row.get("balance"))) is None:
        return _CashProjection(None)
    balance = Decimal(str(raw_balance))
    obligations = row.get("obligations")
    if not isinstance(obligations, list):
        return _CashProjection(balance)

    debits, credits = defaultdict(Decimal), defaultdict(Decimal)
    for item in obligations:
        if (not isinstance(item, dict) or item.get("portfolio_id") != row["portfolio_id"]
                or item.get("currency") != row["currency"] or (value := number(item.get("amount"))) is None):
            return _CashProjection(balance)
        amount = Decimal(str(value))
        due = dated(item.get("due_date"))
        if amount < 0:
            debits[max(as_of, due) if due else as_of] += amount
        elif due and due > as_of:
            credits[due] += amount

    current = minimum = balance
    minimum_date = as_of
    for day in sorted(debits.keys() | credits.keys()):
        # A dated receipt can support later payments. Without intraday
        # settlement evidence it cannot cover debits due on the same day.
        current += debits[day]
        if current < minimum:
            minimum, minimum_date = current, day
        current += credits[day]
    return _CashProjection(balance, minimum, minimum_date)


def _positive(value):
    value = number(value)
    return value if value is not None and value > 0 else None


def _quote(provider, source, currency, spot, day, *, snapshot_id=None, archive_id=None):
    return {
        "provider": provider, "source": source, "spot": spot, "currency": currency,
        "observed_on": day, "snapshot_id": snapshot_id,
        "archive_ids": [archive_id] if archive_id is not None else [],
        "synthetic": provider == "SYNTHETIC_SCENARIO",
    }


def _spot_quote(position, day):
    evidence = position.get("internal_evidence") or {}
    quantity = _positive(position.get("quantity"))
    value = _positive(position.get("mtm_local"))
    if (quantity is None or value is None or evidence.get("qualified") is not True
            or evidence.get("observation_date") != day or not evidence.get("provider")
            or evidence.get("currency") != position["currency"]
            or evidence.get("currency_evidence") in (None, "DEVISE DU TICKET")):
        return None
    return _quote(evidence.get("provider"), evidence.get("source"), position["currency"],
                  value / quantity, day, snapshot_id=evidence.get("snapshot"))


def _archived_equity_quotes(position, archive, day):
    evidence = position.get("internal_evidence") or {}
    if (archive is None or archive.deal_id != position.get("deal_id") or archive.run_type not in {"MTM", "GREEKS"}
            or archive.context_hash != evidence.get("context_hash")
            or archive.contract_version != evidence.get("contract_version") or evidence.get("valuation_date") != day):
        return
    context = mark_context(archive)
    market = evidence.get("market") or {}
    data = (market.get("market_used") or {}).get("data") or {}
    history = data.get("contractual_history") or {}
    provider = history.get("provider") or data.get("provider")
    price_type = history.get("price_type")
    raw_close = price_type == "UNADJUSTED_CLOSE" or (
        provider == "SYNTHETIC_SCENARIO" and price_type == "SYNTHETIC_RAW_CLOSE"
    )
    if (not context or number(context.get("T_elapsed")) is None or context["T_elapsed"] < 0
            or not provider or history.get("adjusted") is not False or not raw_close):
        return
    metadata = {row.get("ticker"): row for row in (context.get("valuation_context") or {}).get("underlyings", [])}
    for row in market.get("observations", []):
        ticker = row.get("ticker")
        instrument = metadata.get(ticker) or {}
        currency = instrument.get("ccy") or instrument.get("currency")
        spot = _positive(row.get("effective_spot"))
        if (not ticker or instrument.get("asset_class") != "equity" or not currency
                or currency != position.get("currency") or instrument.get("fx_mode") not in (None, "none", "native")
                or (history.get("effective_dates") or {}).get(ticker) != day or spot is None):
            continue
        yield ticker, _quote(provider, "STRUCTURA_MTM", currency, spot, day, archive_id=archive.id)


def _consistent(quotes):
    if not quotes:
        return False
    first = quotes[0]
    return all(q["currency"] == first["currency"] and isclose(q["spot"], first["spot"], rel_tol=1e-8, abs_tol=1e-8)
               for q in quotes)


class HedgeBasis:
    """The selected publication is the sole source of positions and risk inputs."""

    def __init__(self, session: Session, publication: FundPublication, run: FundRun):
        self.snapshot = json_dict(run.result_json)
        self.as_of = publication.as_of_date
        self.day = self.as_of.isoformat()
        self.currency = self.snapshot.get("currency")
        if not self.currency or self.snapshot.get("as_of") != self.day:
            raise ValueError("L’arrêté ne contient pas une photographie de fonds exploitable.")
        self.nav = _positive((self.snapshot.get("totals") or {}).get("nav"))
        self.context = {"publication_id": publication.id, "run_id": run.id, "version": publication.version,
                        "as_of": self.day, "currency": self.currency, "nav": self.nav}
        self.portfolios = {row["id"]: {"id": row["id"], "name": row["name"]}
                           for row in self.snapshot.get("portfolios", [])}
        self.positions = self.snapshot.get("positions", [])
        self.pocket_nav = {row["portfolio_id"]: _positive(row.get("nav"))
                           for row in self.snapshot.get("portfolio_statuses", [])}
        self.delta = {row["factor"]: row for row in self.snapshot.get("risk_by_factor", [])
                      if row.get("measure") == "delta" and row.get("unit") == DELTA_UNIT}
        self.position_pockets = defaultdict(set)
        self.spot_positions = {}
        self.cash_rows = {(row["portfolio_id"], row["currency"]): row for row in self.snapshot.get("cash", [])}
        for row in self.positions:
            self.position_pockets[row["position_key"]].add(row["portfolio_id"])
            if row.get("kind") == "EQUITY":
                self.spot_positions[row["portfolio_id"], row["instrument"]] = row
        self.quotes, self.direct_quotes = self._markets(session)

    def _fx(self, currency):
        if currency == self.currency:
            return 1.0
        evidence = (self.snapshot.get("fx") or {}).get(currency) or {}
        if (evidence.get("qualified") is True and evidence.get("effective_date") == self.day
                and evidence.get("from_ccy") == currency and evidence.get("to_ccy") == self.currency):
            return _positive(evidence.get("rate"))
        return None

    def _markets(self, session):
        structured = [p for p in self.positions if p.get("kind") == "DEAL"]
        archive_ids = {(p.get("internal_evidence") or {}).get("run_id") for p in structured} - {None}
        archives = {row.id: row for row in session.exec(select(ValuationRun).where(ValuationRun.id.in_(archive_ids)))} if archive_ids else {}
        observed = defaultdict(list)
        direct = defaultdict(list)
        for position in self.spot_positions.values():
            if quote := _spot_quote(position, self.day):
                direct[position["instrument"]].append(quote)
                observed[position["instrument"]].append(quote)
        for position in structured:
            archive = archives.get((position.get("internal_evidence") or {}).get("run_id"))
            for ticker, quote in _archived_equity_quotes(position, archive, self.day):
                observed[ticker].append(quote)
        quotes = {}
        direct_quotes = {}
        for ticker, items in observed.items():
            if not _consistent(items) or (rate := self._fx(items[0]["currency"])) is None:
                continue
            archive_ids = sorted({archive_id for item in items for archive_id in item["archive_ids"]})
            # A direct quote is preferred when available. Any synthetic input bounds the analysis to UAT.
            chosen = direct[ticker][0] if direct[ticker] else items[0]
            quote = {**chosen, "archive_ids": archive_ids, "fx_to_fund": rate,
                     "synthetic": any(item["synthetic"] for item in items)}
            quotes[ticker] = quote
            if direct[ticker]:
                direct_quotes[ticker] = quote
        return quotes, direct_quotes

    def _delta_base(self, ticker, portfolio_id=None):
        factor = self.delta[ticker]
        contributors = factor.get("contributors", [])
        rows = [r for r in contributors if portfolio_id is None or r["portfolio_id"] == portfolio_id]
        missing_keys = factor.get("missing", [])
        missing = [key for key in missing_keys if portfolio_id is None or
                   not self.position_pockets.get(str(key)) or portfolio_id in self.position_pockets[str(key)]]
        if (missing or not contributors or
                (factor.get("status") != "COMPLETE" and (portfolio_id is None or not missing_keys))):
            return ("PARTIAL" if rows else "UNAVAILABLE"), None, None, rows
        values = [r["value"] for r in rows]
        return "COMPLETE", fsum(values), fsum(map(abs, values)), rows

    def _cash(self, portfolio_id, currency):
        return _cash_projection(self.cash_rows.get((portfolio_id, currency)), self.as_of)

    def _held(self, portfolio_id, ticker, currency):
        row = self.spot_positions.get((portfolio_id, ticker)) or {}
        if row.get("currency") != currency:
            return 0.0
        return _positive(row.get("quantity")) or 0.0

    def _capacity(self, portfolio_id, ticker, hedge_type, side, quote, cash, fee_bps=0):
        if hedge_type == "overlay":
            return MAX_HEDGE_UNITS
        if side == "SELL":
            return min(MAX_HEDGE_UNITS, floor(self._held(portfolio_id, ticker, quote["currency"])))
        if cash.minimum is None or cash.minimum <= 0:
            return 0
        cost = Decimal(str(quote["spot"])) * (1 + Decimal(str(fee_bps)) / 10_000)
        return min(MAX_HEDGE_UNITS, floor(cash.minimum / cost))

    def candidate(self, portfolio_id, ticker, hedge_type):
        factor = self.delta[ticker]
        _, net, _, _ = self._delta_base(ticker)
        _, pocket_net, _, _ = self._delta_base(ticker, portfolio_id)
        quote = (self.direct_quotes if hedge_type == "spot" else self.quotes).get(ticker)
        side = ("SELL" if net > 0 else "BUY") if net else None
        cash = self._cash(portfolio_id, quote["currency"]) if quote and hedge_type == "spot" else None
        delta_per_unit = quote["spot"] * quote["fx_to_fund"] / 100 if quote is not None else None
        usage = ("UAT_ONLY" if quote and quote["synthetic"] else
                 "ANALYSIS_ONLY" if hedge_type == "overlay" else "SPOT_SIMULATION")
        cap = self._capacity(portfolio_id, ticker, hedge_type, side, quote, cash) if quote and side else 0
        target = abs(net) / delta_per_unit if net is not None and delta_per_unit is not None else None
        units = min(cap, floor(target)) if target is not None else None
        if net is None:
            status, reason = "UNAVAILABLE", "Delta consolidé incomplet à cet arrêté."
        elif quote is None:
            status = "UNAVAILABLE"
            reason = ("Cotation au comptant datée et concordante indisponible dans cet arrêté."
                      if hedge_type == "spot" else "Sous-jacent actions, date de cours ou change incompatibles ou indisponibles.")
        elif side == "BUY" and cash is not None and cash.minimum is None:
            status, reason = "UNAVAILABLE", "Échéancier de trésorerie indisponible dans cet arrêté."
        elif not side or target < 1:
            status, reason = "CONSTRAINED", "Le delta résiduel est inférieur à une unité entière."
        elif cap < floor(target):
            if hedge_type == "overlay":
                reason = "Quantité plafonnée par la limite du simulateur."
            elif side == "SELL":
                reason = "Vente limitée aux titres détenus dans ce portefeuille."
            else:
                reason = "Achat limité par le solde de trésorerie le plus bas de l’échéancier."
            status = "CONSTRAINED"
        else:
            status, reason = "AVAILABLE", None
        residual = None if units is None else net + units * delta_per_unit * (-1 if side == "SELL" else 1)
        return {
            "id": f"{portfolio_id}:{ticker}:{hedge_type}", "ticker": ticker, "label": factor["label"],
            "portfolio_id": portfolio_id, "hedge_type": hedge_type, "side": side, "status": status,
            "usage": usage, "reason": reason, "quote": quote, "net_delta": net, "portfolio_net_delta": pocket_net,
            "delta_per_unit": delta_per_unit, "continuous_units": target, "default_units": units,
            "max_units": cap, "held_shares": self._held(portfolio_id, ticker, quote["currency"]) if quote else 0.0,
            "cash_capacity": cash.evidence(quote["currency"], self.as_of) if cash is not None else None,
            "residual_delta": residual, "rounding": "TOWARD_ZERO",
        }

    def proposals(self):
        tickers = sorted(self.delta, key=lambda ticker: -abs(number(self.delta[ticker].get("net")) or 0))
        candidates = [self.candidate(pid, ticker, hedge_type) for ticker in tickers
                      for pid in self.portfolios for hedge_type in ("spot", "overlay")]
        return {"context": self.context, "portfolios": list(self.portfolios.values()), "candidates": candidates}

    def _delta_comparison(self, ticker, trade, portfolio_id=None):
        status, net, gross, rows = self._delta_base(ticker, portfolio_id)
        hedge_delta = trade["signed_units"] * trade["unit_delta"]
        if trade["hedge_type"] == "spot":
            # Spot modifies an existing position's contribution; an overlay is a separate risk leg.
            prior = next((r["value"] for r in rows if r["portfolio_id"] == trade["portfolio_id"]
                          and r["position_key"] == f"equity:{ticker}"), 0.0)
            gross_change = abs(prior + hedge_delta) - abs(prior)
        else:
            gross_change = abs(hedge_delta)
        return {"status": status, "unit": DELTA_UNIT, "net_before": net, "gross_before": gross,
                "net_after": net + hedge_delta if net is not None else None,
                "gross_after": gross + gross_change if gross is not None else None, "hedge_delta": hedge_delta}

    def _scenario_side(self, scenario, impact, portfolio_id=None):
        rows = [r for r in scenario.get("contributors", []) if portfolio_id is None or r["portfolio_id"] == portfolio_id]
        missing = [r for r in scenario.get("missing", []) if portfolio_id is None or r["portfolio_id"] == portfolio_id]
        before = fsum(r["value"] for r in rows) if rows and not missing else None
        after = before + impact if before is not None and impact is not None else None
        status = ("COMPLETE" if after is not None else
                  "PARTIAL" if rows or impact is not None else
                  "NOT_APPLICABLE" if scenario.get("status") == "NOT_APPLICABLE" else "UNAVAILABLE")
        nav = self.nav if portfolio_id is None else self.pocket_nav.get(portfolio_id)
        return {"status": status, "before": before, "impact": impact, "after": after,
                "before_pct_nav": before / nav * 100 if nav and before is not None else None,
                "after_pct_nav": after / nav * 100 if nav and after is not None else None}

    def _scenarios(self, trade, quote):
        signed_value = trade["unit_delta"] * 100 * trade["signed_units"]
        rows = []
        for scenario in self.snapshot.get("scenarios", []):
            key = scenario.get("key")
            spot_shock = number(scenario.get("spot"))
            impact = None
            if key in {"equity_up", "equity_down"} and spot_shock is not None:
                impact = signed_value * spot_shock
            elif key == "fx_down" and number(scenario.get("fx")) is not None:
                if quote["currency"] == self.currency or trade["hedge_type"] == "spot":
                    # The spot purchase or sale is funded or received in the same quote currency.
                    impact = 0.0
            rows.append({"key": key, "label": scenario["label"], "fund": self._scenario_side(scenario, impact),
                         "portfolio": self._scenario_side(scenario, impact, trade["portfolio_id"])})
        return rows

    def simulate(self, *, portfolio_id, ticker, hedge_type, side, units, fee_bps, funding_bps, horizon_days):
        if portfolio_id not in self.portfolios:
            raise ValueError("Le portefeuille ne figure pas dans cet arrêté publié.")
        if ticker not in self.delta:
            raise ValueError("Ce sous-jacent n’a pas de facteur delta compatible dans cet arrêté.")
        candidate = self.candidate(portfolio_id, ticker, hedge_type)
        quote = candidate["quote"]
        if quote is None:
            raise ValueError(candidate["reason"])
        cash = self._cash(portfolio_id, quote["currency"]) if hedge_type == "spot" else None
        cap = self._capacity(portfolio_id, ticker, hedge_type, side, quote, cash, fee_bps)
        if units > cap:
            if hedge_type == "overlay":
                raise ValueError("Quantité supérieure au plafond de la couverture théorique.")
            if side == "SELL":
                raise ValueError("Vente au comptant supérieure au nombre de titres détenus dans ce portefeuille.")
            if cash.minimum is None:
                raise ValueError("Échéancier de trésorerie indisponible dans cet arrêté.")
            raise ValueError(f"Achat au comptant limité à {cap} titre(s), frais inclus, "
                             f"d’après le minimum de trésorerie du {cash.minimum_date:%d/%m/%Y}.")
        sign = -1 if side == "SELL" else 1
        local_notional = units * quote["spot"]
        notional = local_notional * quote["fx_to_fund"]
        fees = notional * fee_bps / 10_000
        financing = 0.0 if (hedge_type == "spot" and side == "SELL") else notional * funding_bps / 10_000 * horizon_days / 365
        balance = cash_after = cash_currency = cash_evidence = None
        if cash is not None:
            cash_currency = quote["currency"]
            cash_evidence = cash.evidence(cash_currency, self.as_of)
            gross = Decimal(str(quote["spot"])) * units
            change = -sign * gross - gross * Decimal(str(fee_bps)) / 10_000
            if cash.balance is not None:
                balance, cash_after = float(cash.balance), float(cash.balance + change)
            cash_evidence["minimum_balance_after"] = float(cash.minimum + change) if cash.minimum is not None else None
        trade = {"portfolio_id": portfolio_id, "ticker": ticker, "hedge_type": hedge_type, "side": side,
                 "units": units, "signed_units": sign * units, "unit_delta": candidate["delta_per_unit"],
                 "notional": notional, "currency": self.currency, "fees": fees, "financing": financing,
                 "total_cost": fees + financing, "cash_before": balance, "cash_after": cash_after,
                 "cash_capacity": cash_evidence,
                 "cash_currency": cash_currency, "fee_bps": fee_bps, "funding_bps": funding_bps,
                 "horizon_days": horizon_days}
        return {"context": self.context, "candidate": candidate, "trade": trade,
                "delta": {"fund": self._delta_comparison(ticker, trade),
                          "portfolio": self._delta_comparison(ticker, trade, portfolio_id)},
                "scenarios": self._scenarios(trade, quote), "unchanged_measures": ["gamma", "vega", "rho"]}
