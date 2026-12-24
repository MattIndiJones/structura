"""Autocalls and upcoming observations evidenced by published fund snapshots."""

from datetime import date, datetime, timedelta

from sqlmodel import Session, select

from ..db.fund_models import FundPublication, FundRun
from .fund_marks import dated, json_dict, number, utc


def _remember_references(snapshot: dict, references: dict[int, str]) -> None:
    for row in snapshot.get("positions", ()):
        if row.get("deal_id") and row.get("reference"):
            references[row["deal_id"]] = row["reference"]
    for cash in snapshot.get("cash", ()):
        for obligation in cash.get("obligations", ()):
            prefix, _, deal_id = (obligation.get("position_key") or "").partition(":")
            if prefix == "deal" and deal_id.isdecimal() and obligation.get("reference"):
                references[int(deal_id)] = obligation["reference"]
    for group in snapshot.get("concentrations", ()):
        for row in group.get("contributors", ()):
            if row.get("deal_id") and row.get("reference"):
                references[row["deal_id"]] = row["reference"]


def _applied_at(value: str | None) -> datetime | None:
    try:
        return utc(datetime.fromisoformat(value)) if value else None
    except (TypeError, ValueError):
        return None


def _publication_evidence(publication: FundPublication) -> dict:
    return {"run_id": publication.run_id, "publication_id": publication.id,
            "publication_date": publication.as_of_date.isoformat()}


def _amount(deal: dict) -> float | None:
    fraction = number(deal.get("settlement_amount"))
    nominal = number(deal.get("nominal"))
    # Booking direction is from the bank's side. The displayed contractual
    # amount is signed for the fund and may be absent from older archives.
    sign = {"vente": 1, "achat": -1}.get(deal.get("sens"))
    if fraction is None or nominal is None or sign is None:
        return None
    return number(fraction * nominal * sign)


def fund_dashboard_events(
    session: Session, latest: list[FundPublication], start: date, end: date,
) -> list[dict]:
    if not latest:
        return []
    archives = session.exec(select(FundPublication, FundRun.result_json, FundRun.context_json).join(
        FundRun, FundRun.id == FundPublication.run_id,
    ).where(FundPublication.id.in_([publication.id for publication in latest])).order_by(
        FundPublication.as_of_date,
    ).execution_options(yield_per=4))
    references: dict[int, str] = {}
    confirmed: set[tuple[int, int]] = set()
    activity = []
    for publication, result_json, context_json in archives:
        snapshot, manifest = json_dict(result_json), json_dict(context_json)
        _remember_references(snapshot, references)
        allocations = {row["deal_id"]: row for row in manifest.get("allocations", ())}
        deals = {row["id"]: row for row in manifest.get("deals", ())}
        for event in manifest.get("events", ()):
            if event.get("fixing_status") != "APPLIED" or event.get("status") != "callé":
                continue
            deal_id, event_id = event.get("deal_id"), event.get("id")
            allocation = allocations.get(deal_id)
            observation = dated(event.get("event_date"))
            applied = _applied_at(event.get("applied_at"))
            if not (event_id and allocation and observation and applied):
                continue
            effective = dated(allocation.get("effective_date"))
            if (effective is None or not effective <= observation <= publication.as_of_date
                    or applied > utc(publication.published_at) or (deal_id, event_id) in confirmed):
                continue
            confirmed.add((deal_id, event_id))
            if start <= observation <= end:
                deal = deals.get(deal_id, {})
                payment = dated(deal.get("settlement_date"))
                activity.append({
                    "deal_id": deal_id, "reference": references.get(deal_id, f"Deal {deal_id}"),
                    "portfolio_id": allocation["portfolio_id"], "event_id": event_id,
                    "observation_date": observation.isoformat(), "payment_date": payment.isoformat() if payment else None,
                    "activity": "AUTOCALL", "status": "CONFIRMED", "amount": _amount(deal),
                    "currency": deal.get("devise"), **_publication_evidence(publication),
                })

    observation_ids: dict[tuple[int, str], list[int]] = {}
    for event in manifest.get("events", ()):
        if event.get("parent_event_id") is None and (number(event.get("t_years")) or 0) > 0 and event.get("id"):
            observation_ids.setdefault((event["deal_id"], event["event_date"]), []).append(event["id"])
    recalled_deals = {deal_id for deal_id, _ in confirmed}
    horizon = publication.as_of_date + timedelta(days=28)
    for row in snapshot.get("positions", ()):
        deal_id = row.get("deal_id")
        observation = dated(row.get("next_fixing"))
        if not (deal_id and observation and publication.as_of_date < observation <= horizon) or deal_id in recalled_deals:
            continue
        event_ids = observation_ids.get((deal_id, observation.isoformat()), [])
        activity.append({
            "deal_id": deal_id, "reference": references.get(deal_id, f"Deal {deal_id}"),
            "portfolio_id": row["portfolio_id"], "event_id": event_ids[0] if len(event_ids) == 1 else None,
            "observation_date": observation.isoformat(), "payment_date": None,
            "activity": "OBSERVATION", "status": "SCHEDULED", "amount": None,
            "currency": row.get("currency"), **_publication_evidence(publication),
        })
    return sorted(activity, key=lambda row: (row["observation_date"], row["activity"], row["deal_id"]))
