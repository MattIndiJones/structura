"""Read terminal proceeds omitted by the old post-due-date deal projection."""
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
import math

from sqlmodel import Session, select

from ..core.lifecycle_controls import official_input_hash, terminal_cash_fraction
from ..core.risk_lifecycle import TERMINAL_EVENT_STATUSES
from ..core.workflow import DataCategory, FixingStatus, LifecycleStatus
from ..db.models import Deal, DealEvent, LifecycleProposal
from .fund_marks import dated, json_dict, number


@dataclass(frozen=True)
class RecoveredTerminalSettlement:
    fraction: float
    due_date: date
    proposal_id: int
    event_id: int
    input_hash: str
    coupon_cash_flows: list[dict] | None = None


def terminal_event_matches_contract(deal: Deal, event: DealEvent) -> bool:
    """Qualify the observation day even when a legacy amount is already projected."""
    if event.status == "callé":
        return True
    observation = dated(event.event_date)
    return (event.status in {"final", "ki"} and event.parent_event_id is None
            and observation is not None and observation == dated(deal.maturity_date))


def _dated_coupons(result: dict) -> list[dict] | None:
    rows = result.get("coupon_cash_flows")
    if not isinstance(rows, list):
        return None
    coupons = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        payment_date = dated(row.get("payment_date"))
        fraction = number(row.get("fraction"))
        if payment_date is None or fraction is None:
            return None
        coupons.append({"payment_date": payment_date.isoformat(), "fraction": fraction})
    return coupons


def recover_terminal_settlements(
    session: Session, deals: Iterable[Deal], events: Iterable[DealEvent] | None = None,
    *, include_projected: bool = False,
) -> dict[int, RecoveredTerminalSettlement]:
    """Use the applied payoff frozen for the terminal event, without rewriting it."""
    eligible = {deal.id: deal for deal in deals if include_projected or deal.settlement_amount is None}
    if not eligible:
        return {}
    if events is None:
        events = session.exec(select(DealEvent).where(DealEvent.deal_id.in_(eligible)).order_by(DealEvent.id)).all()
    grouped = defaultdict(list)
    for event in events:
        if event.deal_id in eligible:
            grouped[event.deal_id].append(event)
    triggers = {}
    for deal_id, rows in grouped.items():
        terminal = [event for event in rows if event.status in TERMINAL_EVENT_STATUSES]
        if len(terminal) == 1 and terminal[0].fixing_status == FixingStatus.APPLIED.value:
            triggers[terminal[0].id] = terminal[0]
    if not triggers:
        return {}

    proposals = defaultdict(list)
    for proposal in session.exec(select(LifecycleProposal).where(
        LifecycleProposal.event_id.in_(triggers), LifecycleProposal.status == LifecycleStatus.APPLIED.value,
    )):
        proposals[proposal.event_id].append(proposal)

    recovered = {}
    for event_id, candidates in proposals.items():
        if len(candidates) != 1:
            continue
        proposal = candidates[0]
        trigger = triggers[event_id]
        deal = eligible[trigger.deal_id]
        result = json_dict(proposal.official_result_json)
        if (proposal.deal_id != deal.id or not proposal.applied_at or not proposal.official_input_hash
                or proposal.proposed_outcome != trigger.status or result.get("outcome") != trigger.status
                or result.get("event_id") != event_id or result.get("event_date") != trigger.event_date
                or result.get("input_kind") != "VALIDATED_EVENT_FIXINGS"
                or deal.resolution_outcome not in (None, trigger.status)):
            continue
        fraction = terminal_cash_fraction(trigger.status, result)
        observation = dated(trigger.event_date)
        projected_due = dated(deal.settlement_date)
        official_due = dated(result.get("settlement_date")) if trigger.status == "callé" else dated(deal.payment_date)
        if (fraction is None or observation is None or official_due is None or official_due < observation
                or (deal.settlement_date and projected_due != official_due)):
            continue
        if not terminal_event_matches_contract(deal, trigger):
            continue
        if deal.settlement_amount is not None and not math.isclose(
                deal.settlement_amount, fraction, rel_tol=0.0, abs_tol=1e-8):
            continue

        consumed = [event for event in grouped[deal.id] if event.t_years <= trigger.t_years + 1e-6]
        if any(event.fixing_status != FixingStatus.APPLIED.value or event.data_category != DataCategory.FIXING_OFFICIAL.value
               or event.current_fixing_version_id is None for event in consumed):
            continue
        # Application changes VALIDATED to APPLIED after freezing the input hash.
        authorized = [event.model_copy(update={"fixing_status": FixingStatus.VALIDATED.value}) for event in consumed]
        try:
            matches = official_input_hash(deal, authorized) == proposal.official_input_hash
        except (ValueError, TypeError, AttributeError):
            matches = False
        if matches:
            recovered[deal.id] = RecoveredTerminalSettlement(
                fraction, official_due, proposal.id, event_id, proposal.official_input_hash, _dated_coupons(result),
            )
    return recovered
