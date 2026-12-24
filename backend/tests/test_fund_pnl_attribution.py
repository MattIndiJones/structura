"""Published P&L attribution must use frozen marks and cash evidence."""
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, Session, create_engine

from backend.app.api.auth import _make_token
from backend.app.api.fund_pnl_attribution import router
from backend.app.core.valuation_context import canonical_fingerprint, canonical_json
from backend.app.db.database import get_session
from backend.app.db.fund_models import Fund, FundPublication, FundRun
from backend.app.db.models import Entity, Portfolio, User


DAY = date(2026, 12, 16)
NEXT = date(2026, 12, 17)
LAST = date(2026, 12, 18)


@pytest.fixture
def desk(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'pnl-archive.db').as_posix()}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        firms = [Entity(name="Pilot"), Entity(name="Outside")]
        session.add_all(firms)
        session.flush()
        users = [User(username=f"pnl-owner-{i}", email=f"pnl-{i}@example.test", password_hash="recipe",
                      role="organization_admin", entity_id=firm.id)
                 for i, firm in enumerate(firms)]
        session.add_all(users)
        session.flush()
        owner, outside = users
        fund = Fund(name="Pilot", entity_id=owner.entity_id, owner_id=owner.id,
                    currency="EUR", timezone="Europe/Paris", cutoff_time="17:30")
        pockets = [Portfolio(name=name, user_id=owner.id, entity_id=owner.entity_id) for name in ("Deals", "Liquidity")]
        session.add_all([fund, *pockets])
        session.flush()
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


def _close(desk, day, *, marks=(), cash=(), pnl=None, previous=None, prior_version=None, cash_ledger=(),
           external=0, inflows=(), fx=None, context=None, legacy_basis=False):
    amounts = {
        pid: sum(p["mtm"] for p in marks if p["portfolio_id"] == pid)
        + sum(p["nav_amount"] for p in cash if p["portfolio_id"] == pid) for pid in desk.pockets
    }
    prior_id = previous.run_id if previous else None
    totals = {"nav": sum(amounts.values()), "pnl": pnl,
              "pnl_from": previous.as_of_date.isoformat() if previous else None, "pnl_external_flows": external}
    if not legacy_basis:
        totals["pnl_previous_run_id"] = prior_id
    result = {"as_of": day.isoformat(), "currency": "EUR", "positions": list(marks), "cash": list(cash),
              "investor_flows": list(inflows), "totals": totals, "fx": fx or {},
              "portfolios": [{"id": pid, "name": name} for pid, name in zip(desk.pockets, ("Deals", "Liquidity"))],
              "portfolio_statuses": [{"portfolio_id": pid, "nav": value} for pid, value in amounts.items()]}
    manifest = {"cash": list(cash_ledger), "previous_run_id": prior_id, **(context or {})}
    with Session(desk.engine) as session:
        run = FundRun(fund_id=desk.fund, as_of_date=day, scope_key=day.isoformat(), status="COMPLETE",
                      created_by=desk.user, context_hash=canonical_fingerprint(manifest),
                      context_json=canonical_json(manifest), result_json=canonical_json(result),
                      attempt=prior_version.version + 1 if prior_version else 1)
        session.add(run)
        session.flush()
        pub = FundPublication(fund_id=desk.fund, as_of_date=day, run_id=run.id, published_by=desk.user,
                              supersedes_id=prior_version.id if prior_version else None,
                              version=prior_version.version + 1 if prior_version else 1)
        session.add(pub)
        session.commit()
        session.refresh(pub)
        return pub


def _mark(pid, key, amount, reference=None):
    return {"portfolio_id": pid, "position_key": key, "mtm": amount, "reference": reference or key, "currency": "EUR"}


def _cash(pid, amount, *, claims=(), currency="EUR", rate=1):
    return {"portfolio_id": pid, "currency": currency, "balance": amount, "balance_reporting": amount * rate,
            "nav_amount": (amount + sum(x["amount"] for x in claims if not x["included_in_mtm"])) * rate,
            "obligations": list(claims)}


