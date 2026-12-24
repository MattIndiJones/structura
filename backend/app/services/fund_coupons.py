"""Dated contractual coupon evidence and its explicit cash applications."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from math import fsum

from sqlmodel import Session, select

from ..core.valuation_runs import current_fixings_match
from ..db.fund_models import FundCashMovement, FundCouponApplication, FundDealAllocation
from ..db.models import Deal, ValuationRun, position_sign
from .fund_marks import dated, json_dict, number
from .fund_terminal import recover_terminal_settlements


AMOUNT_TOLERANCE = 0.000001


@dataclass(frozen=True)
class CouponFlow:
    due_date: date
    amount: float
    included_in_mark: bool
    pv_in_mark: float | None


def coupon_flows(payload: dict, effective_date: date, signed_nominal: float) -> list[CouponFlow]:
    """Aggregate cash paid at the same contractual maturity within one deal."""
    grouped = defaultdict(list)
    for field, included in (("settled_cash_flows", False), ("unsettled_cash_flows", True)):
        for flow in payload.get(field) or ():
            if not isinstance(flow, dict):
                continue
            due_date = dated(flow.get("payment_date"))
            fraction = number(flow.get("cf"))
            if due_date is not None and due_date >= effective_date and fraction:
                grouped[due_date].append((fraction * signed_nominal, included, number(flow.get("pv"))))
    result = []
    for due_date, rows in sorted(grouped.items()):
        amount = fsum(value for value, _, _ in rows)
        if abs(amount) <= AMOUNT_TOLERANCE:
            continue
        included = [pv for _, is_included, pv in rows if is_included]
        # A given payment day is either in or out of a single valuation's MtM.
        pv = fsum(included) * signed_nominal if len(included) == len(rows) and None not in included else None
        result.append(CouponFlow(due_date, amount, bool(included), pv))
    return result


def terminal_coupon_payload(cash_flows: list[dict]) -> dict:
    return {"settled_cash_flows": [
        {"payment_date": flow["payment_date"], "cf": flow["fraction"]} for flow in cash_flows
    ]}


def archived_coupon_payloads(session: Session, deals: list[Deal], as_of: date) -> dict[int, dict]:
    """Use the latest applicable MtM on the booked terms, without a market refresh."""
    versions = {deal.id: deal.contract_version for deal in deals}
    if not versions:
        return {}
    accepted = {}
    for run in session.exec(select(ValuationRun).where(
        ValuationRun.deal_id.in_(versions), ValuationRun.run_type == "MTM",
    ).order_by(ValuationRun.created_at.desc(), ValuationRun.id.desc())):
        if run.contract_version != versions[run.deal_id]:
            continue
        payload = json_dict(run.result_json)
        day = dated(payload.get("valuation_date"))
        if (day is None or day > as_of or day <= accepted.get(run.deal_id, (date.min, {}))[0]
                or payload.get("settlement_pending") or "settled_cash_flows" not in payload):
            continue
        if current_fixings_match(session, run):
            accepted[run.deal_id] = (day, {**payload, "coupon_valuation_id": run.id})
    return {deal_id: payload for deal_id, (_, payload) in accepted.items()}


def coupon_applications(session: Session, fund_id: int, as_of: date,
                        portfolio_ids: set[int] | None = None):
    query = select(FundCouponApplication, FundCashMovement).join(
        FundCashMovement, FundCashMovement.id == FundCouponApplication.receipt_id,
    ).where(FundCouponApplication.fund_id == fund_id, FundCashMovement.effective_date <= as_of)
    if portfolio_ids is not None:
        query = query.where(FundCashMovement.portfolio_id.in_(portfolio_ids))
    return session.exec(query.order_by(FundCouponApplication.id)).all()


def coupon_schedule(session: Session, fund_id: int, as_of: date, deal_id: int | None = None) -> list[dict]:
    query = select(FundDealAllocation, Deal).join(Deal, FundDealAllocation.deal_id == Deal.id).where(
        FundDealAllocation.fund_id == fund_id, FundDealAllocation.effective_date <= as_of,
    )
    if deal_id is not None:
        query = query.where(Deal.id == deal_id)
    pairs = session.exec(query.order_by(FundDealAllocation.portfolio_id, Deal.reference, Deal.id)).all()
    deals = [deal for _, deal in pairs]
    terminal = recover_terminal_settlements(session, deals, include_projected=True)
    archived = archived_coupon_payloads(session, [
        deal for deal in deals if deal.id not in terminal or terminal[deal.id].coupon_cash_flows is None
    ], as_of)
    applications = defaultdict(list)
    for application, receipt in coupon_applications(session, fund_id, as_of):
        applications[receipt.portfolio_id, receipt.deal_id, application.due_date].append(application.amount)
    result = []
    for allocation, deal in pairs:
        try:
            signed_nominal = position_sign(deal) * deal.nominal
        except ValueError:
            continue
        evidence = terminal.get(deal.id)
        if evidence is not None and evidence.coupon_cash_flows is not None:
            history = terminal_coupon_payload(evidence.coupon_cash_flows)
            source = {"lifecycle_proposal_id": evidence.proposal_id, "official_input_hash": evidence.input_hash}
        else:
            history = archived.get(deal.id, {})
            source = {"valuation_run_id": history.get("coupon_valuation_id")}
        for flow in coupon_flows(history, allocation.effective_date, signed_nominal):
            received = fsum(applications[allocation.portfolio_id, deal.id, flow.due_date])
            remaining = flow.amount - received
            result.append({
                "portfolio_id": allocation.portfolio_id, "deal_id": deal.id, "reference": deal.reference,
                "currency": deal.devise, "due_date": flow.due_date.isoformat(), "amount_due": flow.amount,
                "amount_received": received,
                "amount_remaining": remaining if abs(remaining) > AMOUNT_TOLERANCE else 0.0,
                "evidence": {**source, "contract_version": deal.contract_version},
            })
    return result
