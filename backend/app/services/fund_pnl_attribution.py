"""Reconcile a published P&L against the exact comparison frozen at its close."""
from __future__ import annotations

from collections import defaultdict
from math import fsum
from types import SimpleNamespace

from sqlmodel import Session, select

from ..db.fund_models import FundPublication, FundRun
from ..db.models import position_sign
from .fund_marks import dated, json_dict, number
from .fund_snapshot import INVESTOR_FLOW_KINDS


_TOLERANCE = 0.000001


def _zero(value):
    return 0.0 if abs(value) <= _TOLERANCE else value


def _sum_known(values):
    values = list(values)
    return fsum(values) if all(value is not None for value in values) else None


def _delta(new, old):
    return new - old if new is not None and old is not None else None


def _rows(payload, key):
    value = payload.get(key)
    return value if isinstance(value, list) else []


def _line(kind, portfolio, key, reference, name, old_mark, new_mark, cash, claims):
    marks = _delta(new_mark, old_mark)
    amount = cash if kind == "CASH" else _sum_known((marks, cash, claims))
    return {"key": f"{portfolio}:{key}", "kind": kind, "portfolio_id": portfolio,
            "position_key": key if kind != "CASH" else None, "reference": reference, "name": name,
            "mark_before": old_mark, "mark_after": new_mark, "mtm_change": marks,
            "cash_change": cash, "claims_change": claims, "pnl": amount,
            "status": "COMPLETE" if amount is not None else "PARTIAL"}


