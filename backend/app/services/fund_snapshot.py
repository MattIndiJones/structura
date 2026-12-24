"""Coherent position, settlement and risk view used by the fund close."""
from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from datetime import date, datetime, time, timezone
import math
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from ..core.risk_lifecycle import TERMINAL_EVENT_STATUSES
from ..db.fund_models import Fund, FundCashMovement, FundDealAllocation, FundEquityTrade, FundPortfolioLink
from ..db.models import Deal, DealEvent, Portfolio, position_sign
from ..db.trading_models import TradingExecution
from ..runtime import business_now, business_today
from .fund_marks import FundMarks, dated, json_dict, number, utc
from .fund_risk import RiskBook, barrier_details, json_dict_list
from .fund_terminal import recover_terminal_settlements


_CASH_TOLERANCE = 0.000001
INVESTOR_FLOW_KINDS = {"OPENING", "DEPOSIT", "WITHDRAWAL"}


def _scope(session: Session, fund: Fund, as_of: date, portfolio_id: int | None):
    rows = session.exec(select(FundPortfolioLink, Portfolio).join(
        Portfolio, FundPortfolioLink.portfolio_id == Portfolio.id,
    ).where(FundPortfolioLink.fund_id == fund.id, FundPortfolioLink.effective_date <= as_of)
      .order_by(Portfolio.id, FundPortfolioLink.effective_date, FundPortfolioLink.id)).all()
    scope = [(link, portfolio) for link, portfolio in rows if
             (link.ended_on is None or as_of < link.ended_on) and
             (portfolio_id is None or portfolio.id == portfolio_id)]
    if portfolio_id is not None and not scope:
        raise ValueError("Le portefeuille ne fait pas partie du fonds à cet arrêté.")
    if len({portfolio.id for _, portfolio in scope}) != len(scope):
        raise ValueError("Des rattachements de portefeuille se chevauchent à cet arrêté.")
    return scope


def fund_cutoff(fund: Fund, as_of: date) -> datetime:
    limit = datetime.combine(as_of, time.fromisoformat(fund.cutoff_time), ZoneInfo(fund.timezone))
    return limit.astimezone(timezone.utc)


def equity_amount(trade: FundEquityTrade) -> float:
    side = -1 if trade.side == "BUY" else 1
    return side * trade.quantity * trade.unit_price - trade.fees


def _different(amount: float) -> bool:
    return abs(amount) > _CASH_TOLERANCE


