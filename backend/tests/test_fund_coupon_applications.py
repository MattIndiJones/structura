"""Bank evidence and contractual coupons are reconciled per payable date."""
from datetime import date
import json

from sqlmodel import Session, select

from backend.app.db.fund_models import FundCouponApplication
from backend.app.db.migrations.m0006_fund_coupon_applications import ensure_integrity
from backend.app.db.models import ValuationRun
from backend.tests.test_funds_api import DAY, FOREIGN, OWNER, create_fund, desk, fund_path, json_response, opening


AS_OF = "2026-03-26"
FIRST = "2026-03-24"
SECOND = "2026-03-26"


def test_receipt_allocation_can_settle_the_later_coupon_first_without_changing_nav(desk):
    client, engine = desk.client, desk.engine
    with engine.begin() as conn:
        ensure_integrity(conn)
    path = fund_path(create_fund(client))
    opening(client, path, 1, 150_000)
    json_response(client.post(path + "/allocations", json={"deal_id": 1, "portfolio_id": 1, "effective_date": DAY}))
    receipt = {"portfolio_id": 1, "deal_id": 1, "currency": "EUR", "amount": 4_500,
               "value_date": AS_OF, "kind": "COUPON", "reference": "Banco / coupons groupés",
               "request_key": "coupon-bank-proof"}

    def book():
        return json_response(client.get(path + "/coupons"), 200)

    def close():
        return json_response(client.post(path + "/runs", json={"as_of": AS_OF, "mode": "cash"}))["result"]

    assert client.get(path + "/coupons", headers=desk.headers[FOREIGN.id]).status_code == 404
    assert client.post(path + "/settlements", json={**receipt, "coupon_due_date": SECOND}).status_code == 422
    assert book()["unapplied_receipts"] == []
    bank = json_response(client.post(path + "/settlements", json=receipt))
    assert json_response(client.post(path + "/settlements", json=receipt)) == bank
    assert client.post(path + "/settlements", json={**receipt, "coupon_due_date": SECOND}).status_code == 409
    assert book()["coupons"] == []
    assert book()["unapplied_receipts"][0]["amount_unapplied"] == 4_500

    with Session(engine) as session:
        session.add(ValuationRun(deal_id=1, user_id=OWNER.id, context_hash="coupon-witness", result_json=json.dumps({
            "valuation_date": AS_OF, "mtm": 0.99,
            "settled_cash_flows": [{"payment_date": FIRST, "cf": 0.02}, {"payment_date": SECOND, "cf": 0.03}],
            "unsettled_cash_flows": [],
        })))
        session.commit()

    before = close()
    before_cash = before["cash"][0]
    assert before_cash["balance"] == 154_500
    assert any(line["amount"] == -4_500 and line["kind"] == "COUPON_SUSPENSE" for line in before_cash["obligations"])
    apply = {"receipt_id": bank["id"], "due_date": SECOND, "amount": 3_000, "request_key": "apply-later-first"}
    for rejected in ({"amount": 3_001}, {"amount": -30}, {"due_date": DAY}):
        assert client.post(path + "/coupon-applications", json={**apply, **rejected}).status_code == 422
    later = json_response(client.post(path + "/coupon-applications", json=apply))
    assert json_response(client.post(path + "/coupon-applications", json=apply)) == later
    assert client.post(path + "/coupon-applications", json={**apply, "due_date": FIRST}).status_code == 409
    assert {row["due_date"]: row["amount_remaining"] for row in book()["coupons"]} == {FIRST: 2_000, SECOND: 0}
    assert book()["unapplied_receipts"][0]["amount_unapplied"] == 1_500
    assert client.post(path + "/coupon-applications", json={
        **apply, "due_date": FIRST, "amount": 1_501, "request_key": "proof-excess",
    }).status_code == 422
    json_response(client.post(path + "/coupon-applications", json={
        **apply, "due_date": FIRST, "amount": 1_500, "request_key": "proof-split-earlier",
    }))
    assert book()["unapplied_receipts"] == []
    assert {row["due_date"]: row["amount_remaining"] for row in book()["coupons"]} == {FIRST: 500, SECOND: 0}
    after_apply = close()
    assert after_apply["cash"][0]["balance"] == before_cash["balance"]
    assert after_apply["totals"]["nav"] == before["totals"]["nav"]
    final = {**receipt, "coupon_due_date": FIRST, "amount": 500, "reference": "Solde premier coupon",
             "request_key": "earlier-final-proof"}
    assert client.post(path + "/settlements", json={**final, "currency": "USD"}).status_code == 422
    assert client.post(path + "/settlements", json={**final, "amount": -500}).status_code == 422
    paid = json_response(client.post(path + "/settlements", json=final))
    assert json_response(client.post(path + "/settlements", json=final)) == paid
    assert all(row["amount_remaining"] == 0 for row in book()["coupons"])
    after = close()
    assert after["cash"][0]["balance"] == 155_000
    assert after["totals"]["nav"] == before["totals"]["nav"]
    assert not any(line["kind"].startswith("COUPON") for line in after["cash"][0]["obligations"])
    with Session(engine) as session:
        rows = session.exec(select(FundCouponApplication).order_by(FundCouponApplication.id)).all()
        assert [(row.due_date, row.amount) for row in rows] == [(date.fromisoformat(SECOND), 3_000),
                                                              (date.fromisoformat(FIRST), 1_500),
                                                              (date.fromisoformat(FIRST), 500)]
