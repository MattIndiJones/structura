"""Following uses the named fixing calendar, not the availability of market quotes."""

from datetime import date, timedelta
from hashlib import sha256
import json

import pytest
from pydantic import ValidationError

from backend.app.api import structured_indices
from backend.app.core.compute.pricers.athena import price_athena_issue_job, price_athena_mark_job
from backend.app.core.structured_indices.athena import check_athena_lifecycle, price_athena_issue
from backend.app.core.structured_indices.schemas import AthenaIssueRequest, AthenaLifecycleRequest, AthenaTerms


PATH = "/api/v1/structured-indices/athena/schedules"


@pytest.fixture
def client(authenticated_client):
    authenticated_client.app.include_router(structured_indices.router)
    return authenticated_client


def _request(*days, **changes):
    return {
        "underlying": "SX5E", "fixing_calendar": "XEUR", "settlement_calendar": "TARGET",
        "convention": "following", "anchor": "effective_strike", "single_maturity": False,
        "maturity_months": 12, "observation_months": 3, "settlement_lag": 2,
        "candidates": [{"candidate_id": f"émission-{day}", "theoretical_strike_date": day} for day in days],
        **changes,
    }


def _resolve(client, *days, **changes):
    response = client.post(PATH, json=_request(*days, **changes))
    assert response.status_code == 200, response.text
    return response.json()


def _terms(batch, **changes):
    row = batch["schedules"][0]
    return {
        "calendar_reference": batch["calendar_reference"], "strike_date": row["strike_date"],
        "maturity_months": 12, "observation_months": 3, "settlement_lag": 2,
        "observations": [{"observation_date": x["observation_date"], "payment_date": x["payment_date"]}
                         for x in row["observations"]],
        **changes,
    }


