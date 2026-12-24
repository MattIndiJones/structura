"""Closing calendar projects only completed results in the selected fund scope."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, Session, create_engine

from backend.app.api.auth import _make_token
from backend.app.api.fund_closing_calendar import router
from backend.app.db.database import get_session
from backend.app.db.fund_models import Fund, FundPortfolioLink, FundPublication, FundRun
from backend.app.db.models import Entity, Portfolio, User


FEB = date(2026, 2, 20)
MAR = date(2026, 3, 5)
APR = date(2026, 4, 1)


@pytest.fixture
def desk(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'closing-calendar.db').as_posix()}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        firms = [Entity(name="Pilot"), Entity(name="Outside")]
        session.add_all(firms)
        session.flush()
        users = [User(username=f"calendar-owner-{i}", email=f"calendar-{i}@example.test", password_hash="recipe",
                      role="organization_admin", entity_id=firm.id)
                 for i, firm in enumerate(firms)]
        session.add_all(users)
        session.flush()
        owner, outside = users
        fund = Fund(name="Pilot", entity_id=owner.entity_id, owner_id=owner.id,
                    currency="EUR", timezone="Europe/Paris", cutoff_time="17:30")
        pockets = [Portfolio(name=name, user_id=owner.id, entity_id=owner.entity_id)
                   for name in ("Active", "Historical", "Unattached")]
        session.add_all([fund, *pockets])
        session.flush()
        session.add(FundPortfolioLink(fund_id=fund.id, portfolio_id=pockets[0].id,
                                      effective_date=MAR, created_by=owner.id))
        history = FundPortfolioLink(fund_id=fund.id, portfolio_id=pockets[1].id,
                                    effective_date=FEB, created_by=owner.id)
        session.add(history)
        session.flush()
        history.ended_on = MAR
        history.ended_at = datetime(2026, 3, 5, 12)
        history.ended_by = owner.id
        fixture = SimpleNamespace(engine=engine, fund=fund.id, user=owner.id, pockets=[p.id for p in pockets])
        fixture.headers = [
            {"Authorization": "Bearer " + _make_token(u.id, u.role, u.entity_id, auth_version=u.auth_version)}
            for u in (owner, outside)
        ]
        session.commit()

    def sessions():
        with Session(engine) as session:
            yield session

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = sessions
    try:
        with TestClient(app, headers=fixture.headers[0]) as client:
            fixture.client = client
            yield fixture
    finally:
        engine.dispose()


def _run(desk, day, *, pocket=None, mode="close", status="COMPLETE", attempt=1, output="{}"):
    with Session(desk.engine) as session:
        row = FundRun(fund_id=desk.fund, portfolio_id=pocket, as_of_date=day,
                      status=status, mode=mode, scope_key=f"{day}:{pocket}:{mode}", context_hash="calendar-fixture",
                      attempt=attempt, context_json="{}", result_json=output, created_by=desk.user)
        session.add(row)
        session.commit()
        return row.id


def _publish(desk, day, run_id, *, previous_id=None, version=1):
    with Session(desk.engine) as session:
        publication = FundPublication(fund_id=desk.fund, as_of_date=day, run_id=run_id,
                                      version=version, supersedes_id=previous_id, published_by=desk.user)
        session.add(publication)
        session.commit()
        return publication.id


def _calendar(desk, month, *, portfolio_id=None, headers=None, status=200):
    params = {"month": month}
    if portfolio_id is not None:
        params["portfolio_id"] = portfolio_id
    response = desk.client.get(f"/api/funds/{desk.fund}/closing-calendar", params=params, headers=headers)
    assert response.status_code == status, response.text
    return response.json()


def test_observation_sessions_use_exchange_closures_and_fund_scope(desk):
    path = f"/api/funds/{desk.fund}/observation-sessions?as_of=2026-12-22"
    response = desk.client.get(path)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["calendar"] == "XPAR"
    sessions = result["sessions"]
    assert len(sessions) == 20
    assert sessions[:5] == ["2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29", "2026-12-30"]
    assert sessions[-1] == "2027-01-21"
    assert desk.client.get(path, headers=desk.headers[1]).status_code == 404


def test_calendar_preserves_exact_versions_and_distinguishes_newer_draft(desk):
    february = _run(desk, FEB)
    first = _run(desk, MAR)
    pub1 = _publish(desk, MAR, first)
    second = _run(desk, MAR, attempt=2)
    pub2 = _publish(desk, MAR, second, previous_id=pub1, version=2)
    draft = _run(desk, MAR, attempt=3)
    _run(desk, MAR, attempt=4, status="FAILED", output=None)
    _run(desk, MAR, attempt=5, output=None)
    _run(desk, MAR, mode="risk")
    _run(desk, MAR, pocket=desk.pockets[0])
    april = _run(desk, APR)
    month = _calendar(desk, "2026-03")
    assert month["portfolio_id"] is None and len(month["days"]) == 31
    assert month["days"][4] == {"date": "2026-03-05", "computed": True, "published": True,
                                "completed_count": 3, "published_count": 2, "latest_run_id": draft,
                                "latest_publication_id": pub2}
    assert month["days"][5]["latest_run_id"] is None and month["days"][5]["computed"] is False
    assert [r["run_id"] for r in month["recent"]] == [april, draft, second, first, february]
    assert [(r["run_id"], r["status"], r["publication_id"], r["version"]) for r in month["month_runs"]] == [
        (draft, "COMPLETE", None, None), (second, "PUBLISHED", pub2, 2), (first, "PUBLISHED", pub1, 1),
    ]
    assert month["month_runs_truncated"] is False
    assert "result_json" not in month["recent"][0] and "context_json" not in month["recent"][0]


def test_pockets_require_historical_attachment_and_cannot_inherit_consolidated_publications(desk):
    current, historical, unattached = desk.pockets
    global_run = _run(desk, MAR)
    _publish(desk, MAR, global_run)
    local = _run(desk, MAR, pocket=current)
    former = _run(desk, FEB, pocket=historical)
    _run(desk, FEB, pocket=unattached)
    one = _calendar(desk, "2026-03", portfolio_id=current)
    assert one["days"][4]["completed_count"] == 1 and one["days"][4]["published"] is False
    assert [r["run_id"] for r in one["recent"]] == [local]
    history = _calendar(desk, "2026-02", portfolio_id=historical)
    assert [r["run_id"] for r in history["month_runs"]] == [former]
    _calendar(desk, "2026-02", portfolio_id=unattached, status=404)
    _calendar(desk, "2026-03", headers=desk.headers[1], status=404)


def test_recent_and_month_limits_preserve_a_selectable_run_on_each_computed_date(desk):
    first = _run(desk, MAR)
    other_day = MAR.replace(day=6)
    with Session(desk.engine) as session:
        session.add_all([
            FundRun(fund_id=desk.fund, as_of_date=other_day, status="COMPLETE", mode="close",
                    scope_key=other_day.isoformat(), context_hash="batch", attempt=attempt,
                    context_json="{}", result_json="{}", created_by=desk.user)
            for attempt in range(1, 205)
        ])
        session.commit()
    month = _calendar(desk, "2026-03")
    assert len(month["recent"]) == 40 and len(month["month_runs"]) == 200 and month["month_runs_truncated"]
    assert month["month_runs"][-1]["run_id"] == first
    assert month["days"][5]["completed_count"] == 204
    assert month["days"][5]["latest_run_id"] == month["recent"][0]["run_id"]
    empty = _calendar(desk, "2024-02")
    assert len(empty["days"]) == 29 and empty["month_runs"] == [] and len(empty["recent"]) == 40


@pytest.mark.parametrize("month", ["2026-3", "2026-13", "0000-01", "2026-03-01"])
def test_invalid_month_replies_422(desk, month):
    _calendar(desk, month, status=422)
