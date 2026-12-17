"""Economic witnesses for the optional classic-Athena protection search."""

from datetime import date

import pytest
from pydantic import ValidationError

from backend.app.core.structured_indices import athena
from backend.app.core.structured_indices.schemas import AthenaIssueRequest, AthenaLifecycleRequest, AthenaMarkRequest
from backend.app.core.structured_indices.schedules import calendar_reference, following_schedule


def _payload(*, model="constant", anti=True, months=3):
    strike = date(2020, 7, 31)
    _, events = following_schedule(strike, 12, months, 2)
    return {
        "note_id": "july",
        "terms": {
            "calendar_reference": calendar_reference(), "strike_date": strike,
            "observations": [{"observation_date": row.observation_date, "payment_date": row.payment_date}
                             for row in events],
            "maturity_months": 12, "observation_months": months, "settlement_lag": 2,
            "call_barrier": 1., "protection_barrier": .70,
        },
        "initial_fixing": 100., "initial_fixing_reference": "initial",
        "market": {"as_of": strike, "reference": "market", "spot": 100., "volatility": .20,
                   "rate": .02, "dividend_yield": .045, "funding_spread": .0},
        "coupon": {"mode": "solve_to_target", "target_price": 98., "min_coupon": .0, "max_coupon": .20,
                   "barrier_adjustment": {"objective": "minimum", "target_coupon_rate": .05,
                                          "maximum_barrier": .85, "barrier_step": .01}},
        "pricing": {"model": model, "n_paths": 128, "seed": 42, "steps_per_year": 52, "antithetic": anti},
    }


def _issue(payload):
    return athena.price_athena_issue(AthenaIssueRequest.model_validate(payload))


