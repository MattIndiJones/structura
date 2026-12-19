"""The dated Pricer replays the authorised deal register in direct and queued mode."""

import json
import pickle
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.app.api import inlife, pricing_jobs
from backend.app.core.compute.interactive import execute
from backend.app.db.models import Deal, OfficialFixingVersion
from backend.tests.test_inlife_pricing import STRIKE, _historique, _requete


@pytest.fixture
def booked_pricer(monkeypatch):
    user = SimpleNamespace(id=1)
    request = _requete(valuation_date=date(2025, 2, 7), deal_id=29)
    deal = SimpleNamespace(
        id=29, product_id=14, contract_version=2, product_terms_version=3,
        trade_date=STRIKE.isoformat(), underlyings_json=json.dumps([{"name": "U1", "ticker": "UL.PA"}]),
    )
    terms = SimpleNamespace(
        script=request.script, strike_date=request.strike_date, value_date=request.value_date,
        maturity_date=request.maturity_date, payment_date=request.payment_date,
        settlement_ccy=request.settlement_ccy, underlyings=request.underlyings,
        require_complete=lambda: None,
        pricing_fields=lambda: {"user_params": {}, "constats": request.constats, "frozen_schedule": None},
    )
    product = SimpleNamespace(terms=terms, terms_version=3)
    events, versions = [], {}
    for event_id, (day, offset, level) in enumerate(((STRIKE.isoformat(), 0, 80.0),
                                                      ("2024-09-16", 0.25, 60.0)), 1):
        values = json.dumps({"U1": level})
        origin = f"evidence-{event_id}"
        events.append(SimpleNamespace(id=event_id, current_fixing_version_id=event_id, fixing_version=1,
                                      event_date=day, t_years=offset, parent_event_id=None,
                                      spots_json=values, fixing_record_sha256=origin))
        versions[event_id] = SimpleNamespace(id=event_id, status="VALIDATED", deal_id=deal.id,
                                             deal_event_id=event_id, version=1, record_sha256=origin,
                                             spots_json=values)

    def get(model, identifier):
        if model is Deal:
            return deal if identifier == deal.id else None
        if model is OfficialFixingVersion:
            return versions.get(identifier)
        raise AssertionError(model)

    session = SimpleNamespace(get=get, exec=lambda _: SimpleNamespace(all=lambda: events))
    monkeypatch.setattr(inlife, "Session", lambda _: nullcontext(session))
    monkeypatch.setattr(inlife, "can_read_deal", lambda _deal, actor, _session: actor.id == user.id)
    monkeypatch.setattr(inlife, "load_product", lambda _session, _id: product)
    monkeypatch.setattr(inlife, "market_data_provider_for_deal", lambda *_: "YAHOO_FINANCE")
    monkeypatch.setattr(inlife, "load_hist_prices", lambda _, start, end, **kwargs:
                        _historique(date.fromisoformat(start), date.fromisoformat(end), 20.0))
    return request, user, versions


def test_booked_price_replays_official_strike_and_past_coupon(booked_pricer, monkeypatch):
    request, user, _ = booked_pricer
    result = inlife.price_in_life(request, user)
    past = result["past"]
    # The vendor quotes 100 at strike and 20 afterwards. Use the contract's
    # 80 at strike and 60 on the first observation, which pays a coupon.
    assert past["strike_levels"] == {"U1": 80.0}
    assert past["worst_of"] == pytest.approx(0.25)
    assert past["memory"]["DUE"] == pytest.approx(0.02)
    assert [row["event_date"] for row in past["fixing_registry"]["official_fixings"]] == [
        STRIKE.isoformat(), "2024-09-16",
    ]

    def submit(kind, payload, _user_id):
        # A worker has no HTTP user. Only the server-accepted snapshot may
        # preserve the official observations across this boundary.
        queued = pickle.loads(pickle.dumps(payload))
        assert queued.deal_contract_version == 2
        outcome = execute(kind, queued)
        assert outcome["ok"], outcome
        return outcome["result"]

    monkeypatch.setattr(pricing_jobs, "get_runner", lambda: SimpleNamespace(submit=submit))
    queued = pricing_jobs.submit_in_life(request, user)
    assert queued["past"]["strike_levels"] == past["strike_levels"]
    assert queued["past"]["fixing_registry"] == past["fixing_registry"]
    assert queued["price"] == result["price"]


def test_booked_pricer_rejects_stale_terms_unreadable_deal_and_pending_fixing(booked_pricer):
    request, user, versions = booked_pricer
    with pytest.raises(HTTPException) as forbidden:
        inlife.prepare_booked_history(request, SimpleNamespace(id=2))
    assert forbidden.value.status_code == 404

    with pytest.raises(HTTPException) as stale:
        inlife.prepare_booked_history(request.model_copy(update={"deal_contract_version": 1}), user)
    assert stale.value.detail["code"] == "DEAL_CONTRACT_VERSION_MISMATCH"

    with pytest.raises(HTTPException) as mismatch:
        inlife.prepare_booked_history(request.model_copy(update={"script": "PAY 1"}), user)
    assert mismatch.value.detail["code"] == "DEAL_PRICING_TERMS_MISMATCH"

    versions[2].status = "PENDING"
    with pytest.raises(HTTPException) as pending:
        inlife.prepare_booked_history(request, user)
    assert pending.value.detail["code"] == "OFFICIAL_FIXING_PENDING"
