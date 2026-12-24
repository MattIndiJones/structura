"""Statistical controls for the Q/Q tower without a model-certification claim."""

import numpy as np
import pytest

from backend.app.core.payscript.mtf_diagnostics import simultaneous_tower_check, tower_check


def _row(values, p0=100., ci=(100., 100.), settled=None):
    n = len(values)
    return {"tower_check": tower_check(.5, values, ([[]] * n if settled is None else settled),
                                       lambda _: 1., p0, ci)}


def test_tower_cash_mark_covariance_is_kept_and_opening_cash_is_excluded():
    # Neither component is deterministic. Their paired sum is.
    marks = [100., 25.] * 30
    cash = [[{"amount": .75, "payment_t": .5}]] * 60
    settled = [[{"amount": .4, "payment_t": 0.}] + (paid if i % 2 else [])
               for i, paid in enumerate(cash)]
    row = _row(marks, settled=settled)
    assert row["tower_check"]["reconstructed_pct"] == 100.
    assert row["tower_check"]["combined_se_pct"] == 0.
    assert simultaneous_tower_check([row])["status"] == "compatible"


def test_simultaneous_interval_controls_repeated_dependent_comparisons():
    # Perfectly correlated dates with one shared reference. An individual
    # z=2.1 is outside a pointwise interval but within the family band.
    innovations = np.linspace(-1., 1., 100)
    se = innovations.std(ddof=1) / 10
    rows = [_row(100 + innovations + 2.1 * se) for _ in range(5)]
    global_result = simultaneous_tower_check(rows)
    assert global_result["pointwise_outside_dates"] == 5
    assert global_result["outside_dates"] == 0
    assert rows[-1]["tower_check"]["standardized_score"] == pytest.approx(2.1)
    assert rows[-1]["tower_check"]["simultaneous_ci95_pct"][0] < 0

    shifted = [_row(100 + innovations + 4. * se) for _ in range(5)]
    assert simultaneous_tower_check(shifted)["outside_dates"] == 5


def test_sampling_guard_keeps_uncertain_small_populations_distinct_from_known_claims():
    small = _row([95., 105.])
    known = _row([100., 100.])
    assert simultaneous_tower_check([small, known])["status"] == "insufficient_samples"
    assert known["tower_check"]["simultaneous_status"] == "compatible"


def test_rounding_does_not_create_extreme_scores_for_a_constant_claim():
    cent = 94.44996146824
    row = _row([cent, np.nextafter(cent, 100.)] * 100, p0=94.45, ci=(94.45, 94.45))
    assert row["tower_check"]["standardized_score"] is None
    result = simultaneous_tower_check([row])
    assert result["status"] == "compatible"
    assert result["max_abs_score"] is None
