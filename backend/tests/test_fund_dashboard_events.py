"""The dated dashboard reads immutable fund evidence for lifecycle events."""

from datetime import date, datetime
import json
from types import SimpleNamespace

import pytest
from sqlmodel import SQLModel, Session, create_engine

from backend.app.db import trading_models  # noqa: F401 - register related SQLModel tables
from backend.app.db.fund_models import Fund, FundPublication, FundRun
from backend.app.db.models import Deal, DealEvent
from backend.app.services.fund_dashboard_events import fund_dashboard_events
from backend.tests.integrity_fixtures import ensure_users


@pytest.fixture
def book():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        ensure_users(session, SimpleNamespace(id=1, entity_id=1))
        session.add(Fund(id=1, owner_id=1, entity_id=1, currency="EUR", name="Pilote",
                         timezone="Europe/Paris", cutoff_time="17:30"))
        session.flush()
        yield session
    engine.dispose()


def _publish(session, day, *, events, positions=(), allocations=(), deals=(), published_at=None):
    as_of = date.fromisoformat(day)
    run = FundRun(fund_id=1, as_of_date=as_of, scope_key=f"{day}:fund:close", context_hash=day,
                  created_by=1, mode="close", status="COMPLETE", context_json=json.dumps({
                      "events": events, "allocations": allocations, "deals": deals,
                  }), result_json=json.dumps({"positions": positions}))
    session.add(run)
    session.flush()
    publication = FundPublication(fund_id=1, run_id=run.id, as_of_date=as_of, version=1, published_by=1,
                                  published_at=datetime.fromisoformat(published_at or day + "T19:00:00"))
    session.add(publication)
    session.flush()
    return publication


def _event(identifier, day, *, applied_at="2026-03-05T17:00:00+00:00", **fields):
    return {"deal_id": identifier, "id": identifier + 100, "fixing_status": "APPLIED", "status": "callé",
            "event_date": day, "applied_at": applied_at, "t_years": 0.5, **fields}


def _position(identifier, next_fixing=None):
    return {"deal_id": identifier, "portfolio_id": 1, "reference": f"BOOKED-{identifier}",
            "next_fixing": next_fixing, "currency": "EUR"}


def _allocation(identifier, date_="2026-03-01"):
    return {"deal_id": identifier, "portfolio_id": 1, "effective_date": date_}


def test_actual_autocall_needs_governed_facts_as_published(book):
    event = _event(1, "2026-03-04", applied_at="2026-03-06T20:00:00+00:00")
    qualified = [event, _event(2, "2026-03-05", status="ki"), _event(3, "2026-03-03"),
                 _event(4, "2026-03-12"), _event(5, "2026-03-04", applied_at=None)]
    allocations = [_allocation(1), _allocation(2), _allocation(3, "2026-03-05"), _allocation(4), _allocation(5),
                   _allocation(99)]
    projected_deals = [{"id": 1, "settlement_date": "2026-03-12", "settlement_amount": 1.04,
                        "nominal": 100, "sens": "vente", "devise": "EUR"}]
    pending = _publish(book, "2026-03-04", events=[{**event, "fixing_status": "VALIDATED"}],
                       positions=[_position(1)], allocations=allocations)
    early = _publish(book, "2026-03-06", events=qualified, allocations=allocations, deals=projected_deals)
    first = _publish(book, "2026-03-09", events=qualified, allocations=allocations, deals=projected_deals)
    later = _publish(book, "2026-03-10", events=qualified, allocations=allocations)
    book.add(Deal(id=99, user_id=1, entity_id=1, reference="LIVE-ONLY", trade_date="2026-03-02"))
    book.add(DealEvent(deal_id=99, status="callé", fixing_status="APPLIED", event_date="2026-03-05",
                       applied_at=datetime(2026, 3, 5, 17)))
    book.flush()

    start, end = date(2026, 3, 1), date(2026, 3, 10)
    assert fund_dashboard_events(book, [pending, early], start, end) == []
    assert fund_dashboard_events(book, [pending, early, first, later], start, end) == [{
        "deal_id": 1, "reference": "BOOKED-1", "portfolio_id": 1, "event_id": 101,
        "observation_date": "2026-03-04", "payment_date": "2026-03-12", "activity": "AUTOCALL",
        "status": "CONFIRMED", "amount": 104.0, "currency": "EUR", "run_id": first.run_id,
        "publication_id": first.id, "publication_date": "2026-03-09",
    }]
    assert fund_dashboard_events(book, [pending, early, first, later], date(2026, 3, 5), end) == []


def test_forward_observations_use_only_the_latest_official_snapshot(book):
    earlier = _publish(book, "2026-03-09", events=[], positions=[_position(9, "2026-03-17")])
    latest = _publish(book, "2026-03-10", events=[
        _event(1, "2026-03-04"), _event(2, "2026-04-07", status="futur", fixing_status="EXPECTED"),
        _event(2, "2026-04-07", id=150, status="futur", parent_event_id=102),
    ], positions=[_position(1, "2026-03-20"), _position(2, "2026-04-07"),
                  _position(3, "2026-04-08"), _position(4, "2026-03-10")], allocations=[_allocation(1)])
    start, end = date(2026, 3, 6), date(2026, 3, 10)
    assert fund_dashboard_events(book, [], start, end) == []
    assert fund_dashboard_events(book, [earlier, latest], start, end) == [{
        "deal_id": 2, "reference": "BOOKED-2", "portfolio_id": 1, "event_id": 102,
        "observation_date": "2026-04-07", "payment_date": None, "activity": "OBSERVATION",
        "status": "SCHEDULED", "amount": None, "currency": "EUR", "run_id": latest.run_id,
        "publication_id": latest.id, "publication_date": "2026-03-10",
    }]
