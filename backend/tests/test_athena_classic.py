"""Receipt equality across the general PayScript and projected Athena paths."""

from datetime import date

import numpy as np
import pytest

from backend.app.core.structured_indices import athena, athena_classic
from backend.app.core.structured_indices.schedules import calendar_reference, following_schedule
from backend.app.core.structured_indices.schemas import AthenaIssueRequest, AthenaMarkRequest


STRIKE = date(2020, 7, 31)


def _request(*, anti=True, vol=.40, initial=100., call=1., protection=.7, coupon=.05123, lag=2):
    _, events = following_schedule(STRIKE, 12, 3, lag)
    terms = {
        "calendar_reference": calendar_reference(), "strike_date": STRIKE,
        "observations": [{"observation_date": row.observation_date, "payment_date": row.payment_date}
                         for row in events],
        "maturity_months": 12, "observation_months": 3, "settlement_lag": lag,
        "call_barrier": call, "protection_barrier": protection,
    }
    return AthenaIssueRequest.model_validate({
        "note_id": "july", "terms": terms, "initial_fixing": 100, "initial_fixing_reference": "initial",
        "market": {"as_of": STRIKE, "reference": "market", "spot": initial, "volatility": vol,
                   "rate": .0, "dividend_yield": .0, "funding_spread": .01},
        "coupon": {"mode": "fixed", "fixed_coupon": coupon},
        "pricing": {"n_paths": 128, "seed": 42, "steps_per_year": 52, "antithetic": anti},
    })


def _run(request):
    issue = athena.price_athena_issue(request)
    assert issue["status"] == "issued"
    marks = []
    for day in (date(2020, 8, 3), date(2020, 11, 2), date(2021, 2, 2), date(2021, 8, 1)):
        prior = [{"day": event.observation_date, "spot": 65, "reference": event.observation_date.isoformat()}
                 for event in request.terms.observations if event.observation_date <= day]
        marks.append(athena.price_athena_mark(AthenaMarkRequest.model_validate({
            "vintage": issue["vintage"], "market": request.market.model_copy(update={"as_of": day}),
            "pricing": request.pricing, "fixings": prior,
        })))
    return issue, marks


@pytest.mark.parametrize("changes", [
    {}, {"anti": False}, {"vol": 0., "coupon": 0., "lag": 0}, {"initial": 70., "vol": 0.},
    {"initial": 69.9999, "vol": 0.}, {"initial": 100., "call": 1.2, "protection": 1.1},
])
def test_vectorized_issues_marks_and_receipts_equal_scalar_pay_script(monkeypatch, changes):
    request = _request(**changes)
    observed = []
    run_valuation = athena.run_valuation

    def capture(script, context, **options):
        result = run_valuation(script, context, **options)
        observed.append({key: result[key] for key in ("price", "ic95", "flux_table")})
        return result

    monkeypatch.setattr(athena, "run_valuation", capture)
    with monkeypatch.context() as reference:
        reference.setattr(athena, "classic_evaluator", lambda *args: None)
        expected = _run(request)
    comparison = observed.copy()
    observed.clear()
    monkeypatch.setattr(athena_classic, "_eval_paths", lambda *a, **k: pytest.fail("unexpected scalar fallback"))
    assert _run(request) == expected
    assert len(observed) == 5
    assert observed == comparison


def test_solved_coupon_and_discount_curves_are_identical(monkeypatch):
    request = _request().model_dump(mode="json")
    request["pricing"].update(steps_per_year=104, seed=771)
    request["market"].update(yield_curve=[[.25, .02], [1., .03]],
                             funding_curve=[[.25, .01], [1., .015]], funding_spread=0.)
    request["coupon"] = {"mode": "solve_to_target", "target_price": 99.,
                         "min_coupon": 0., "max_coupon": .8, "price_tolerance": .01}
    issue = AthenaIssueRequest.model_validate(request)
    with monkeypatch.context() as reference:
        reference.setattr(athena, "classic_evaluator", lambda *args: None)
        expected = _run(issue)
    assert _run(issue) == expected


def test_discounted_path_bytes_match_on_both_legs_and_after_past_fixings(monkeypatch):
    projected = athena_classic._classic_paths
    scalar = athena_classic._eval_paths
    checked = []

    def compare(*args, **kwargs):
        # Both evaluators read the very same tensor. Give the reference path
        # its own output buffers so it cannot change the measured receipt.
        pv, _ = projected(*args, **kwargs)
        expected, _ = scalar(*args[:-1], {}, **{**kwargs, "stop_times_out": []})
        assert pv.tobytes() == np.asarray(expected).tobytes()
        checked.append(len(pv))
        return pv, None

    monkeypatch.setattr(athena_classic, "_classic_paths", compare)
    _run(_request())
    assert checked == [128] * 10


def test_projection_has_no_effect_outside_the_qualified_domain():
    request = _request()
    terms, pricing = request.terms, request.pricing
    approved = athena._contract(terms)[0].source_hash
    select = athena_classic.classic_evaluator
    assert select(terms, pricing, approved)
    assert select(terms, pricing, "unknown") is None
    assert select(terms, pricing.model_copy(update={"model": "heston"}), approved) is None
    for changes in ({"fx_mode": "quanto"}, {"call_barriers": (1.,) * 4}, {"coupon_barrier": .8},
                    {"reverse_convertible": True}, {"observations": terms.observations * 2}):
        assert select(terms.model_copy(update=changes), pricing, approved) is None