class _Close:
    def __init__(self, run):
        self.snapshot = json_dict(run.result_json)
        self.context = json_dict(run.context_json)
        self.day = run.as_of_date
        self.currency = self.snapshot.get("currency")
        self.totals = self.snapshot.get("totals") or {}
        self.pockets = {p["id"]: p["name"] for p in _rows(self.snapshot, "portfolios")}
        self.pocket_nav = {p["portfolio_id"]: number(p.get("nav")) for p in _rows(self.snapshot, "portfolio_statuses")}
        self.positions_known = isinstance(self.snapshot.get("positions"), list)
        self.cash_known = isinstance(self.snapshot.get("cash"), list)
        self.positions = {(p["portfolio_id"], p["position_key"]): p for p in _rows(self.snapshot, "positions")}
        self.cash = {(r["portfolio_id"], r["currency"]): r for r in _rows(self.snapshot, "cash")}
        self.claims = defaultdict(list)
        self.labels = dict(self.positions)
        self.unknown_claims = set()
        for (pid, currency), cash in self.cash.items():
            if not isinstance(cash.get("obligations"), list):
                self.unknown_claims.add(pid)
                continue
            for claim in cash["obligations"]:
                key = claim.get("position_key")
                if key is None or claim.get("included_in_mtm") not in (True, False):
                    self.unknown_claims.add(pid)
                    continue
                self.labels.setdefault((pid, key), claim)
                if not claim["included_in_mtm"]:
                    self.claims[pid, key].append(self.convert(number(claim.get("amount")), currency))
        self.ledger_known = isinstance(self.context.get("cash"), list)
        self.linked_cash = defaultdict(float)
        self.treasury = defaultdict(float)
        self.transfers = defaultdict(float)
        self.bad_transfers = set()
        self._get_ledger()

    def convert(self, value, currency):
        if value is None:
            return None
        if value == 0 or currency == self.currency:
            return value
        quote = (self.snapshot.get("fx") or {}).get(currency) or {}
        rate = number(quote.get("rate"))
        return value * rate if rate is not None and rate > 0 and quote.get("qualified") is True else None

    def mark(self, key):
        if not self.positions_known:
            return None
        row = self.positions.get(key)
        return number(row.get("mtm")) if row is not None else 0.0

    def claims_for(self, key):
        if not self.cash_known or key[0] in self.unknown_claims:
            return None
        return _sum_known(self.claims[key])

    def balance_reporting(self, cash, currency):
        value = number(cash.get("balance_reporting"))
        return value if value is not None else self.convert(number(cash.get("balance")), currency)

    def _account_nav(self, cash, currency):
        value = number(cash.get("nav_amount"))
        if value is not None:
            return value
        obligations = cash.get("obligations")
        if not isinstance(obligations, list) or any(row.get("included_in_mtm") not in (True, False) for row in obligations):
            return None
        outstanding = [self.convert(number(row.get("amount")), currency)
                       for row in obligations if not row["included_in_mtm"]]
        return _sum_known([self.balance_reporting(cash, currency), *outstanding])

    def nav_for(self, pid):
        if pid in self.pocket_nav:
            return self.pocket_nav[pid]
        if not self.positions_known or not self.cash_known:
            return None
        if pid not in self.pockets and not any(p == pid for p, _ in self.positions.keys() | self.cash.keys()):
            return 0.0 if isinstance(self.snapshot.get("portfolios"), list) else None
        marks = [number(pos.get("mtm")) for (p, _), pos in self.positions.items() if p == pid]
        balances = [self._account_nav(row, ccy) for (p, ccy), row in self.cash.items() if p == pid]
        return _sum_known([*marks, *balances])

    def _get_ledger(self):
        trades = {row["id"]: row for row in _rows(self.context, "equity_trades")}
        transfers = defaultdict(list)
        explicit_principal = defaultdict(float)
        for row in _rows(self.context, "cash"):
            pid, currency, kind = row.get("portfolio_id"), row.get("currency"), row.get("kind")
            amount = number(row.get("amount"))
            if pid is None or not currency or amount is None:
                continue
            if kind == "TRANSFER":
                transfers[row.get("transfer_key")].append(row)
                continue
            if kind in INVESTOR_FLOW_KINDS:
                continue
            did = row.get("deal_id")
            trade = trades.get(row.get("equity_trade_id"))
            if did is not None and row.get("equity_trade_id") is None:
                key = f"deal:{did}"
                self.linked_cash[pid, currency, key] += amount
                if kind == "SETTLEMENT":
                    explicit_principal[did] += amount
                self.labels.setdefault((pid, key), {})
            elif trade and did is None and trade.get("currency") == currency and trade.get("portfolio_id") == pid:
                key = f"equity:{trade['ticker'].upper()}"
                self.linked_cash[pid, currency, key] += amount
                self.labels.setdefault((pid, key), {"name": trade.get("instrument_name"), "reference": trade["ticker"]})
            elif kind in {"FEE", "OTHER"} and did is None and row.get("equity_trade_id") is None:
                self.treasury[pid, currency] += amount
        for key, legs in transfers.items():
            if (not key or len(legs) != 2 or len({leg["currency"] for leg in legs}) != 1
                    or len({leg["effective_date"] for leg in legs}) != 1
                    or len({leg["portfolio_id"] for leg in legs}) != 2
                    or abs(fsum(leg["amount"] for leg in legs)) > _TOLERANCE):
                self.bad_transfers.update(leg["portfolio_id"] for leg in legs)
                continue
            for leg in legs:
                self.transfers[leg["portfolio_id"], leg["currency"]] += leg["amount"]
        self._trading_principal(explicit_principal)

    def _trading_principal(self, explicit_principal):
        proofs = {}
        for execution in _rows(self.context, "settlements"):
            settled = execution.get("settled_at")
            settlement_day = dated(settled[:10]) if isinstance(settled, str) else None
            if execution.get("settlement_status") == "SETTLED" and settlement_day and settlement_day <= self.day:
                proofs.setdefault(execution.get("deal_id"), settlement_day)
        deals = {row["id"]: row for row in _rows(self.context, "deals")}
        for allocation in _rows(self.context, "allocations"):
            did, pid = allocation.get("deal_id"), allocation.get("portfolio_id")
            proof_day = proofs.get(did)
            effective = dated(allocation.get("effective_date"))
            deal = deals.get(did)
            if not deal or not proof_day or not effective or proof_day < effective:
                continue
            nominal, price = number(deal.get("nominal")), number(deal.get("price_traded"))
            if nominal is None or price is None:
                continue
            try:
                principal = -position_sign(SimpleNamespace(sens=deal.get("sens"), reference=str(did))) * nominal * price / 100
            except ValueError:
                continue
            self.linked_cash[pid, deal.get("devise") or self.currency, f"deal:{did}"] += principal - explicit_principal[did]