def _claim(key, amount, reference=None):
    return {"position_key": key, "amount": amount, "reference": reference or key, "included_in_mtm": False}


def _mov(i, pid, day, amount, kind, **metadata):
    return {"id": i, "portfolio_id": pid, "effective_date": day.isoformat(), "amount": amount,
            "kind": kind, "currency": "EUR", **metadata}


def _read(desk, published, **kwargs):
    response = desk.client.get(f"/api/funds/{desk.fund}/publications/{published.id}/pnl-attribution", **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


def test_reopening_uses_prior_version_frozen_at_publication(desk):
    a, _ = desk.pockets
    initial = _close(desk, DAY, marks=[_mark(a, "deal:42", 100)], cash=[_cash(a, 900)])
    second = _close(desk, NEXT, marks=[_mark(a, "deal:42", 120)], cash=[_cash(a, 900)],
                    previous=initial, pnl=20, legacy_basis=True)
    original = _read(desk, second)
    revised_prior = _close(desk, DAY, marks=[_mark(a, "deal:42", 130)], cash=[_cash(a, 900)], prior_version=initial)
    revised = _close(desk, NEXT, marks=[_mark(a, "deal:42", 120)], cash=[_cash(a, 900)],
                     previous=revised_prior, pnl=-10, prior_version=second)
    assert _read(desk, second) == original
    assert (original["context"]["previous_run_id"], original["context"]["previous_version"]) == (initial.run_id, 1)
    assert original["lines"][0]["pnl"] == 20
    changed = _read(desk, revised)
    assert changed["context"]["previous_version"] == 2 and changed["lines"][0]["pnl"] == -10
    assert changed["totals"]["residual"] == 0
    assert _read(desk, initial)["status"] == "UNAVAILABLE"
    assert _read(desk, initial)["totals"]["pnl"] is None
    foreign = desk.client.get(f"/api/funds/{desk.fund}/publications/{initial.id}/pnl-attribution", headers=desk.headers[1])
    assert foreign.status_code == 404


def test_line_claim_cash_change_and_liquidation_with_investor_flow_and_transfer(desk):
    a, b = desk.pockets
    initial = _close(desk, DAY, marks=[_mark(a, "deal:42", 100), _mark(a, "equity:SAN.PA", 500)],
                     cash=[_cash(a, 600), _cash(b, 400)])
    sale = _mov(1, a, NEXT, 540, "SETTLEMENT", equity_trade_id=90)
    deposit = _mov(2, a, NEXT, 50, "DEPOSIT")
    transfer_legs = [_mov(3, a, NEXT, -100, "TRANSFER", transfer_key="paired"),
                     _mov(4, b, NEXT, 100, "TRANSFER", transfer_key="paired")]
    trades = {"equity_trades": [{"id": 90, "ticker": "SAN.PA", "instrument_name": "Sanofi", "currency": "EUR",
                                 "portfolio_id": a}]}
    flow = {"id": 2, "portfolio_id": a, "date": NEXT.isoformat(), "currency": "EUR", "amount": 50, "pnl_fx": 1}
    ledger = [sale, deposit, *transfer_legs]
    second = _close(desk, NEXT, cash=[_cash(a, 1_090, claims=[_claim("deal:42", 110)]), _cash(b, 500)],
                    previous=initial, pnl=50, cash_ledger=ledger, external=50, inflows=[flow], context=trades)
    result = _read(desk, second)
    assert result["status"] == "COMPLETE"
    assert result["totals"] == {"pnl": 50, "attributed_pnl": 50, "external_flows": 50,
                                "internal_transfers": 0, "residual": 0}
    lines = {row["position_key"]: row for row in result["lines"]}
    assert [lines["deal:42"][key] for key in ("mtm_change", "cash_change", "claims_change", "pnl")] == [-100, 0, 110, 10]
    assert [lines["equity:SAN.PA"][key] for key in ("mtm_change", "cash_change", "claims_change", "pnl")] == [-500, 540, 0, 40]
    assert [(row["pnl"], row["internal_transfers"]) for row in result["portfolios"]] == [(50, -100), (0, 100)]
    paid = _mov(5, a, LAST, 110, "REDEMPTION", deal_id=42)
    last = _close(desk, LAST, cash=[_cash(a, 1_200), _cash(b, 500)], previous=second, pnl=0,
                  cash_ledger=[*ledger, paid], inflows=[flow], context=trades)
    settled = _read(desk, last)
    terminal = next(line for line in settled["lines"] if line["position_key"] == "deal:42")
    assert [terminal[key] for key in ("mtm_change", "cash_change", "claims_change", "pnl")] == [0, 110, -110, 0]
    assert settled["totals"]["residual"] == 0


def test_frozen_trading_proof_replaces_explicit_principal_without_a_second_debit(desk):
    a, _ = desk.pockets
    contractual = {"deals": [{"id": 42, "sens": "vente", "nominal": 500, "price_traded": 100, "devise": "EUR"}],
                   "allocations": [{"deal_id": 42, "portfolio_id": a, "effective_date": DAY.isoformat()}]}
    part = _mov(1, a, DAY, -100, "SETTLEMENT", deal_id=42)
    first = _close(desk, DAY, cash=[_cash(a, 900, claims=[_claim("deal:42", -400)])],
                   marks=[_mark(a, "deal:42", 510)], cash_ledger=[part], context=contractual)
    confirmation = {"deal_id": 42, "settlement_status": "SETTLED", "settled_at": NEXT.isoformat() + "T08:30:00"}
    closing = _close(desk, NEXT, cash=[_cash(a, 500)], marks=[_mark(a, "deal:42", 515)],
                     previous=first, pnl=5, cash_ledger=[part], context={**contractual, "settlements": [confirmation]})
    result = _read(desk, closing)
    assert result["status"] == "COMPLETE"
    assert [result["lines"][0][k] for k in ("mtm_change", "cash_change", "claims_change", "pnl")] == [5, -400, 400, 5]


def test_cash_translation_and_flow_date_fx_are_explained_separately_from_subscription(desk):
    a, _ = desk.pockets
    old_rate = {"USD": {"qualified": True, "rate": .8}}
    new_rate = {"USD": {"qualified": True, "rate": .9}}
    first = _close(desk, DAY, cash=[_cash(a, 1_000, currency="USD", rate=.8)], fx=old_rate)
    deposit = _mov(1, a, NEXT, 100, "DEPOSIT", currency="USD")
    flow = {"id": 1, "portfolio_id": a, "date": NEXT.isoformat(), "currency": "USD", "amount": 100, "pnl_fx": .85}
    revised = _close(desk, LAST, cash=[_cash(a, 1_100, currency="USD", rate=.9)],
                     previous=first, pnl=105, external=85, fx=new_rate, cash_ledger=[deposit], inflows=[flow])
    result = _read(desk, revised)
    assert result["status"] == "COMPLETE" and result["totals"]["external_flows"] == 85
    assert result["lines"][0]["kind"] == "CASH" and result["lines"][0]["pnl"] == pytest.approx(105)


def test_unexplained_cash_is_reported_as_residual_instead_of_position_pnl(desk):
    a, _ = desk.pockets
    first = _close(desk, DAY, cash=[_cash(a, 1_000)])
    next_day = _close(desk, NEXT, cash=[_cash(a, 1_075)], previous=first, pnl=75)
    result = _read(desk, next_day)
    assert result["status"] == "PARTIAL"
    assert result["totals"]["pnl"] == result["totals"]["residual"] == result["portfolios"][0]["residual"] == 75
    assert result["lines"] == []
    assert {row["code"] for row in result["diagnostics"]} >= {"FUND_RESIDUAL", "PORTFOLIO_RESIDUAL"}
