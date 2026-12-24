"""Reconcile a synthetic UTI order ledger through the worker's FIFO API."""

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api import fifo
from backend.app.api.auth import get_current_user
from backend.app.core.fifo import pipeline


@pytest.fixture
def fifo_book(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(fifo.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role="admin")
    monkeypatch.setattr(pipeline, "fix_carnet_splits", lambda orders, *_: orders)
    monkeypatch.setattr(pipeline, "get_marks_shares", lambda *_: {"UTI_TEST": 125.0})
    monkeypatch.setattr(pipeline, "fetch_t0_prices_from_earliest_lots", lambda *_: {"UTI_TEST": 100.0})
    monkeypatch.setattr(fifo, "fetch_t0_prices_from_lots", lambda *_: {"UTI_TEST": 125.0})
    with TestClient(app) as client:
        yield client, tmp_path


def _write_orders(folder, trades, *, currency="USD"):
    orders = [{
        "id": f"test-{index}",
        "state": "Done",
        "tradeDate": f"2025-01-{index + 2:02d}",
        "executedQuantity": qty,
        "executionPrice": {"amount": price, "currency": currency},
        "underlying": {"isin": "UTI_TEST", "name": "Action témoin", "currency": currency},
    } for index, (qty, price) in enumerate(trades)]
    (folder / "merged-test.json").write_text(json.dumps({"data": {"orders": {"items": orders}}}), encoding="utf-8")


def test_fifo_route_matches_open_cost_and_realized_plus_unrealized_pnl(fifo_book):
    client, folder = fifo_book
    _write_orders(folder, [(10, 100), (5, 120), (-12, 130)])
    base = {"folder": str(folder), "prod_ccy": "USD"}
    scan = client.post("/api/fifo/detect", json=base)
    assert scan.status_code == 200 and scan.json() == {
        "files": ["merged-test.json"], "suggested_mode": "shares", "order_count": 3,
    }
    response = client.post("/api/fifo/run", json={**base, "recon_mode": "strict", "qty_mode": "shares"})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["meta"]["qty_mode"] == "shares"
    assert (result["meta"]["order_count"], result["meta"]["initial_orders"], result["meta"]["prod_ccy"]) == (3, 0, "USD")
    assert result["summary"] == {
        "total_realized": 320, "total_latent": 15, "total_pnl": 335, "open_position_count": 1,
        "round_trip_count": 2, "synthetic_count": 0, "injected_count": 0,
        "unmatched_position_count": 0, "unpriced_position_count": 0,
    }
    position, = result["open_positions"]
    assert (position["open_qty"], position["avg_cost_prod"], position["cost_prod"], position["mark_prod"]) == (
        3, 120, 360, 125,
    )
    assert [(row["qty"], row["pnl_prod"]) for row in result["round_trips"]] == [(10, 300), (2, 20)]
    assert result["synthetic_report"] == []


def test_strict_surplus_sale_stays_in_the_ledger_and_synthetic_injection_is_explicit(fifo_book):
    client, folder = fifo_book
    _write_orders(folder, [(5, 100), (-7, 130)])
    base = {"folder": str(folder), "prod_ccy": "USD", "qty_mode": "shares"}
    strict = client.post("/api/fifo/run", json={**base, "recon_mode": "strict"}).json()
    adopted = client.post("/api/fifo/run", json={**base, "recon_mode": "t0_synthetic"}).json()
    position, = strict["open_positions"]
    assert position["open_qty"] == position["lots"][0]["qty"] == -2
    assert strict["summary"]["unmatched_position_count"] == 1
    assert strict["summary"]["injected_count"] == 0
    assert adopted["open_positions"] == []
    assert adopted["summary"]["injected_count"] == 1
    injection, = adopted["synthetic_report"]
    assert (injection["excess_qty"], injection["price_prod"], injection["t0_date"]) == (2, 125, "2025-01-03")
    assert adopted["summary"]["total_realized"] == 160
    assert sum(row["pnl_prod"] for row in adopted["round_trips"] if row["buy_source"] == "synthetic_t0") == 10


def test_scan_preserves_order_count_when_suggestion_cannot_use_market_data(fifo_book, monkeypatch):
    client, folder = fifo_book
    _write_orders(folder, [(10, 100), (-2, 130)], currency="EUR")

    def unavailable(*_):
        raise OSError("market data absent")

    monkeypatch.setattr(fifo, "fetch_t0_prices_from_lots", unavailable)
    result = client.post("/api/fifo/detect", json={"folder": str(folder), "prod_ccy": "EUR"})
    assert result.status_code == 200, result.text
    assert result.json() == {"files": ["merged-test.json"], "suggested_mode": "shares", "order_count": 2}
