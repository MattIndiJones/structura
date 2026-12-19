"""Reopen the exact archive while new native pricing uses approved Deal facts."""

from datetime import datetime, timedelta

import pytest

from backend.app.services import native_template_deal_valuation
from backend.tests.test_native_template_booking import _checked
from backend.tests.test_native_template_lifecycle import (
    _assert_code, _at, _confirm, _events, _ledger, _payment, _proposal, booked_template,
)
from backend.tests.test_products import product_client  # noqa: F401
from backend.tests.test_rates_credit_native_writes import native_recipe_client  # noqa: F401


def _clock(monkeypatch, day, hour=16):
    now = _at(monkeypatch, day, hour)
    monkeypatch.setattr(native_template_deal_valuation, "business_now", lambda: now)
    return now


def _archive_round_trip(client, deal_id, body, run):
    uri = f"/api/deals/{deal_id}/native/valuations"
    assert _checked(client.post(uri, json=body), 201) == run
    assert _checked(client.get(f"{uri}/{run['valuation_run_id']}")) == run
    assert _checked(client.get(uri))[0] == run
    assert _checked(client.post(f"{uri}/{run['valuation_run_id']}/replay")) == {"matched": True, "valuation": run}
    assert client.get(f"/api/deals/valuation-runs/{run['valuation_run_id']}").status_code == 404


@pytest.mark.parametrize(("instrument", "case", "execution_price", "flow"), [
    ("FRN", "A", 999_500, "frn-coupon-01"), ("IRS", "A", 0, "irs-floating-01"),
])
def test_native_rates_mtm_selects_validated_fixing_at_cutoff(booked_template, monkeypatch, instrument, flow):
    client, maker, checker, deal_id, facts, fingerprint, product = booked_template
    day = _events(_ledger(client, facts))[f"{flow}:fixing"]["date"]
    _clock(monkeypatch, "2026-11-02", 16)
    path = f"/api/deals/{deal_id}/native/valuations"
    request = {"case": "B", "expected_contract_version": 1}
    _assert_code(client.post(path, json=request), "RATES_FIXING_UNAVAILABLE")
    _clock(monkeypatch, "2026-11-02", 10)
    fixing = _confirm(client, maker, checker, facts, _proposal(f"{flow}:fixing", day,
                       {"kind": "rate_fixing", "rate_fraction": .025}, fingerprint))
    _clock(monkeypatch, "2026-11-02", 16)
    run = _checked(client.post(path, json=request), 201)
    assert run["product_id"] == product["product_id"]
    assert run["schedule_fingerprint"] == fingerprint
    assert run["terms_version"] == product["terms_version"]
    assert [row["id"] for row in run["facts"]] == [fixing["id"]]
    assert run["context"]["market"]["fixings"][0]["rate"] == .025
    assert run["result"]["measure"]["unit"] == ("per_100_notional" if instrument == "FRN" else "EUR")
    _archive_round_trip(client, deal_id, request, run)
    _assert_code(client.post(path, json={**request, "expected_contract_version": 2}), "NATIVE_MTM_CONTRACT_STALE", 409)
    _assert_code(client.post(path, json={**request, "cutoff": "2026-11-01T10:00:00+01:00"}), "NATIVE_MTM_CUTOFF")

    current = _checked(client.get(f"/api/products/{product['product_id']}", params={"view": "mixed"}))
    _assert_code(client.post("/api/products/rates/price", json={"case": "B", "product_id": current["product_id"],
        "expected_terms_version": current["terms_version"], "expected_revision": current["revision"]}),
        "NATIVE_DEAL_MTM_REQUIRED", 409)


@pytest.mark.parametrize(("instrument", "case", "execution_price"), [
    ("CDS", "ISDA-150", -238_235.61), ("CLN", "INITIAL-DATED", 1_001_000),
])
def test_native_credit_mtm_prices_official_default_and_preserves_earlier_archive(
    booked_template, monkeypatch, instrument,
):
    client, maker, checker, deal_id, facts, fingerprint, product = booked_template
    ledger = _ledger(client, facts)
    first, second = [row for row in ledger["contract_events"] if row["kind"] == "cashflow"][:2]
    day = (datetime.fromisoformat(second["accrual_start"]) + timedelta(days=10)).date().isoformat()
    now = _clock(monkeypatch, day, 13)
    path = f"/api/deals/{deal_id}/native/valuations"
    body = {"case": "INITIAL-DATED", "expected_contract_version": 1, "cutoff": now.isoformat()}
    initial = _checked(client.post(path, json=body), 201)
    assert initial["facts"] == [] and initial["result"]["state"] == "alive"

    _clock(monkeypatch, day, 14)
    _confirm(client, maker, checker, facts, _proposal(first["event_id"], first["date"], _payment(first["expected_amount_eur"]), fingerprint))
    target = _ledger(client, facts)["credit_targets"][0]
    base = {"effect_date": day, "reference_entity_id": target["reference_entity_id"]}
    notice = _confirm(client, maker, checker, facts, _proposal(target["event_id"], day, {"kind": "credit_default", **base}, fingerprint))
    target = _ledger(client, facts)["credit_targets"][0]
    recovery = _confirm(client, maker, checker, facts, _proposal(target["event_id"], day,
                        {"kind": "credit_recovery", "recovery_fraction": .40, **base}, fingerprint))
    now = _clock(monkeypatch, day, 16)
    updated = {**body, "cutoff": now.isoformat()}
    run = _checked(client.post(path, json=updated), 201)
    assert run["product_id"] == product["product_id"] and run["schedule_fingerprint"] == fingerprint
    assert run["result"]["state"] == "settlement_pending"
    assert run["context"]["market"]["final_recovery_fraction"] == .40
    assert {row["id"] for row in run["facts"]} >= {notice["id"], recovery["id"]}
    assert any(row["flow_id"] == first["flow_id"] and row["state"] == "paid" and row["pv_eur"] == 0
               for row in run["result"]["flows"])
    assert run["result"]["measure"]["value"] is not None
    assert _checked(client.get(f"{path}/{initial['valuation_run_id']}")) == initial
    _archive_round_trip(client, deal_id, updated, run)