class _Attribution:
    def __init__(self, current, previous):
        self.new = current
        self.old = previous
        self.diagnostics = []
        self.external = defaultdict(list)
        self.transfer = defaultdict(list)
        self.lines = defaultdict(list)

    def warn(self, code, message, pid=None, key=None):
        self.diagnostics.append({"code": code, "message": message, "portfolio_id": pid, "position_key": key})

    def _external(self):
        flows = self.new.snapshot.get("investor_flows")
        if not isinstance(flows, list):
            return {}, False
        operations = defaultdict(list)
        known = []
        old_ids = {row.get("id") for row in _rows(self.old.snapshot, "investor_flows")}
        for flow in flows:
            pid, currency = flow.get("portfolio_id"), flow.get("currency")
            day, amount, fx = dated(flow.get("date")), number(flow.get("amount")), number(flow.get("pnl_fx"))
            if (day is not None and day <= self.old.day) or (day is None and flow.get("pnl_fx") is None):
                continue
            if None in (pid, currency, day, amount, fx):
                self.warn("INVESTOR_FLOW_UNKNOWN", "Change ou rattachement du flux investisseur manquant dans l’archive.", pid)
                known.append(None)
                continue
            used = amount * fx
            known.append(used)
            self.external[pid].append(used)
            if flow.get("id") is not None and flow["id"] not in old_ids:
                closing = self.new.convert(amount, currency)
                operations[pid, currency].append(_delta(closing, used))
        frozen = number(self.new.totals.get("pnl_external_flows"))
        observed = _sum_known(known)
        return operations, frozen is not None and observed is not None and _zero(frozen - observed) == 0

    def _positions(self):
        ledger_available = self.old.ledger_known and self.new.ledger_known
        currencies = defaultdict(set)
        for pid, ccy, key in self.old.linked_cash.keys() | self.new.linked_cash.keys():
            currencies[pid, key].add(ccy)
        marks = (self.new.positions.keys() | self.old.positions.keys() | self.new.claims.keys() |
                 self.old.claims.keys() | currencies.keys())
        for pid, key in sorted(marks):
            ref = self.new.labels.get((pid, key)) or self.old.labels.get((pid, key)) or {}
            kind = "EQUITY" if key.startswith("equity:") else "DEAL"
            reference = ref.get("reference") or key.partition(":")[2]
            name = ref.get("name") or reference
            delta_cash = _sum_known(self.new.convert(self.new.linked_cash[pid, ccy, key] - self.old.linked_cash[pid, ccy, key], ccy)
                                    for ccy in currencies[pid, key]) if ledger_available else None
            claims = _delta(self.new.claims_for((pid, key)), self.old.claims_for((pid, key)))
            row = _line(kind, pid, key, reference, name, self.old.mark((pid, key)), self.new.mark((pid, key)), delta_cash, claims)
            if row["status"] == "PARTIAL":
                self.warn("POSITION_COMPONENT_UNKNOWN", "Au moins une composante de la ligne manque dans les arrêtés.", pid, key)
            self.lines[pid].append(row)

    def _treasury(self, investor_carry):
        ledger_available = self.old.ledger_known and self.new.ledger_known
        accounts = self.old.cash.keys() | self.new.cash.keys() | investor_carry.keys() | self.old.transfers.keys() | self.new.transfers.keys()
        for pid, ccy in sorted(accounts):
            last_balance = self.old.cash.get((pid, ccy))
            if last_balance is None:
                translation = 0.0 if self.old.cash_known else None
            else:
                translation = _delta(self.new.convert(number(last_balance.get("balance")), ccy),
                                     self.old.balance_reporting(last_balance, ccy))
            ops = self.new.convert(self.new.treasury[pid, ccy] - self.old.treasury[pid, ccy], ccy)
            carry = _sum_known(investor_carry.get((pid, ccy), []))
            self.transfer[pid].append(self.new.convert(self.new.transfers[pid, ccy] - self.old.transfers[pid, ccy], ccy))
            cash = _sum_known((translation, ops, carry)) if ledger_available else None
            if cash is not None and abs(cash) <= _TOLERANCE:
                continue
            if cash is None:
                self.warn("TREASURY_COMPONENT_UNKNOWN", "Mouvement ou change de trésorerie incomplet dans les arrêtés.", pid)
            self.lines[pid].append(_line("CASH", pid, f"cash:{ccy}", ccy, f"Trésorerie {ccy}", None, None, cash, None))

    def calculate(self):
        if not all(close.positions_known and close.cash_known and close.ledger_known and close.pockets
                   for close in (self.old, self.new)):
            self.warn("ARCHIVE_DETAIL_INCOMPLETE", "Le détail des positions ou de la trésorerie est incomplet dans les arrêtés.")
        for pid in sorted(self.new.unknown_claims | self.old.unknown_claims):
            self.warn("CLAIMS_DETAIL_INCOMPLETE", "Des engagements de trésorerie ne sont pas rattachés dans les arrêtés.", pid)
        investor_carry, external_complete = self._external()
        if not external_complete:
            self.warn("INVESTOR_FLOWS_UNRECONCILED", "Les flux investisseur ventilés ne rapprochent pas le total publié.")
        for pid in sorted(self.new.bad_transfers | self.old.bad_transfers):
            self.warn("TRANSFER_UNMATCHED", "Un transfert n’a pas deux jambes concordantes dans les arrêtés.", pid)
        self._positions()
        self._treasury(investor_carry)
        portfolios = []
        reported = number(self.new.totals.get("pnl"))
        portfolio_names = {**self.old.pockets, **self.new.pockets}
        for pid in sorted(portfolio_names.keys() | self.lines.keys() | self.transfer.keys() | self.external.keys()):
            before, after = self.old.nav_for(pid), self.new.nav_for(pid)
            external = _sum_known(self.external[pid]) if external_complete else None
            internal = _sum_known(self.transfer[pid]) if (self.old.ledger_known and self.new.ledger_known and
                       pid not in self.new.bad_transfers and pid not in self.old.bad_transfers) else None
            total = _sum_known((_delta(after, before), -external if external is not None else None,
                               -internal if internal is not None else None))
            rows = self.lines[pid]
            known = [row["pnl"] for row in rows if row["pnl"] is not None]
            attributed = fsum(known) if known or not rows else None
            residual = _zero(total - (attributed or 0)) if total is not None else None
            if residual:
                self.warn("PORTFOLIO_RESIDUAL", "Une part du P&L ne peut pas être rattachée aux lignes archivées.", pid)
            status = "COMPLETE" if total is not None and residual == 0 and all(r["status"] == "COMPLETE" for r in rows) else "PARTIAL"
            portfolios.append({"portfolio_id": pid, "name": portfolio_names.get(pid, f"Portefeuille {pid}"),
                               "status": status, "nav_before": before, "nav_after": after, "pnl": total,
                               "attributed_pnl": attributed, "residual": residual, "external_flows": external,
                               "internal_transfers": internal, "lines": rows})
        lines = [row for portfolio in portfolios for row in portfolio["lines"]]
        known = [row["pnl"] for row in lines if row["pnl"] is not None]
        attributed = fsum(known) if known or not lines else None
        residual = _zero(reported - (attributed or 0)) if reported is not None else None
        internal = _sum_known(p["internal_transfers"] for p in portfolios)
        total_pockets = _sum_known(p["pnl"] for p in portfolios)
        if (total_pockets is None or reported is None or _zero(total_pockets - reported) != 0):
            self.warn("PORTFOLIO_TOTAL_UNRECONCILED", "Les totaux des portefeuilles ne rapprochent pas le P&L publié.")
        if internal is not None and _zero(internal) != 0:
            self.warn("TRANSFERS_NOT_NEUTRAL", "Les transferts archivés ne se neutralisent pas dans le fonds.")
        if residual:
            self.warn("FUND_RESIDUAL", "Écart entre le P&L publié et les contributions rattachées.")
        status = "COMPLETE" if residual == 0 and not self.diagnostics else "PARTIAL"
        return {"status": status, "totals": {"pnl": reported, "attributed_pnl": attributed, "residual": residual,
                "external_flows": number(self.new.totals.get("pnl_external_flows")), "internal_transfers": internal},
                "lines": lines, "portfolios": portfolios, "diagnostics": self.diagnostics}


