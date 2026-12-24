"""The dated Pricer and MTF replay the authorised fixing register."""

import json
import math
import pickle
from contextlib import nullcontext
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from backend.app.api import inlife, pricing, pricing_jobs
from backend.app.core.compute.interactive import execute
from backend.app.core.schemas import MtfComparisonRequest, MtfDrilldownRequest, MtfRequest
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
    observations = (
        (STRIKE.isoformat(), 0, 80.0),
        ("2024-09-16", 0.25, 60.0),
        (request.maturity_date.isoformat(), 3.0, 72.0),
    )
    for event_id, (day, offset, level) in enumerate(observations, 1):
        values = json.dumps({"U1": level})
        origin = f"evidence-{event_id}"
        events.append(SimpleNamespace(id=event_id, current_fixing_version_id=event_id, fixing_version=1,
                                      event_date=day, t_years=offset, parent_event_id=None,
                                      spots_json=values, fixing_record_sha256=origin,
                                      status="observé", data_category="FIXING_OFFICIAL"))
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
    def read_product(_session, product_id, *, terms_version=None):
        assert product_id == deal.product_id
        assert terms_version in (None, deal.product_terms_version)
        return product

    monkeypatch.setattr(inlife, "load_product", read_product)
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


def _mtf_request_for(request, **overrides):
    return MtfRequest(**{
        **request.model_dump(), "main_price": 100.0, "reference_paths": 1000,
        "n_outer": 20, "n_inner": 50, "n_dates": 2, **overrides,
    })


def _detail_request_for(request, fan):
    return MtfDrilldownRequest(**{
        **request.model_dump(), "main_price": fan["main_price"],
        "mtm_dates": fan["mtm_dates"], "context_fingerprint": fan["context_fingerprint"],
        "t": fan["mtm_dates"][0], "scenario_ids": [0],
    })


def test_booked_mtf_fan_and_detail_use_product_terms_and_official_fixings(booked_pricer, monkeypatch):
    request, user, versions = booked_pricer
    mtf = _mtf_request_for(request, constats={}, user_params={"COUPON": 0.6})
    fan = pricing.mtf_endpoint(mtf, user)
    assert fan["deal_contract_version"] == 2
    assert (fan["product_id"], fan["product_terms_version"]) == (14, 3)
    assert [row["version_id"] for row in fan["fixing_registry"]["official_fixings"]] == [1, 2]
    flows = fan["results"][0]["settled_flows"][0]
    # The canonical 2% coupon pays on the official 60/80 observation. At
    # the vendor's 20/100 this observation would pay nothing.
    assert sum(flow["amount"] for flow in flows) == pytest.approx(0.02)

    def submit(kind, payload, _user_id):
        queued = pickle.loads(pickle.dumps(payload))
        assert queued.deal_contract_version == 2
        assert (queued.product_id, queued.product_terms_version) == (14, 3)
        # A change in the live register after admission cannot change this job.
        versions[2].status = "PENDING"
        try:
            outcome = execute(kind, queued)
            assert outcome["ok"], outcome
            return outcome["result"]
        finally:
            versions[2].status = "VALIDATED"

    monkeypatch.setattr(pricing_jobs, "get_runner", lambda: SimpleNamespace(submit=submit))
    queued_fan = pricing_jobs.submit_mtf(mtf, user)
    assert queued_fan["context_fingerprint"] == fan["context_fingerprint"]
    assert queued_fan["results"] == jsonable_encoder(fan["results"])

    detail_request = _detail_request_for(mtf, fan)
    detail = pricing.mtf_drilldown_endpoint(detail_request, user)
    scenario = detail["scenarios"][0]
    # The current vendor quote is 20, normalised against the official strike 80.
    assert scenario["path"]["assets"][0][0] == pytest.approx(0.25)
    assert scenario["realized_cash"] == pytest.approx(2.0)
    assert scenario["mtf"] == pytest.approx(fan["results"][0]["pvs"][0], abs=1e-4)
    queued_detail = pricing_jobs.submit_mtf_drilldown(detail_request, user)
    assert queued_detail["fixing_registry"] == fan["fixing_registry"]
    assert queued_detail["scenarios"] == jsonable_encoder(detail["scenarios"])