def test_closed_strike_is_adjusted_before_building_the_anniversaries(client):
    batch = _resolve(client, "2020-05-01", "2020-05-04", "2020-06-01", "2021-01-31")
    assert batch["calendar_reference"].startswith("SX5E-FOLLOWING-V1|XEUR:")
    assert "|TARGET:" in batch["calendar_reference"]
    closed, opened, no_quote, sunday = batch["schedules"]
    assert closed["strike_date"] == opened["strike_date"] == "2020-05-04"
    assert closed["strike_adjustment"] == "market_closed"
    assert opened["strike_adjustment"] == "none"
    assert closed["observations"] == opened["observations"]
    assert closed["observations"][0] == {
        "theoretical_date": "2020-08-04", "observation_date": "2020-08-04",
        "payment_date": "2020-08-06", "adjustment": "none",
    }
    assert closed["observations"][-1]["observation_date"] == "2021-05-04"
    assert no_quote["strike_date"] == "2020-06-01"
    assert sunday["strike_date"] == "2021-02-01"
    assert closed["schedule_reference"] != opened["schedule_reference"]
    assert closed == _resolve(client, "2020-05-01")["schedules"][0]
    for row in batch["schedules"]:
        inputs = {k: v for k, v in row.items() if k != "schedule_reference"}
        inputs["calendar_reference"] = batch["calendar_reference"]
        raw = json.dumps(inputs, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        assert row["schedule_reference"] == sha256(raw.encode()).hexdigest()


def test_following_crosses_month_end_and_carries_into_pricing_and_lifecycle(client):
    batch = _resolve(client, "2020-07-31")
    events = batch["schedules"][0]["observations"]
    assert [(e["theoretical_date"], e["observation_date"], e["payment_date"]) for e in events] == [
        ("2020-10-31", "2020-11-02", "2020-11-04"),
        ("2021-01-31", "2021-02-01", "2021-02-03"),
        ("2021-04-30", "2021-04-30", "2021-05-04"),
        ("2021-07-31", "2021-08-02", "2021-08-04"),
    ]
    assert events[0]["adjustment"] == "market_closed"
    request = AthenaIssueRequest.model_validate({
        "note_id": "july", "terms": _terms(batch),
        "initial_fixing": 3200, "initial_fixing_reference": "initial",
        "market": {"as_of": "2020-07-31", "reference": "market", "spot": 3200, "volatility": 0.0,
                   "rate": .01, "dividend_yield": .02, "funding_spread": .0},
        "coupon": {"mode": "fixed", "fixed_coupon": .06},
        "pricing": {"n_paths": 32, "seed": 42, "steps_per_year": 52},
    })
    issued = price_athena_issue(request)
    assert issued["vintage"]["terms"]["calendar_reference"] == batch["calendar_reference"]
    result = check_athena_lifecycle(AthenaLifecycleRequest.model_validate({
        "vintage": issued["vintage"], "as_of": "2020-11-02",
        "fixings": [{"day": "2020-11-02", "reference": "first", "spot": 3300}],
    }))
    assert result["status"] == "called"
    assert result["redemption"]["payment_date"] == "2020-11-04"


def test_terminal_only_and_legacy_terms_preserve_their_conventions(client):
    batch = _resolve(client, "2020-07-31", observation_months=12, single_maturity=True, maturity_months=6)
    terms = _terms(batch, observation_months=12, maturity_months=6, reverse_convertible=True)
    parsed = AthenaTerms.model_validate(terms)
    assert len(parsed.observations) == 1
    assert parsed.observations[0].observation_date == date(2021, 2, 1)
    legacy = {**terms, "calendar_reference": "legacy SX5E Modified Following"}
    with pytest.raises(ValidationError, match="maturité"):
        AthenaTerms.model_validate(legacy)
    previous = [{"observation_date": "2021-01-29", "payment_date": "2021-02-02"}]
    AthenaTerms.model_validate({**legacy, "observations": previous})
    with pytest.raises(ValidationError, match="Following"):
        AthenaTerms.model_validate({**terms, "observations": previous})


def test_versioned_terms_reject_stale_calendars_and_invalid_effective_dates(client):
    terms = _terms(_resolve(client, "2020-05-01"))
    for change, message in [
        ({"calendar_reference": "SX5E-FOLLOWING-V2"}, "Version"),
        ({"maturity_months": None}, "maturité"),
        ({"strike_date": "2020-05-01"}, "XEUR"),
        ({"observations": [{"observation_date": "2020-08-05", "payment_date": "2020-08-07"},
                           *terms["observations"][1:]]}, "Constats"),
        ({"settlement_lag": 1}, "TARGET"),
    ]:
        with pytest.raises(ValidationError, match=message):
            AthenaTerms.model_validate({**terms, **change})


def test_schedule_access_policy_and_limits(client):
    body = _request("2020-05-01")
    assert client.post(PATH, json=body, headers={"Authorization": "Bearer invalid"}).status_code == 401
    for changes in [{"maturity_months": 5}, {"single_maturity": True}, {"fixing_calendar": "TARGET"},
                    {"convention": "modified_following"}, {"anchor": "previous_observation"},
                    {"candidates": body["candidates"] * 2}, {"candidates": []}]:
        assert client.post(PATH, json={**body, **changes}).status_code == 422
    days = [(date(2019, 1, 1) + timedelta(days=i)).isoformat() for i in range(257)]
    assert len(_resolve(client, *days[:256])["schedules"]) == 256
    assert client.post(PATH, json=_request(*days)).status_code == 422


@pytest.mark.parametrize("first, expected", [(6, 104.), (9, 106.), (12, 108.)])
def test_non_call_period_preserves_strike_accrual_in_worker_and_lifecycle(client, first, expected):
    day = "2020-07-31"
    original = _resolve(client, day)["schedules"][0]
    batch = _resolve(client, day, first_call_months=first)
    delayed = batch["schedules"][0]
    assert delayed["observations"] == original["observations"][first // 3 - 1:]
    assert delayed["schedule_reference"] != original["schedule_reference"]
    obs = delayed["observations"][0]
    terms = _terms(batch, first_call_months=first)
    market = {"as_of": day, "reference": "market", "spot": 100., "volatility": 0.,
              "rate": 0., "dividend_yield": 0., "funding_spread": 0.}
    pricing = {"n_paths": 32, "seed": 42, "steps_per_year": 52}
    issued = price_athena_issue_job({
        "note_id": "july", "terms": terms, "initial_fixing": 100., "initial_fixing_reference": "initial",
        "market": market, "coupon": {"mode": "fixed", "fixed_coupon": .08}, "pricing": pricing,
    })
    assert issued["price"] == pytest.approx(expected)
    vintage = issued["vintage"]
    assert vintage["terms"]["first_call_months"] == first
    skipped_day = original["observations"][0]["observation_date"]
    ignored = {"vintage": vintage, "as_of": skipped_day, "fixings": []}
    active = check_athena_lifecycle(AthenaLifecycleRequest.model_validate(ignored))
    assert active["status"] == "active" and not active["barriers"]
    with pytest.raises(ValidationError, match="fixings"):
        AthenaLifecycleRequest.model_validate({
            **ignored, "fixings": [{"day": skipped_day, "spot": 120, "reference": "forbidden"}],
        })
    mark = price_athena_mark_job({
        "vintage": vintage, "fixings": [], "market": {**market, "as_of": skipped_day}, "pricing": pricing,
    })
    assert mark["residual_pv"] == pytest.approx(expected)
    assert mark["next_call"]["observation_date"] == obs["observation_date"]
    assert mark["next_call"]["redemption_amount"] == pytest.approx(expected)
    assert mark["next_call"]["is_final_observation"] == (first == 12)
    called = check_athena_lifecycle(AthenaLifecycleRequest.model_validate({
        "vintage": vintage, "as_of": obs["observation_date"],
        "fixings": [{"day": obs["observation_date"], "spot": 100., "reference": "first"}],
    }))
    assert called["status"] == "called"
    assert called["redemption"]["payment_date"] == obs["payment_date"]
    assert called["redemption"]["amount"] == pytest.approx(expected)
    if first < 12:
        # A missed first call must not reset accrued quarters in residual pricing.
        later = price_athena_mark_job({
            "vintage": vintage, "pricing": pricing, "market": {**market, "as_of": "2021-05-05"},
            "fixings": [{"day": row["observation_date"], "spot": 90., "reference": "below"}
                        for row in delayed["observations"][:-1]],
        })
        assert later["residual_pv"] == pytest.approx(108.)
        assert later["next_call"]["redemption_amount"] == pytest.approx(108.)
        assert later["next_call"]["is_final_observation"]


def test_first_call_rejects_invalid_grids_and_inconsistent_contracts(client):
    day = "2020-07-31"
    original = _resolve(client, day)
    assert original == _resolve(client, day, first_call_months=3)
    assert "first_call_months" not in AthenaTerms.model_validate(_terms(original)).model_dump()
    for first in (0, 1, 4, 15, "6", True):
        assert client.post(PATH, json=_request(day, first_call_months=first)).status_code == 422
        with pytest.raises(ValidationError):
            AthenaTerms.model_validate(_terms(original, first_call_months=first))
    single = _request(day, single_maturity=True, observation_months=12, first_call_months=12)
    assert client.post(PATH, json=single).status_code == 422
    with pytest.raises(ValidationError, match="Constats"):
        AthenaTerms.model_validate(_terms(original, first_call_months=6))
    delayed = _resolve(client, day, first_call_months=6)
    for overrides in ({"coupon_barrier": .8}, {"call_barriers": [1., 1., 1.]}, {"maturity_months": None}):
        with pytest.raises(ValidationError, match="classique|maturité"):
            AthenaTerms.model_validate(_terms(delayed, first_call_months=6, **overrides))


def test_regenerated_following_schedules_preserve_strike_and_reset_terms(client):
    days = ("2020-05-01", "2020-05-04", "2020-07-31")
    source = _resolve(client, *days)
    changes = {"maturity_months": 6, "observation_months": 1, "first_call_months": 2, "settlement_lag": 1}
    revised = _resolve(client, *days, **changes)
    assert source["calendar_reference"] == revised["calendar_reference"]
    assert revised == _resolve(client, *days, **changes)
    assert source == _resolve(client, *days)
    for old, new in zip(source["schedules"], revised["schedules"], strict=True):
        assert old["candidate_id"] == new["candidate_id"]
        assert old["strike_date"] == new["strike_date"]
        assert old["schedule_reference"] != new["schedule_reference"]
        assert len(new["observations"]) == 5
    may, opened, july = revised["schedules"]
    assert may["observations"] == opened["observations"]
    assert may["observations"][0]["theoretical_date"] == "2020-07-04"
    assert may["observations"][0]["observation_date"] == "2020-07-06"
    assert may["observations"][0]["payment_date"] == "2020-07-07"
    assert july["observations"][-1] == {
        "theoretical_date": "2021-01-31", "observation_date": "2021-02-01",
        "payment_date": "2021-02-02", "adjustment": "market_closed",
    }
    AthenaTerms.model_validate(_terms(revised, **changes))
    with pytest.raises(ValidationError):
        AthenaTerms.model_validate(_terms(source, **changes))


def test_regeneration_rejects_calendar_drift_before_the_first_call(monkeypatch):
    from backend.app.core.structured_indices import schedules

    generate = schedules.generate_observation_schedule

    def shifted(*args, **kwargs):
        grid = generate(*args, **kwargs)
        grid["raw_dates"][0] += timedelta(days=1)
        return grid

    monkeypatch.setattr(schedules, "generate_observation_schedule", shifted)
    with pytest.raises(ValueError, match="constat 1.*2020-08-04"):
        schedules.following_schedule.__wrapped__(date(2020, 5, 1), 12, 3, 2, 6)