class _Snapshot:
    def __init__(self, fund, as_of, portfolio_id, marks):
        self.fund = fund
        self.as_of = as_of
        self.portfolio_id = portfolio_id
        self.marks = marks
        self.positions: list[dict] = []
        self.exceptions: list[dict] = []
        self.balances = defaultdict(float)
        self.obligations: list[dict] = []
        self.inflows: list[dict] = []
        self.risk = RiskBook()
        self.concentrations = defaultdict(lambda: {"nominal": 0.0, "market_value_partial": 0.0,
                                                  "settlement_receivable": 0.0, "contributors": []})

    def issue(self, code, message, portfolio_id=None, position_key=None, *, blocking=False):
        self.exceptions.append({"code": code, "message": message, "portfolio_id": portfolio_id,
                                "position_key": position_key, "blocking": blocking})

    def obligation(self, portfolio_id, currency, amount, due_date, kind, reference,
                   position_key, *, included_in_mtm=False):
        if not _different(amount):
            return
        self.obligations.append({
            "portfolio_id": portfolio_id, "currency": currency, "amount": amount,
            "due_date": due_date.isoformat() if due_date else None, "kind": kind, "reference": reference,
            "position_key": position_key, "overdue": due_date is not None and due_date < self.as_of,
            "included_in_mtm": included_in_mtm,
        })

    def cash(self, movement: FundCashMovement):
        self.balances[movement.portfolio_id, movement.currency] += movement.amount
        if movement.kind in INVESTOR_FLOW_KINDS or (
                self.portfolio_id is not None and movement.kind == "TRANSFER"):
            rate = self.marks.exchange(movement.currency) if movement.effective_date == self.as_of else None
            self.inflows.append({"id": movement.id, "portfolio_id": movement.portfolio_id,
                                 "currency": movement.currency, "amount": movement.amount,
                                 "date": movement.effective_date.isoformat(),
                                 "closing_fx": rate})

    def add_equities(self, trades, confirmations):
        grouped = defaultdict(list)
        currencies = defaultdict(set)
        for trade in trades:
            ticker = trade.ticker.upper()
            grouped[trade.portfolio_id, ticker, trade.currency].append(trade)
            currencies[trade.portfolio_id, ticker].add(trade.currency)
            amount = equity_amount(trade) - confirmations.get(trade.id, 0.0)
            self.obligation(trade.portfolio_id, trade.currency, amount, trade.settlement_date,
                            "TRADE_SETTLEMENT", trade.external_reference, f"equity:{ticker}")
        for (portfolio_id, ticker, currency), items in sorted(grouped.items()):
            quantity, realized = _equity_lots(items)
            if not _different(quantity):
                continue
            key = f"equity:{ticker}"
            if len(currencies[portfolio_id, ticker]) > 1:
                self.issue("EQUITY_CURRENCY_CONFLICT", f"Plusieurs devises de cotation pour {ticker}.",
                           portfolio_id, key, blocking=True)
            last = items[-1]
            close, evidence = self.marks.equity(ticker, currency)
            pos = {
                "position_key": key, "kind": "EQUITY", "instrument": ticker, "reference": ticker,
                "name": last.instrument_name, "portfolio_id": portfolio_id, "quantity": quantity,
                "currency": currency, "unit": "shares", "deal_id": None, "nominal": None, "issuer": None,
                "next_fixing": None, "underlyings": [{"ticker": ticker, "name": last.instrument_name, "spot": close,
                                                    "reference_spot": None}], "realized_before_fx": realized,
                "trade_ids": [t.id for t in items],
            }
            self.position(pos, None if close is None else quantity * close, evidence, max(quantity, 0), {"per_share"})
            self.risk.equity(pos, self.fund.currency)

    def position(self, pos, value_local, evidence, quantity, units):
        key, portfolio_id, currency = pos["position_key"], pos["portfolio_id"], pos["currency"]
        external_local, external_evidence = self.marks.external_value(portfolio_id, key, currency, quantity, units)
        value = self.marks.convert(value_local, currency)
        external_value = self.marks.convert(external_local, currency)
        pos.update(mtm=value, mtm_local=value_local, external_mtm=external_value,
                   external_mtm_local=external_local, internal_evidence=evidence, external_evidence=external_evidence,
                   valuation_gap=None if value is None or external_value is None else value - external_value)
        self.positions.append(pos)
        if value is None:
            message = evidence.get("reason") or f"Valeur interne ou change indisponible pour {pos['reference']}."
            code = "EQUITY_MARK_MISSING" if pos["kind"] == "EQUITY" else "INTERNAL_MARK_MISSING"
            self.issue(code, message, portfolio_id, key, blocking=True)
        if external_value is None:
            self.issue("EXTERNAL_MARK_MISSING", f"Comparaison externe indisponible pour {pos['reference']}.",
                       portfolio_id, key)

    def add_deal(self, allocation, deal, events, confirmed, executions, actor_id, refresh, terminal_settlement):
        portfolio_id, key = allocation.portfolio_id, f"deal:{deal.id}"
        try:
            signed_nominal = position_sign(deal) * deal.nominal
        except ValueError:
            self.issue("DEAL_DIRECTION", f"Sens non qualifié pour {deal.reference}.", portfolio_id, key, blocking=True)
            return
        currency = deal.devise or self.fund.currency
        principal = -signed_nominal * deal.price_traded / 100
        trading_proof = next((execution for execution in executions
                              if execution.settlement_status == "SETTLED" and execution.settled_at is not None
                              and execution.settled_at.date() <= self.as_of), None)
        actual_principal = confirmed.get((deal.id, "SETTLEMENT"), 0.0)
        if trading_proof is not None:
            # A trade in Trading is other documentary evidence for the same
            # movement, never a second cash posting. Historical allocations
            # after an already paid acquisition enter with their opening cash.
            if trading_proof.settled_at.date() >= allocation.effective_date:
                self.balances[portfolio_id, currency] += principal - actual_principal
            elif _different(actual_principal):
                self.issue("TRADE_PROOF_BEFORE_ALLOCATION", f"Règlement à rapprocher pour {deal.reference}.",
                           portfolio_id, key, blocking=True)
            actual_principal = principal
        self.obligation(portfolio_id, currency, principal - actual_principal, dated(deal.value_date),
                        "TRADE_SETTLEMENT", deal.reference, key)

        terminal = next((event for event in events if event.status in TERMINAL_EVENT_STATUSES and
                         dated(event.event_date) is not None and dated(event.event_date) <= self.as_of), None)
        observations = [event for event in events if event.parent_event_id is None and event.t_years > 0]
        next_rank, next_fixing = next(
            ((rank, event.event_date) for rank, event in enumerate(observations, 1)
             if dated(event.event_date) is not None and dated(event.event_date) > self.as_of),
            (None, None),
        )
        if terminal is not None:
            self._terminal(allocation, deal, signed_nominal, currency, key, confirmed, terminal_settlement)
            return

        run, payload, error = self.marks.deal(deal, actor_id, refresh)
        market_payload = json_dict(run.market_data_json) if run is not None else {}
        market_observations = {row["name"]: row for row in market_payload.get("observations", ())
                               if row.get("name")}
        underlyings = [{
            "ticker": underlying.get("ticker"), "name": underlying.get("name") or underlying.get("ticker") or "Sous-jacent",
            "spot": market_observations.get(underlying.get("name"), {}).get("effective_spot"),
            "reference_spot": market_observations.get(underlying.get("name"), {}).get("reference_spot"),
        } for underlying in json_dict_list(deal.underlyings_json)]
        worst_of, barriers = barrier_details(run, underlyings, next_rank)
        pos = {"position_key": key, "kind": "DEAL", "instrument": deal.product_type or "Produit structuré",
               "reference": deal.reference, "name": deal.reference, "portfolio_id": portfolio_id,
               "quantity": signed_nominal, "currency": currency, "unit": "nominal", "deal_id": deal.id,
               "nominal": abs(signed_nominal), "issuer": deal.contrepartie or None,
               "issuer_id": deal.counterparty_id, "next_fixing": next_fixing, "underlyings": underlyings,
               "allocation_id": allocation.id, "worst_of": worst_of, "barriers": barriers}
        clean_mark = number(payload.get("mtm"))
        raw_mark = clean_mark * signed_nominal if clean_mark is not None else None
        adjustment = self._coupon_adjustment(allocation, deal, signed_nominal, currency, payload, confirmed)
        if raw_mark is not None:
            raw_mark += adjustment
        evidence = {"run_id": run.id if run else None, "context_hash": run.context_hash if run else None,
                    "contract_version": deal.contract_version, "market": market_payload,
                    "source": "STRUCTURA_MTM", "reason": error, "valuation_date": self.as_of.isoformat()}
        if "native_archive_ids" in payload:
            evidence["native_archive_ids"] = payload["native_archive_ids"]
        self.position(pos, raw_mark, evidence, signed_nominal, {"percent"})
        fx = self.marks.exchange(currency)
        self.risk.deal(pos, self.marks, run, deal, None if fx is None else signed_nominal * fx, self.fund.currency)
        self.concentrate(deal, pos, 0.0)

    def _coupon_adjustment(self, allocation, deal, signed_nominal, currency, payload, confirmed):
        # The deal MtM includes discounted future observed coupons but treats
        # due coupons as paid by date. Replace that assumption with evidence
        # from this fund's settled ledger; do not value a coupon twice.
        key = f"deal:{deal.id}"
        receipts = confirmed.get((deal.id, "COUPON"), 0.0)
        raw_flows = [
            (flow, include) for values, include in ((payload.get("settled_cash_flows", []), False),
                                                    (payload.get("unsettled_cash_flows", []), True))
            for flow in values if isinstance(flow, dict)
        ]
        adjustment = 0.0
        for flow, included in sorted(raw_flows, key=lambda row: row[0].get("payment_date", "")):
            payment = dated(flow.get("payment_date"))
            fraction = number(flow.get("cf"))
            if payment is None or payment < allocation.effective_date or fraction is None or fraction == 0:
                continue
            signed = signed_nominal * fraction
            if signed * receipts > 0:
                applied = math.copysign(min(abs(receipts), abs(signed)), signed)
                receipts -= applied
            else:
                applied = 0.0
            remaining = signed - applied
            if included:
                pv = number(flow.get("pv"))
                if pv is not None:
                    adjustment -= pv * signed_nominal * applied / signed
            else:
                adjustment += remaining
            self.obligation(allocation.portfolio_id, currency, remaining, payment,
                            "COUPON", deal.reference, key, included_in_mtm=True)
        if receipts and payload.get("partial_cash_history"):
            self.issue("COUPON_HISTORY_INCOMPLETE", f"Historique des coupons incomplet pour {deal.reference}.",
                       allocation.portfolio_id, key, blocking=True)
        return adjustment

    def _terminal(self, allocation, deal, signed, currency, key, confirmed, terminal_settlement):
        amount = terminal_settlement.fraction if terminal_settlement else number(deal.settlement_amount)
        portfolio_id = allocation.portfolio_id
        if amount is None:
            self.issue("REDEMPTION_AMOUNT_MISSING", f"Flux terminal non confirmé pour {deal.reference}.",
                       portfolio_id, key, blocking=True)
            return
        balance = amount * signed - confirmed.get((deal.id, "REDEMPTION"), 0.0)
        due_date = (terminal_settlement.due_date if terminal_settlement else
                    dated(deal.settlement_date) or dated(deal.payment_date))
        self.obligation(portfolio_id, currency, balance, due_date, "REDEMPTION", deal.reference, key)
        lifetime = number(deal.realized_payout)
        past_coupons = 0.0
        if lifetime is not None and (dated(deal.trade_date) or self.as_of) >= allocation.effective_date:
            past_coupons = (lifetime - amount) * signed - confirmed.get((deal.id, "COUPON"), 0.0)
            self.obligation(portfolio_id, currency, past_coupons, None, "COUPON", deal.reference, key)
            if _different(past_coupons):
                self.issue("COUPON_CASH_RECONCILIATION", f"Coupons historiques à rapprocher pour {deal.reference}.",
                           portfolio_id, key)
        if not (_different(balance) or _different(past_coupons)):
            return
        pos = {"position_key": key, "deal_id": deal.id, "portfolio_id": portfolio_id,
               "reference": deal.reference, "currency": currency, "issuer": deal.contrepartie,
               "nominal": 0.0, "mtm": 0.0}
        self.concentrate(deal, pos, balance + past_coupons)

    def concentrate(self, deal, pos, receivable):
        key = str(deal.counterparty_id) if deal.counterparty_id is not None else deal.contrepartie or "UNKNOWN"
        line = self.concentrations[key]
        line.update(key=key, issuer=deal.contrepartie or "Émetteur non identifié", issuer_id=deal.counterparty_id)
        currency = pos["currency"]
        line["nominal"] += self.marks.convert(pos["nominal"], currency) or 0
        if pos["mtm"] is None:
            line["status"] = "PARTIAL"
        line["market_value_partial"] += pos["mtm"] or 0
        debt = self.marks.convert(receivable, currency)
        if debt is None:
            line["status"] = "PARTIAL"
        line["settlement_receivable"] += debt or 0
        line["contributors"].append({"portfolio_id": pos["portfolio_id"], "position_key": pos["position_key"],
                                     "deal_id": deal.id, "reference": deal.reference,
                                     "market_value": pos["mtm"], "receivable": debt})
        line.setdefault("status", "COMPLETE" if deal.counterparty_id is not None else "UNQUALIFIED")

    def result(self, scope, transfers):
        for transfer, moves in sorted(transfers.items()):
            if len(moves) != 2 or len({m.currency for m in moves}) != 1 or _different(sum(m.amount for m in moves)):
                for portfolio_id in sorted({m.portfolio_id for m in moves}):
                    self.issue("TRANSFER_OPEN", f"Transfert interne {transfer} à rapprocher.", portfolio_id,
                               blocking=True)
        grouped: dict[tuple[int, str], list] = defaultdict(list)
        for row in self.obligations:
            grouped[row["portfolio_id"], row["currency"]].append(row)
        cash_rows = []
        for portfolio_id, ccy in sorted(set(grouped) | set(self.balances)):
            balance = self.balances[portfolio_id, ccy]
            obligations = grouped[portfolio_id, ccy]
            pending = math.fsum(item["amount"] for item in obligations)
            pnl_cash = balance + math.fsum(row["amount"] for row in obligations if not row["included_in_mtm"])
            converted = self.marks.convert(pnl_cash, ccy)
            if converted is None:
                self.issue("MISSING_FX", f"Change indisponible pour la trésorerie en {ccy}.", portfolio_id, blocking=True)
            if abs(balance) > _CASH_TOLERANCE and balance < 0:
                self.issue("CASH_DEFICIT", f"Trésorerie confirmée négative en {ccy}.", portfolio_id)
            future_credit = balance
            for due in sorted({o["due_date"] for o in obligations if o["due_date"]}):
                future_credit += math.fsum(o["amount"] for o in obligations if o["due_date"] == due)
                if future_credit < -_CASH_TOLERANCE:
                    self.issue("PROJECTED_CASH_DEFICIT", f"Manque de trésorerie projeté en {ccy} au {due}.", portfolio_id)
                    break
            cash_rows.append({"portfolio_id": portfolio_id, "currency": ccy, "balance": balance, "pending": pending,
                              "projected": balance + pending, "nav_amount": converted,
                              "balance_reporting": self.marks.convert(balance, ccy),
                              "overdue": [o for o in obligations if o["overdue"]], "obligations": obligations})
            self.risk.fx({"portfolio_id": portfolio_id, "deal_id": None, "currency": ccy,
                          "reference": f"Trésorerie {ccy}", "position_key": f"cash:{portfolio_id}:{ccy}"}, converted,
                         self.fund.currency)
        known_cash = math.fsum(row["nav_amount"] or 0.0 for row in cash_rows)
        reported_cash = [row["balance_reporting"] for row in cash_rows]
        confirmed_cash = math.fsum(reported_cash) if all(value is not None for value in reported_cash) else None
        partial = known_cash + math.fsum(row["mtm"] or 0.0 for row in self.positions)
        external_partial = known_cash + math.fsum(row["external_mtm"] or 0.0 for row in self.positions)
        complete = bool(scope) and not any(item["blocking"] for item in self.exceptions)
        external_complete = bool(scope) and all(p["external_mtm"] is not None for p in self.positions) and not any(
            item["blocking"] and item["code"] != "EQUITY_MARK_MISSING" for item in self.exceptions
        )
        totals = {"nav": partial if complete else None, "nav_partial": partial,
                  "external_nav_partial": external_partial,
                  "external_nav": external_partial if external_complete else None,
                  "pending_cash": math.fsum(self.marks.convert(row["pending"], row["currency"]) or 0 for row in cash_rows),
                  "pnl": None, "pnl_from": None, "cash_and_claims": known_cash,
                  "confirmed_cash": confirmed_cash}
        for item in self.concentrations.values():
            item["pct_nav"] = (100 * (item["market_value_partial"] + item["settlement_receivable"]) / totals["nav"]
                               if totals["nav"] and totals["nav"] > 0 and item["status"] == "COMPLETE" else None)
        factors, scenarios = self.risk.output(totals["nav"])
        if self.risk.covered < self.risk.eligible:
            for position in self.positions:
                scope_key = position["portfolio_id"], position["position_key"]
                if scope_key not in self.risk.covered_positions:
                    self.issue("RISK_COVERAGE", "Facteurs de risque incomplets pour cette position.",
                               position["portfolio_id"], position["position_key"])
        portfolio_statuses = []
        for _, portfolio in scope:
            issues = [item for item in self.exceptions if item["portfolio_id"] == portfolio.id]
            positions = [item for item in self.positions if item["portfolio_id"] == portfolio.id]
            cash = [item for item in cash_rows if item["portfolio_id"] == portfolio.id]
            blocking = any(item["blocking"] for item in issues)
            subtotal = math.fsum(item["mtm"] or 0 for item in positions) + math.fsum(
                item["nav_amount"] or 0 for item in cash)
            portfolio_statuses.append({
                "portfolio_id": portfolio.id, "status": "EXCEPTION" if blocking else "PARTIAL" if issues else "COMPLETE",
                "blocking": blocking, "exceptions": issues, "positions": len(positions),
                "nav": None if blocking else subtotal,
            })
        return {
            "as_of": self.as_of.isoformat(), "fund_id": self.fund.id, "fund_name": self.fund.name,
            "portfolio_id": self.portfolio_id,
            "currency": self.fund.currency, "portfolios": [
                {"id": p.id, "name": p.name, "effective_date": link.effective_date.isoformat()} for link, p in scope],
            "positions": self.positions, "cash": cash_rows, "investor_flows": self.inflows,
            "portfolio_statuses": portfolio_statuses,
            "risk_by_factor": factors, "concentrations": list(self.concentrations.values()),
            "scenarios": scenarios, "exceptions": self.exceptions, "totals": totals, "fx": self.marks.fx,
            "coverage": {"positions": len(self.positions), "internal": sum(p["mtm"] is not None for p in self.positions),
                         "external": sum(p["external_mtm"] is not None for p in self.positions),
                         "risk": self.risk.covered, "risk_eligible": self.risk.eligible},
        }