def test_booked_mtf_keeps_terminal_claim_with_only_official_maturity_fixing(booked_pricer, monkeypatch):
    request, user, _ = booked_pricer
    valuation = request.maturity_date + timedelta(days=1)
    payment_time = (request.payment_date - valuation).days / 365.25
    first_mark = 1 / 365.25
    monkeypatch.setattr(inlife, "business_today", lambda: valuation)
    monkeypatch.setattr(inlife, "load_hist_prices", lambda _, start, end, **kwargs:
                        _historique(date.fromisoformat(start), request.maturity_date - timedelta(days=1), 20.0))
    mtf = _mtf_request_for(request, valuation_date=valuation, mtm_dates=[first_mark, payment_time])

    fan = pricing.mtf_endpoint(mtf, user)
    assert fan["terminated_at_origin"]
    assert [row["version_id"] for row in fan["fixing_registry"]["official_fixings"]] == [1, 2, 3]
    before_payment, at_payment = fan["results"]
    # The 72/80 official maturity ratio returns principal and pays the eleven
    # coupons still due after the first quarterly payment.
    expected_amount = 122.0
    expected_mark = expected_amount * math.exp(-request.r * (payment_time - first_mark))
    assert sum(flow["e_amount"] for flow in before_payment["unsettled_flows"][0]) == pytest.approx(expected_amount)
    assert before_payment["pvs"] == pytest.approx([expected_mark] * mtf.n_outer)
    assert at_payment["pvs"] == [0.0] * mtf.n_outer
    assert sum(flow["amount"] for flow in at_payment["settled_flows"][0]) == pytest.approx(1.24)

    detail = pricing.mtf_drilldown_endpoint(_detail_request_for(mtf, fan), user)
    assert detail["scenarios"][0]["mtf"] == pytest.approx(expected_mark, abs=1e-4)


def test_legacy_booked_request_cannot_infer_missing_maturity_fixing_from_market(booked_pricer, monkeypatch):
    request, user, _ = booked_pricer
    valuation = request.maturity_date
    monkeypatch.setattr(inlife, "business_today", lambda: valuation + timedelta(days=1))
    with inlife.Session(inlife.engine) as session:
        missing_event = session.exec(None).all().pop()
    assert missing_event.event_date == valuation.isoformat()
    with pytest.raises(HTTPException) as unavailable:
        pricing.mtf_endpoint(_mtf_request_for(request, valuation_date=valuation), user)
    assert unavailable.value.status_code == 409
    assert unavailable.value.detail["code"] == "OFFICIAL_FIXING_REQUIRED"


def test_booked_mtf_fails_closed_for_unauthorised_or_unresolved_fixings(booked_pricer):
    request, user, versions = booked_pricer
    mtf = _mtf_request_for(request)
    with pytest.raises(HTTPException) as forbidden:
        pricing.mtf_endpoint(mtf, SimpleNamespace(id=2))
    assert forbidden.value.status_code == 404

    with pytest.raises(HTTPException) as stale:
        pricing.mtf_endpoint(mtf.model_copy(update={"deal_contract_version": 1}), user)
    assert stale.value.detail["code"] == "DEAL_CONTRACT_VERSION_MISMATCH"

    fan = pricing.mtf_endpoint(mtf, user)
    detail_request = _detail_request_for(mtf, fan)
    versions[2].version += 1
    with pytest.raises(HTTPException) as changed:
        pricing.mtf_drilldown_endpoint(detail_request, user)
    assert changed.value.status_code == 409

    versions[2].status = "PENDING"
    with pytest.raises(HTTPException) as pending:
        pricing.mtf_endpoint(mtf, user)
    assert pending.value.detail["code"] == "OFFICIAL_FIXING_PENDING"


def test_booked_mtf_checks_the_submitted_product_and_terms_version(booked_pricer):
    request, user, _ = booked_pricer
    mtf = _mtf_request_for(request, deal_contract_version=2, product_id=14, product_terms_version=3,
                           valuation_date=date(2024, 10, 7))
    fan = pricing.mtf_endpoint(mtf, user)
    assert (fan["product_id"], fan["product_terms_version"]) == (14, 3)
    detail = pricing.mtf_drilldown_endpoint(_detail_request_for(mtf, fan), user)
    assert (detail["product_id"], detail["product_terms_version"]) == (14, 3)

    for fields, code in (({"product_id": 15}, "DEAL_PRODUCT_MISMATCH"),
                         ({"product_terms_version": 2}, "PRODUCT_TERMS_VERSION_MISMATCH")):
        with pytest.raises(HTTPException) as stale:
            pricing.mtf_endpoint(mtf.model_copy(update=fields), user)
        assert stale.value.status_code == 409
        assert stale.value.detail["code"] == code


def test_booked_mtf_cannot_reprice_changed_contract_terms_as_the_original_product(booked_pricer):
    request, user, _ = booked_pricer
    mtf = _mtf_request_for(request, deal_contract_version=2, product_id=14, product_terms_version=3,
                           variant={"user_params": {"COUPON": .6}})
    with pytest.raises(HTTPException) as changed:
        pricing.mtf_endpoint(mtf, user)
    assert changed.value.status_code == 409
    assert changed.value.detail["code"] == "DEAL_MTF_VARIANT_UNSUPPORTED"


