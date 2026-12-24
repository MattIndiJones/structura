"""Fund commands and archived reports through the mounted HTTP router."""

from collections import defaultdict
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, Session, create_engine, select

from backend.app.api.auth import _make_token
from backend.app.api.funds import router
from backend.app.db.database import get_session
from backend.app.db.models import Deal, DealEvent, DealPortfolioMembership, Portfolio, User
from backend.tests.integrity_fixtures import ensure_uat_batch, ensure_users


DAY = "2026-03-20"
OWNER = SimpleNamespace(id=1, entity_id=1, role="organization_admin")
FOREIGN = SimpleNamespace(id=2, entity_id=2, role="organization_admin")
FRONT = SimpleNamespace(id=3, entity_id=1, role="user")
OPERATIONS = SimpleNamespace(id=4, entity_id=1, role="ops_maker")
CONTROLLER = SimpleNamespace(id=5, entity_id=1, role="checker")


@dataclass
class Desk:
    client: TestClient
    engine: object
    headers: dict[int, dict[str, str]] = field(repr=False)


@pytest.fixture
def desk(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'fonds-test.db').as_posix()}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        ensure_users(session, OWNER, FOREIGN, FRONT, OPERATIONS, CONTROLLER)
        for id_, name, actor in ((1, "Structurés", OWNER), (2, "Actions", OWNER),
                                 (3, "Crédit", OWNER), (4, "Externe", FOREIGN)):
            session.add(Portfolio(id=id_, name=name, entity_id=actor.entity_id, user_id=actor.id))
        ensure_uat_batch(session, 1, user_id=OWNER.id)
        session.add_all([
            Deal(id=1, reference="BOOKED-1", user_id=OWNER.id, entity_id=OWNER.entity_id,
                 trade_date=DAY, value_date=DAY, nominal=100_000, fair_value=99, price_traded=98, sens="vente"),
            Deal(id=2, reference="EXTERNAL-2", user_id=FOREIGN.id, entity_id=FOREIGN.entity_id, trade_date=DAY),
            Deal(id=3, reference="UAT-3", user_id=OWNER.id, entity_id=OWNER.entity_id, trade_date=DAY,
                 uat_batch_id=1),
        ])
        session.flush()
        session.add(DealPortfolioMembership(deal_id=1, portfolio_id=2))
        session.commit()
        headers = {}
        for actor in (OWNER, FOREIGN, FRONT, OPERATIONS, CONTROLLER):
            user = session.get(User, actor.id)
            token = _make_token(user.id, user.role, user.entity_id, auth_version=user.auth_version)
            headers[actor.id] = {"Authorization": "Bearer " + token}

    def sessions():
        with Session(engine) as session:
            yield session

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = sessions
    try:
        with TestClient(app, headers=headers[OWNER.id]) as client:
            yield Desk(client, engine, headers)
    finally:
        engine.dispose()


def json_response(response, status=201):
    assert response.status_code == status, response.text
    return response.json()


def create_fund(client, *, name="Fonds pilote", portfolios=(1, 2)):
    response = client.post("/api/funds", json={"name": name, "portfolio_ids": list(portfolios), "effective_date": DAY})
    return json_response(response)


def fund_path(fund):
    return f"/api/funds/{fund['id']}"


def opening(client, path, portfolio_id, amount):
    return json_response(client.post(path + "/cash", json={
        "portfolio_id": portfolio_id, "currency": "EUR", "amount": amount, "value_date": DAY,
        "kind": "OPENING", "reference": "dotation initiale", "request_key": f"opening-{portfolio_id}",
    }))


def test_fund_access_and_economic_allocation_across_existing_views(desk):
    client, engine, headers = desk.client, desk.engine, desk.headers
    fund = create_fund(client)
    path = fund_path(fund)
    assert [row["id"] for row in fund["portfolios"]] == [1, 2]
    assert json_response(client.get("/api/funds", params={"portfolio_id": 2, "as_of": DAY}), 200) == [fund]

    assert client.get(path, headers=headers[FOREIGN.id]).status_code == 404
    assert json_response(client.get("/api/funds", headers=headers[FOREIGN.id]), 200) == []
    unavailable = client.post("/api/funds", json={
        "name": "Rattachement partiel à refuser", "portfolio_ids": [3, 4], "effective_date": DAY,
    })
    assert unavailable.status_code == 404
    second_fund = create_fund(client, name="Second fonds", portfolios=(3,))

    allocation = {"deal_id": 1, "portfolio_id": 1, "effective_date": DAY}
    row = json_response(client.post(path + "/allocations", json=allocation))
    assert row["deal"]["price_traded"] == 98
    assert json_response(client.post(path + "/allocations", json=allocation)) == row
    assert client.post(path + "/allocations", json={**allocation, "portfolio_id": 2}).status_code == 409
    assert client.post(fund_path(second_fund) + "/allocations", json={**allocation, "portfolio_id": 3}).status_code == 409
    assert client.post(path + "/allocations", json={**allocation, "deal_id": 2}).status_code == 404
    assert client.post(path + "/allocations", json={**allocation, "deal_id": 3}).status_code == 404

    detail = json_response(client.get(path, params={"as_of": DAY}), 200)
    assert detail["allocations"] == [row]
    assert detail["eligible_deals"] == []
    with Session(engine) as session:
        memberships = session.exec(select(DealPortfolioMembership).where(DealPortfolioMembership.deal_id == 1)).all()
        assert {view.portfolio_id for view in memberships} == {1, 2}