@pytest.mark.parametrize("first", [6, 9])
def test_delayed_call_changes_solved_coupon_and_matches_scalar_pay_script(monkeypatch, first):
    raw = _payload()
    original = _issue(raw)
    raw["terms"].update(first_call_months=first, observations=raw["terms"]["observations"][first // 3 - 1:])
    result = _issue(raw)
    assert result["price"] == pytest.approx(98., abs=.01)
    assert result["coupon_rate"] >= .05
    assert result["coupon_rate"] != original["coupon_rate"]
    assert result["terms_reference"] != original["terms_reference"]
    monkeypatch.setattr(athena, "classic_evaluator", lambda *args: None)
    assert _issue(raw) == result


@pytest.mark.parametrize("model,anti,months", [
    ("constant", True, 3), ("constant", False, 3), ("heston", True, 3),
    ("sabr", True, 3), ("localvol", True, 3), ("constant", True, 1),
])
def test_one_diffusion_with_exact_parity_to_separate_scalar_pay_script_runs(monkeypatch, model, anti, months):
    raw = _payload(model=model, anti=anti, months=months)
    raw["market"].update(yield_curve=[[.25, .02], [1., .03]], funding_curve=[[.25, .01], [1., .015]])
    raw["coupon"]["barrier_adjustment"].update(maximum_barrier=.72, target_coupon_rate=.19)
    valuations = []
    original = athena.run_valuation

    def trace(*args, **kwargs):
        valuations.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(athena, "run_valuation", trace)
    result = _issue(raw)
    assert len(valuations) == 1
    assert len(result["solver"]["barrier_search"]["trials"]) > 1
    monkeypatch.setattr(athena, "classic_evaluator", lambda *args: None)
    assert result == _issue(raw)
    assert len(valuations) > 4


def test_minimum_selects_first_eligible_barrier_and_freezes_it_for_mtm_and_maturity():
    raw = _payload()
    result = _issue(raw)
    search = result["solver"]["barrier_search"]
    assert [row["barrier"] for row in search["trials"]] == [.70, .71, .72]
    assert [row["status"] for row in search["trials"]] == ["below_minimum", "below_minimum", "selected"]
    assert result["coupon_rate"] == search["trials"][-1]["solved_coupon_rate"] >= .05
    assert result["price"] == pytest.approx(98., abs=.01)
    assert result["solver"]["min_coupon_price"] == search["trials"][-1]["min_coupon_price"]
    assert search["initial_barrier"] == raw["terms"]["protection_barrier"] == .70
    vintage = result["vintage"]
    assert search["selected_barrier"] == vintage["terms"]["protection_barrier"] == .72
    # Compare to an independent issue that fixes the selected protection ahead of time.
    fixed_barrier = _payload()
    del fixed_barrier["coupon"]["barrier_adjustment"]
    fixed_barrier["terms"]["protection_barrier"] = .72
    reference = _issue(fixed_barrier)
    for field in ("price", "coupon_rate", "confidence_interval", "terms_reference", "vintage"):
        assert result[field] == reference[field]
    assert "barrier_search" not in reference["solver"]
    assert result["receipt_id"] != reference["receipt_id"]
    assert _issue(raw) == result

    # A fixing of 71% would be protected for the initial barrier, but loses 29% under the issued one.
    final = raw["terms"]["observations"][-1]["observation_date"]
    fixings = [{"day": event["observation_date"], "spot": 71., "reference": str(i)}
               for i, event in enumerate(raw["terms"]["observations"])]
    common = {"vintage": vintage, "fixings": fixings}
    life = athena.check_athena_lifecycle(AthenaLifecycleRequest.model_validate({**common, "as_of": final}))
    assert life["status"] == "matured" and life["redemption"]["amount"] == pytest.approx(71.)
    mark = athena.price_athena_mark(AthenaMarkRequest.model_validate({
        **common, "market": {**raw["market"], "as_of": final, "spot": 71.}, "pricing": raw["pricing"],
    }))
    assert mark["claims"][0]["amount"] == pytest.approx(71.) and mark["residual_pv"] == 0.
    assert mark["terms_reference"] == result["terms_reference"]


def test_exact_keeps_coupon_and_checks_the_price_of_that_coupon():
    raw = _payload()
    search = raw["coupon"]["barrier_adjustment"]
    search.update(objective="exact", maximum_barrier=.72)
    skipped = _issue(raw)
    assert skipped["status"] == "no_coupon_in_bounds" and skipped["vintage"] is None
    trace = skipped["solver"]["barrier_search"]
    assert trace["selected_barrier"] is None
    assert all(t["status"] == "target_price_missed" for t in trace["trials"])
    # Set a target within the original tolerance, but requiring a different implied coupon.
    target = trace["trials"][-1]["target_coupon_price"]
    raw["coupon"]["target_price"] = target + .005
    issued = _issue(raw)
    assert issued["status"] == "issued" and issued["coupon_rate"] == .05
    assert issued["price"] == target
    assert issued["solver"]["barrier_search"]["selected_barrier"] == .72
    assert issued["solver"]["barrier_search"]["trials"][-1]["solved_coupon_rate"] != .05


def test_no_admissible_coupon_reaches_off_grid_endpoint_without_forcing_an_issue():
    raw = _payload()
    raw["coupon"]["target_price"] = 150.
    raw["coupon"]["barrier_adjustment"].update(barrier_step=.04)
    result = _issue(raw)
    assert result["status"] == "no_coupon_in_bounds"
    assert result["price"] is result["vintage"] is result["terms_reference"] is result["coupon_rate"] is None
    search = result["solver"]["barrier_search"]
    assert search["selected_barrier"] is None
    assert [trial["barrier"] for trial in search["trials"]] == [.70, .74, .78, .82, .85]
    assert all(trial["status"] == "no_coupon_in_bounds" and trial["solved_coupon_rate"] is None
               for trial in search["trials"])


@pytest.mark.parametrize("change", [
    {"barrier_step": .0009}, {"barrier_step": .501}, {"barrier_step": .001},
    {"maximum_barrier": .70}, {"maximum_barrier": 1.01}, {"target_coupon_rate": .201},
    {"objective": "closest"},
])
def test_invalid_search_is_rejected(change):
    raw = _payload()
    raw["coupon"]["barrier_adjustment"].update(change)
    with pytest.raises(ValidationError):
        AthenaIssueRequest.model_validate(raw)


def test_user_cannot_change_the_barrier_of_another_payoff_or_cross_the_call_threshold():
    raw = _payload()
    raw["terms"]["coupon_barrier"] = .80
    with pytest.raises(ValidationError, match="classique"):
        AthenaIssueRequest.model_validate(raw)
    raw = _payload()
    raw["terms"]["call_barrier"] = .80
    with pytest.raises(ValidationError, match="rappel"):
        AthenaIssueRequest.model_validate(raw)
    raw = _payload()
    raw["coupon"]["barrier_adjustment"].update(maximum_barrier=.8, barrier_step=.001)
    adjustment = AthenaIssueRequest.model_validate(raw).coupon.barrier_adjustment
    assert len(adjustment.grid(.70)) == 101