def test_identified_booked_mtf_refuses_an_expected_observation_without_official_fixing(booked_pricer):
    request, user, _ = booked_pricer
    mtf = _mtf_request_for(request, deal_contract_version=2, product_id=14, product_terms_version=3)
    with inlife.Session(inlife.engine) as session:
        event = session.exec(None).all()[1]
    event.status = "futur"
    event.data_category = "UNKNOWN"
    event.current_fixing_version_id = None
    event.fixing_version = 0
    with pytest.raises(HTTPException) as missing:
        pricing.mtf_endpoint(mtf, user)
    assert missing.value.status_code == 409
    assert missing.value.detail["code"] == "OFFICIAL_FIXING_REQUIRED"
    assert missing.value.detail["event_id"] == event.id


def test_identified_booked_mtf_checks_due_contract_dates_even_without_event_rows(booked_pricer):
    request, user, _ = booked_pricer
    mtf = _mtf_request_for(request, deal_contract_version=2, product_id=14, product_terms_version=3)
    with pytest.raises(HTTPException) as missing:
        pricing.mtf_endpoint(mtf, user)
    assert missing.value.status_code == 409
    assert missing.value.detail["code"] == "OFFICIAL_FIXING_REQUIRED"
    assert missing.value.detail["event_dates"] == ["2024-12-16"]


def test_applied_official_recall_ends_the_required_fixing_dates(booked_pricer, monkeypatch):
    request, user, _ = booked_pricer
    with inlife.Session(inlife.engine) as session:
        event = session.exec(None).all()[1]
        terms = inlife.load_product(session, 14).terms
    event.status = "callé"
    terms.script = "CONSTAT() OBS\nAT OBS:\n  PAY 1.02\n  STOP\nAT MATURITY:\n  PAY 0"
    monkeypatch.setattr(inlife, "load_hist_prices", lambda *_args, **_kwargs: pytest.fail("official replay only"))
    mtf = _mtf_request_for(request, deal_contract_version=2, product_id=14, product_terms_version=3,
                           script=terms.script)
    fan = pricing.mtf_endpoint(mtf, user)
    assert fan["terminated_at_origin"]
    assert fan["fixing_registry"]["authority"] == "OFFICIAL_FIXINGS_ONLY"
    assert [row["event_date"] for row in fan["fixing_registry"]["official_fixings"]] == [
        STRIKE.isoformat(), event.event_date]


def test_known_booked_maturity_claim_does_not_depend_on_the_vendor(booked_pricer, monkeypatch):
    request, user, _ = booked_pricer
    with inlife.Session(inlife.engine) as session:
        terms = inlife.load_product(session, 14).terms
    terms.script = "AT MATURITY:\n  PAY MAX(1 - WOF, 0)"
    valuation = request.maturity_date + timedelta(days=1)
    monkeypatch.setattr(inlife, "business_today", lambda: valuation)
    monkeypatch.setattr(inlife, "load_hist_prices", lambda *_args, **_kwargs: pytest.fail("official replay only"))
    first_mark = 1 / 365.25
    payment_time = (request.payment_date - valuation).days / 365.25
    mtf = _mtf_request_for(request, deal_contract_version=2, product_id=14, product_terms_version=3,
                           script=terms.script, valuation_date=valuation, mtm_dates=[first_mark, payment_time])
    fan = pricing.mtf_endpoint(mtf, user)
    assert fan["fixing_registry"]["authority"] == "OFFICIAL_FIXINGS_ONLY"
    assert fan["fixing_registry"]["market_history_provider"] == "OFFICIAL_FIXING_REGISTRY"
    claim = 10. * math.exp(-request.r * (payment_time - first_mark))
    assert fan["results"][0]["pvs"] == pytest.approx([claim] * mtf.n_outer)
    assert fan["results"][1]["pvs"] == [0.] * mtf.n_outer
    detail = pricing.mtf_drilldown_endpoint(_detail_request_for(mtf, fan), user)
    assert detail["scenarios"][0]["mtf"] == pytest.approx(claim, abs=1e-4)


def test_booked_mtf_comparison_passes_one_canonical_snapshot_to_both_legs(booked_pricer, monkeypatch):
    request, user, _ = booked_pricer
    a = _mtf_request_for(request, constats={}, user_params={"COUPON": 0.6})
    b = a.model_copy(update={"model": "heston"})

    def submit(kind, payload, _user_id):
        assert kind == "mtf_compare"
        queued = pickle.loads(pickle.dumps(payload))
        assert queued.a._booked_history is queued.b._booked_history
        assert queued.a.deal_contract_version == queued.b.deal_contract_version == 2
        assert queued.a.product_id == queued.b.product_id == 14
        assert queued.a.product_terms_version == queued.b.product_terms_version == 3
        assert queued.a.user_params == queued.b.user_params == {}
        assert queued.a.constats == queued.b.constats == request.constats
        return queued

    monkeypatch.setattr(pricing_jobs, "get_runner", lambda: SimpleNamespace(submit=submit))
    paired = pricing_jobs.submit_mtf_compare(MtfComparisonRequest(a=a, b=b), user)
    assert (paired.a.model, paired.b.model) == ("constant", "heston")