def _equity_lots(trades: Iterable[FundEquityTrade]) -> tuple[float, float]:
    lots = deque()
    realized = 0.0
    for trade in trades:
        if trade.side == "BUY":
            lots.append([trade.quantity, trade.unit_price + trade.fees / trade.quantity])
            continue
        remaining = trade.quantity
        sold_at = trade.unit_price - trade.fees / trade.quantity
        while lots and _different(remaining):
            lot = lots[0]
            used = min(remaining, lot[0])
            realized += used * (sold_at - lot[1])
            remaining -= used
            lot[0] -= used
            if not _different(lot[0]):
                lots.popleft()
        if _different(remaining):
            raise ValueError(f"Vente supérieure au stock historique pour {trade.ticker}.")
    return math.fsum(count for count, _ in lots), realized


def build_fund_snapshot(session: Session, fund: Fund, actor_id: int, as_of: date,
                        portfolio_id: int | None = None, mode: str = "close",
                        *, refresh: bool = False) -> dict:
    if as_of > business_today():
        raise ValueError("La date de l’arrêté ne peut pas être future.")
    scope = _scope(session, fund, as_of, portfolio_id)
    pocket_ids = {portfolio.id for _, portfolio in scope}
    pairs = session.exec(select(FundDealAllocation, Deal).join(Deal, FundDealAllocation.deal_id == Deal.id).where(
        FundDealAllocation.fund_id == fund.id, FundDealAllocation.portfolio_id.in_(pocket_ids),
        FundDealAllocation.effective_date <= as_of).order_by(FundDealAllocation.id)).all()
    deal_ids = {deal.id for _, deal in pairs}
    load_market = mode in {"close", "valuation"}
    market_cutoff = min(fund_cutoff(fund, as_of), utc(business_now()))
    marks = FundMarks(session, fund.id, fund.currency, as_of, market_cutoff, deal_ids, pocket_ids,
                      load_market=load_market, refresh=refresh and load_market)
    snapshot = _Snapshot(fund, as_of, portfolio_id, marks)
    confirmed_equity = defaultdict(float)
    confirmed_deal = defaultdict(float)
    transfers = defaultdict(list)
    movements = session.exec(select(FundCashMovement).where(
        FundCashMovement.fund_id == fund.id, FundCashMovement.effective_date <= as_of,
    ).order_by(FundCashMovement.effective_date, FundCashMovement.id)).all()
    for movement in movements:
        if movement.transfer_key and portfolio_id is None:
            transfers[movement.transfer_key].append(movement)
        if movement.portfolio_id in pocket_ids:
            snapshot.cash(movement)
            if movement.equity_trade_id is not None:
                confirmed_equity[movement.equity_trade_id] += movement.amount
            if movement.deal_id is not None:
                confirmed_deal[movement.deal_id, movement.kind] += movement.amount
    trades = session.exec(select(FundEquityTrade).where(
        FundEquityTrade.fund_id == fund.id, FundEquityTrade.portfolio_id.in_(pocket_ids),
        FundEquityTrade.trade_date <= as_of,
    ).order_by(FundEquityTrade.trade_date, FundEquityTrade.id)).all()
    snapshot.add_equities(trades, confirmed_equity)
    events = defaultdict(list)
    executions = defaultdict(list)
    event_rows = session.exec(select(DealEvent).where(DealEvent.deal_id.in_(deal_ids))
                              .order_by(DealEvent.event_date, DealEvent.id)).all()
    terminal_settlements = recover_terminal_settlements(session, (deal for _, deal in pairs), event_rows)
    for event in event_rows:
        events[event.deal_id].append(event)
    for execution in session.exec(select(TradingExecution).where(TradingExecution.deal_id.in_(deal_ids))
                                  .order_by(TradingExecution.id)):
        executions[execution.deal_id].append(execution)
    for allocation, deal in pairs:
        snapshot.add_deal(allocation, deal, events[deal.id], confirmed_deal, executions[deal.id],
                          actor_id, load_market, terminal_settlements.get(deal.id))
    return snapshot.result(scope, transfers)