def test_cash_transfer_is_atomic_and_retries_reuse_both_legs(desk):
    client, engine, headers = desk.client, desk.engine, desk.headers
    path = fund_path(create_fund(client))
    opening(client, path, 1, 5000)
    opening(client, path, 2, 2000)
    request = {"from_portfolio_id": 1, "to_portfolio_id": 2, "currency": "EUR", "amount": 1500,
               "value_date": DAY, "request_key": "transfer-initial", "reference": "transfert vérifié"}
    legs = json_response(client.post(path + "/transfers", json=request))
    assert [(leg["portfolio_id"], leg["amount"]) for leg in legs] == [(1, -1500), (2, 1500)]
    assert json_response(client.post(path + "/transfers", json=request)) == legs
    assert client.post(path + "/transfers", json={**request, "amount": 2000}).status_code == 409
    assert client.post(path + "/transfers", json={**request, "request_key": "not-enough-cash", "amount": 4000}).status_code == 422
    assert client.post(path + "/transfers", headers=headers[FRONT.id], json=request).status_code == 403

    # Simulate the database refusing the second leg rather than only testing
    # the request's prechecks. The first leg must be rolled back with it.
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE TRIGGER reject_test_transfer_credit BEFORE INSERT ON fund_cash_movements
            WHEN NEW.transfer_key = 'refused-credit' AND NEW.amount > 0
            BEGIN SELECT RAISE(ABORT, 'Test credit rejection'); END
        """)
    refused = client.post(path + "/transfers", json={**request, "request_key": "refused-credit"})
    assert refused.status_code == 409
    detail = json_response(client.get(path, params={"as_of": DAY}), 200)
    balances = defaultdict(float)
    for row in detail["cash_movements"]:
        assert row["transfer_key"] != "refused-credit"
        balances[row["portfolio_id"]] += row["amount"]
    assert dict(balances) == {1: 3500, 2: 3500}


def test_equity_execution_external_mark_and_partial_cash_are_distinct(desk):
    client = desk.client
    path = fund_path(create_fund(client))
    purchase = {"portfolio_id": 2, "ticker": "CASH.PA", "instrument_name": "Action témoin", "currency": "EUR",
                "side": "BUY", "quantity": 100, "unit_price": 50, "fees": 0, "trade_date": DAY,
                "settlement_date": "2026-03-24", "broker": "Courtier témoin", "external_reference": "EXEC-1",
                "request_key": "execution-purchase"}
    bought = json_response(client.post(path + "/equity-trades", json=purchase))
    assert json_response(client.post(path + "/equity-trades", json=purchase)) == bought
    assert client.post(path + "/equity-trades", json={**purchase, "request_key": "duplicate-execution"}).status_code == 409
    sale = {**purchase, "side": "SELL", "quantity": 40, "unit_price": 55,
            "external_reference": "EXEC-2", "request_key": "execution-sale"}
    sold = json_response(client.post(path + "/equity-trades", json=sale))
    assert client.post(path + "/equity-trades", json={**sale, "quantity": 61,
        "external_reference": "EXEC-3", "request_key": "oversell-execution"}).status_code == 409
    mark = {"portfolio_id": 2, "position_key": "equity:CASH.PA", "as_of": DAY, "currency": "EUR",
            "value": 53, "unit": "per_share", "source": "Valorisateur témoin", "quote_type": "mid",
            "observed_at": "2026-03-20T16:30:00+00:00", "request_key": "external-mark-first"}
    mark_row = json_response(client.post(path + "/marks", json=mark))
    assert json_response(client.post(path + "/marks", json=mark)) == mark_row
    assert client.post(path + "/marks", json={**mark, "value": 52}).status_code == 409
    assert client.post(path + "/marks", json={**mark, "unit": "percent", "request_key": "bad-mark-unit"}).status_code == 422
    assert client.post(path + "/marks", json={**mark, "observed_at": "2026-03-20T16:31:00+00:00",
                                             "request_key": "after-mark-cutoff"}).status_code == 422

    settlement = {"portfolio_id": 2, "equity_trade_id": sold["id"], "currency": "EUR", "amount": 1000,
                  "value_date": "2026-03-24", "kind": "SETTLEMENT", "reference": "reçu partiel",
                  "request_key": "receipt-first-leg"}
    first = json_response(client.post(path + "/settlements", json=settlement))
    assert json_response(client.post(path + "/settlements", json=settlement)) == first
    second = {**settlement, "reference": "reçu définitif", "request_key": "receipt-second-leg"}
    assert client.post(path + "/settlements", json={**second, "amount": 1201}).status_code == 422
    json_response(client.post(path + "/settlements", json={**second, "amount": 1200}))
    detail = json_response(client.get(path, params={"as_of": "2026-03-24"}), 200)
    assert len(detail["equity_trades"]) == 2
    assert {row["unit_price"] for row in detail["equity_trades"]} == {50, 55}
    assert detail["external_marks"] == [mark_row]
    assert sum(row["amount"] for row in detail["cash_movements"]) == 2200


def test_recalled_note_with_two_payments_reconciles_cash_claims_and_pnl(desk):
    client = desk.client
    path = fund_path(create_fund(client))
    opening(client, path, 1, 150_000)
    json_response(client.post(path + "/allocations", json={
        "deal_id": 1, "portfolio_id": 1, "effective_date": DAY,
    }))
    with Session(desk.engine) as session:
        deal = session.get(Deal, 1)
        deal.status = "callé"
        deal.maturity_date = "2027-03-22"
        deal.settlement_date = "2026-03-23"
        deal.settlement_amount = 1.08
        session.add(DealEvent(deal_id=1, event_date=DAY, t_years=.5, status="callé"))
        session.commit()

    def settle(kind, day, amount, reference):
        body = {"portfolio_id": 1, "deal_id": 1, "currency": "EUR", "amount": amount,
                "value_date": day, "kind": kind, "reference": reference, "request_key": reference}
        receipt = json_response(client.post(path + "/settlements", json=body))
        assert json_response(client.post(path + "/settlements", json=body)) == receipt

    def close(day, confirmed, outstanding):
        run = json_response(client.post(path + "/runs", json={"as_of": day, "mode": "close"}))
        assert run["status"] == "COMPLETE", run
        snapshot = run["result"]
        row, = [cash for cash in snapshot["cash"] if cash["portfolio_id"] == 1]
        assert row["balance"] == pytest.approx(confirmed)
        assert snapshot["positions"] == []
        assert sum(flow["amount"] for flow in row["obligations"] if flow["kind"] == "REDEMPTION") == pytest.approx(outstanding)
        assert snapshot["totals"]["nav"] == pytest.approx(160_000)
        return run

    settle("SETTLEMENT", DAY, -98_000, "receipt-opening")
    before = close(DAY, 52_000, 108_000)
    first = json_response(client.post(f"{path}/runs/{before['id']}/publish"))
    archive_path = f"{path}/publications/{first['id']}"
    archived = json_response(client.get(archive_path), 200)

    settle("REDEMPTION", "2026-03-23", 45_000, "receipt-redemption-one")
    part = close("2026-03-23", 97_000, 63_000)
    assert part["result"]["totals"]["pnl"] == pytest.approx(0)
    json_response(client.post(f"{path}/runs/{part['id']}/publish"))

    settle("REDEMPTION", "2026-03-24", 63_000, "receipt-redemption-two")
    after = close("2026-03-24", 160_000, 0)
    assert after["result"]["totals"]["pnl"] == pytest.approx(0)
    assert json_response(client.get(archive_path), 200) == archived


def test_fund_publication_revision_keeps_the_first_report_unchanged(desk):
    client, headers = desk.client, desk.headers
    path = fund_path(create_fund(client))
    opening(client, path, 1, 60_000)
    opening(client, path, 2, 40_000)
    scope = {"as_of": DAY, "mode": "close"}
    first = json_response(client.post(path + "/runs", json=scope))
    assert first["status"] == "COMPLETE", first
    assert first["result"]["totals"]["nav"] == 100_000
    assert json_response(client.post(path + "/runs", json=scope))["id"] == first["id"]
    publish = f"{path}/runs/{first['id']}/publish"
    assert client.post(publish, headers=headers[FRONT.id]).status_code == 403
    initial = json_response(client.post(publish))
    assert initial["version"] == 1
    assert json_response(client.post(publish)) == initial
    report_url = f"{path}/publications/{initial['id']}/report"
    report = client.get(report_url)
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("text/csv")
    pdf = client.get(report_url, params={"format": "pdf"})
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    json_response(client.post(path + "/cash", json={
        "portfolio_id": 2, "currency": "EUR", "amount": 1000, "value_date": DAY,
        "kind": "DEPOSIT", "reference": "correction de trésorerie", "request_key": "late-deposit",
    }))
    corrected = json_response(client.post(path + "/runs", json=scope))
    assert corrected["id"] != first["id"]
    assert corrected["result"]["totals"]["nav"] == 101_000
    revision = json_response(client.post(f"{path}/runs/{corrected['id']}/publish"))
    assert revision["version"] == 2 and revision["supersedes_id"] == initial["id"]
    assert json_response(client.get(path + "/publications"), 200) == [revision, initial]
    assert json_response(client.get(path + "/publications", params={"as_of": DAY}), 200) == [revision, initial]
    assert json_response(client.get(path + "/publications", params={"as_of": "2026-03-19"}), 200) == []
    period = {"from_date": "2026-03-19", "to_date": "2026-03-21"}
    assert json_response(client.get(path + "/publications", params=period), 200) == [revision, initial]
    assert client.get(path + "/publications", params={**period, "as_of": DAY}).status_code == 422
    original_archive = f"{path}/publications/{initial['id']}"
    assert json_response(client.get(original_archive), 200) == {**initial, "result": first["result"]}
    assert client.get(original_archive, headers=headers[FOREIGN.id]).status_code == 404
    dated_runs = json_response(client.get(path + "/runs", params={"as_of": DAY}), 200)
    assert [row["id"] for row in dated_runs] == [corrected["id"], first["id"]]
    assert json_response(client.get(path + "/runs", params={"as_of": "2026-03-19"}), 200) == []
    assert json_response(client.get(f"{path}/runs/{first['id']}"), 200)["result"] == first["result"]
    assert client.get(report_url).content == report.content
    assert client.get(report_url, params={"format": "pdf"}).content == pdf.content


def test_fund_archive_reporting_and_write_rights_across_profiles(desk, monkeypatch):
    from backend.app.api import fund_access, funds

    client, headers = desk.client, desk.headers
    path = fund_path(create_fund(client))
    opening(client, path, 1, 100_000)
    scope = {"as_of": DAY, "mode": "close"}
    first = json_response(client.post(path + "/runs", json=scope, headers=headers[FRONT.id]))
    publish = f"{path}/runs/{first['id']}/publish"
    assert client.post(publish, headers=headers[FRONT.id]).status_code == 403
    assert client.post(publish, headers=headers[OPERATIONS.id]).status_code == 403
    archived = json_response(client.post(publish, headers=headers[CONTROLLER.id]))
    report = f"{path}/publications/{archived['id']}/report"
    csv = client.get(report)
    assert csv.status_code == 200 and b"100000" in csv.content
    for actor in (FRONT, OPERATIONS, CONTROLLER):
        assert client.get(report, headers=headers[actor.id]).content == csv.content
    assert client.get(report, headers=headers[FOREIGN.id]).status_code == 404

    allocation = {"deal_id": 1, "portfolio_id": 1, "effective_date": DAY}
    deposit = {"portfolio_id": 1, "currency": "EUR", "amount": 2000, "value_date": DAY,
               "kind": "DEPOSIT", "reference": "Correction de recette", "request_key": "rectification"}
    assert client.post(path + "/allocations", headers=headers[CONTROLLER.id], json=allocation).status_code == 403
    assert client.post(path + "/cash", headers=headers[FRONT.id], json=deposit).status_code == 403
    assert client.post(path + "/cash", headers=headers[CONTROLLER.id], json=deposit).status_code == 403
    json_response(client.post(path + "/cash", headers=headers[OPERATIONS.id], json=deposit))
    second = json_response(client.post(path + "/runs", json=scope))
    revision = json_response(client.post(f"{path}/runs/{second['id']}/publish"))
    assert revision["supersedes_id"] == archived["id"]
    assert client.get(report).content == csv.content

    # Exercise the route-level consultation guards independently of session bootstrapping.
    monkeypatch.setattr(fund_access, "consultation_mode", lambda: True)
    monkeypatch.setattr(funds, "consultation_mode", lambda: True)
    assert client.get(report).content == csv.content
    assert client.post(path + "/allocations", json=allocation).status_code == 403
    assert client.post(path + "/cash", json=deposit).status_code == 403
    assert client.post(path + "/runs", json=scope).status_code == 403
    assert client.post(f"{path}/runs/{second['id']}/publish").status_code == 403


def test_fund_limit_and_decision_are_frozen_at_publication(desk):
    client = desk.client
    path = fund_path(create_fund(client))
    opening(client, path, 1, 1000)
    json_response(client.post(path + "/risk-policy", json={
        "as_of": DAY, "cash_floor": 1200, "request_key": "minimum-cash",
    }))
    scope = {"as_of": DAY, "mode": "close"}
    first = json_response(client.post(path + "/runs", json=scope))
    limit = first["result"]["limits"][0]
    assert (limit["metric"], limit["status"], limit["headroom"]) == ("cash", "BREACHED", -200)
    request = {
        "as_of": DAY, "run_id": first["id"], "subject": "Trésorerie", "state": "ACKNOWLEDGED",
        "note": "Virement prévu", "request_key": "cash-incidence-ack",
    }
    decision = json_response(client.post(path + "/decisions", json=request))
    assert json_response(client.post(path + "/decisions", json=request))["id"] == decision["id"]
    assert client.post(f"{path}/runs/{first['id']}/publish").status_code == 409

    current = json_response(client.post(path + "/runs", json=scope))
    assert [row["id"] for row in current["result"]["decisions"]] == [decision["id"]]
    publication = json_response(client.post(f"{path}/runs/{current['id']}/publish"))
    report_url = f"{path}/publications/{publication['id']}/report"
    report = client.get(report_url)
    assert report.status_code == 200 and b"Virement pr\xc3\xa9vu" in report.content
    json_response(client.post(path + "/decisions", json={
        **request, "run_id": current["id"], "state": "RESOLVED", "note": "Virement reçu",
        "request_key": "cash-incidence-resolved",
    }))
    assert client.get(report_url).content == report.content


def test_fund_dashboard_reopens_versions_without_summing_an_outdated_pnl_basis(desk):
    client, headers = desk.client, desk.headers
    path = fund_path(create_fund(client))
    opening(client, path, 1, 1000)
    day_two, day_three = "2026-03-23", "2026-03-24"

    def close_and_publish(day):
        run = json_response(client.post(path + "/runs", json={"as_of": day, "mode": "close"}))
        assert run["status"] == "COMPLETE", run
        return json_response(client.post(f"{path}/runs/{run['id']}/publish"))

    def fee(day, amount, reference):
        json_response(client.post(path + "/cash", json={
            "portfolio_id": 1, "currency": "EUR", "amount": amount, "value_date": day,
            "kind": "FEE", "reference": reference, "request_key": reference,
        }))

    first = close_and_publish(DAY)
    fee(day_two, -20, "frais-mars-23")
    close_and_publish(day_two)
    fee(day_three, -5, "frais-mars-24")
    last = close_and_publish(day_three)
    dashboard = path + "/dashboard"
    period = {"from_date": day_two, "to_date": day_three}
    initial = json_response(client.get(dashboard, params=period), 200)
    assert initial["summary"] == {
        "publications_count": 2, "days_count": 2, "pnl_covered_days": 2, "stale_pnl_days": 0,
        "pnl": -25, "pnl_from": DAY, "pnl_to": day_three,
    }
    assert [row["pnl"] for row in initial["series"]] == [-20, -5]
    assert all(row["pnl_basis_is_current"] for row in initial["series"])

    fee(day_two, -3, "correction-frais-23")
    revision = close_and_publish(day_two)
    updated = json_response(client.get(dashboard, params=period), 200)
    assert updated["summary"]["publications_count"] == 3
    assert updated["summary"]["stale_pnl_days"] == 1
    assert updated["summary"]["pnl"] is None
    current, frozen = updated["series"]
    assert current["run_id"] == revision["run_id"] and current["versions_count"] == 2
    assert [item["pnl"] for item in current["versions"]] == [-23, -20]
    assert frozen["run_id"] == last["run_id"] and frozen["pnl"] == -5
    assert frozen["pnl_basis_is_current"] is False
    old_run_id = current["versions"][1]["run_id"]
    archived = json_response(client.get(f"{path}/runs/{old_run_id}"), 200)
    assert archived["result"]["totals"]["pnl_previous_run_id"] == first["run_id"]
    assert archived["result"]["totals"]["nav"] == 980
    assert client.get(dashboard, params=period, headers=headers[FOREIGN.id]).status_code == 404
    assert client.get(dashboard, params={"from_date": day_three, "to_date": day_two}).status_code == 422