def pnl_attribution(session: Session, publication: FundPublication, run: FundRun):
    current = _Close(run)
    previous_id = current.totals.get("pnl_previous_run_id")
    # Early snapshots also captured this ID in their manifest. No date-based rebasing is performed.
    previous_id = previous_id if previous_id is not None else current.context.get("previous_run_id")
    previous_run = session.get(FundRun, previous_id) if previous_id is not None else None
    previous_publication = None
    if (previous_run is not None and previous_run.fund_id == publication.fund_id
            and previous_run.portfolio_id is None and previous_run.mode == "close" and previous_run.status == "COMPLETE"
            and previous_run.as_of_date < run.as_of_date
            and current.totals.get("pnl_from") in (None, previous_run.as_of_date.isoformat())):
        previous_publication = session.exec(select(FundPublication).where(
            FundPublication.run_id == previous_run.id, FundPublication.fund_id == publication.fund_id,
            FundPublication.as_of_date == previous_run.as_of_date,
        )).first()
    previous = _Close(previous_run) if previous_publication is not None else None
    context = {"fund_id": publication.fund_id, "publication_id": publication.id, "run_id": run.id,
               "version": publication.version, "as_of": run.as_of_date.isoformat(), "currency": current.currency,
               "nav": number(current.totals.get("nav")), "previous_run_id": previous_id,
               "previous_publication_id": previous_publication.id if previous_publication else None,
               "previous_version": previous_publication.version if previous_publication else None,
               "previous_as_of": previous.day.isoformat() if previous else current.totals.get("pnl_from"),
               "previous_nav": number(previous.totals.get("nav")) if previous else None}
    reported = number(current.totals.get("pnl"))
    if (not current.currency or previous is None or previous.currency != current.currency or reported is None
            or context["nav"] is None or context["previous_nav"] is None):
        return {"context": context, "status": "UNAVAILABLE",
                "totals": {"pnl": reported, "attributed_pnl": None, "residual": None,
                           "external_flows": number(current.totals.get("pnl_external_flows")), "internal_transfers": None},
                "lines": [], "portfolios": [], "diagnostics": [{"code": "PNL_COMPARISON_UNAVAILABLE",
                "message": "Le P&L publié ou son comparatif figé n’est pas disponible pour cet arrêté.",
                "portfolio_id": None, "position_key": None}]}
    return {"context": context, **_Attribution(current, previous).calculate()}
