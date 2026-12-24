import math
from dataclasses import replace

import numpy as np
import pytest

from backend.app.core.payscript.diffusion import _atm_step_vols, _simulate_gbm, cholesky
from backend.app.core.compute_budget import ABSOLUTE_WORK_LIMIT
from backend.app.core.payscript.evaluation import _eval_paths
from backend.app.core.payscript.exact_event_gbm import (
    event_axis, event_inner_paths, exact_event_rejection, prepare_event_gbm,
)
from backend.app.core.payscript.mc_axis import _event_schedule, equity_simulation_axis
from backend.app.core.payscript.mark_to_future import _exact_mtf_residual, _mtf_past_step_map, run_mark_to_future
from backend.app.core.payscript.mtf_drilldown import run_mtf_drilldown
from backend.app.core.payscript.mtf_modes import EVENT, EventScalarFallbackBudget, _event_outer_paths, estimate_event_fan
from backend.app.core.payscript.parser import parse_script
from backend.app.core.payscript.rates import _build_rate_term, build_payment_discount
from backend.app.core.payscript.time_grid import times


_MEMORY_WORST_OF = """SET CARRY = 0
AT 0.21, 0.73, 1.07
  SET CARRY = CARRY + 0.035
  IF WOF >= 0.92
    PAY CARRY "Coupon mémoire"
    SET CARRY = 0
  IF INDEX > 1 AND WOF >= 1.015
    PAY 1 "Rappel"
    STOP
AT MATURITY
  IF WOF >= 0.7
    PAY 1
  ELSE
    PAY 0.65 * WOF + 0.35 * S[1]
"""

_YIELD = [[0.25, 0.01], [0.50, 0.02], [1.50, 0.04]]
_DIVIDENDS = [[0.50, 0.01], [1.00, 0.04], [1.50, 0.015]]


def _surface_segment_vols(first, second, *, middle=1., last=2.):
    return {"atm_nodes": [[middle, first], [last, math.sqrt(
        (middle * first**2 + (last - middle) * second**2) / last,
    )]], "max_expiry": 3.}


def test_event_axis_preserves_contract_reads_and_omits_payment_dates():
    script = parse_script(_MEMORY_WORST_OF)
    script.strike_fix_dates = [0.07, 0.11]
    script.events[0].window_dates = [[0.17, 0.21], [0.39, 0.73], [1.05, 1.07]]
    script.events[0].payment_dates = [0.24, 0.77, 1.09]
    axis = event_axis(script, 1.4, marks=[0.6, 0.73 - 1e-14, 1.48], strike_set_t=0.11)
    assert axis.tolist() == [0., 0.07, 0.11, 0.17, 0.21, 0.39, 0.6, 0.73 - 1e-14, 0.73, 1.05, 1.07, 1.4]
    actual = event_axis(script, 1.4, start=0.6, marks=[1.48], strike_set_t=0.11)
    np.testing.assert_array_equal(actual, [0.6, 0.73, 1.05, 1.07, 1.4])
    assert exact_event_rejection(script, "constant", [{}]) is None


@pytest.mark.parametrize("expression", ["WOF_MIN", "WOF_MAX", "BOF_MAX", "S_MIN[1]",
                                        "S_MAX[1]", "S_PREV[1]", "REALVOL"])
def test_path_observables_select_full_grid(expression):
    script = parse_script(f"AT MATURITY\n  PAY {expression}")
    assert exact_event_rejection(script, "constant", [{}])


def test_unknown_ir_and_market_features_select_full_grid():
    script = parse_script("AT MATURITY\n  PAY WOF")
    assert exact_event_rejection(script, "localvol", [{}])
    assert exact_event_rejection(script, "constant", [{"fx_mode": "quanto"}])
    assert exact_event_rejection(script, "constant", [{}], sigma_r=0.01)
    assert exact_event_rejection(script, "constant", [{}], barrier_monitoring="brownian_bridge")
    script.events[0] = replace(script.events[0], fn=lambda *args: None)
    assert exact_event_rejection(script, "constant", [{}])
    unresolved = parse_script("CONSTAT OBS AVG\nAT OBS\n  PAY WOF")
    assert exact_event_rejection(unresolved, "constant", [{}])


def test_contract_maturity_time_is_stable_in_legacy_mtf_and_drilldown():
    script = parse_script("AT MATURITY\n  PAY T")
    assert "variable PayScript T" in exact_event_rejection(script, "constant", [{}])
    args = (script, [{"sigma": 0.}], [[1.]], 0., 1., 100.)
    settings = dict(n_outer=2, n_inner=2, mtm_dates=[0.25, 1.],
                    aligned_grid=True, inner_rng="scenario_v1")
    fan = run_mark_to_future(*args, **settings)
    assert fan["results"][0]["pvs"] == [100., 100.]
    detail = run_mtf_drilldown(*args, .25, [0], **settings)["scenarios"][0]
    assert detail["future_flows"][0]["observation_t"] == pytest.approx(1.)
    assert detail["future_flows"][0]["e_amount"] == detail["sum_pv"] == 100.


def test_nearly_coincident_close_and_mark_partition_the_cashflows_once():
    first, mark, second = 0.3000000000000, 0.3000000000006, 0.3000000000015
    script = parse_script(f'AT {first}, {second}\n  PAY 0.05\nAT MATURITY\n  PAY 1')
    outer = event_axis(script, 1., marks=[mark])
    assert outer.tolist() == [0., first, mark, second, 1.]
    past = _mtf_past_step_map(script, 2, np.diff(outer[:3]))
    _, residual, *_ = _exact_mtf_residual(script, mark, 1., np.diff(event_axis(script, 1., start=mark)))
    assert sum(map(len, past.values())) + sum(map(len, residual.values())) == 2
    script.events[0].payment_dates = [0.50, 0.51]
    args = (script, [{"sigma": .2}], [[1.]], 0., 1., 110.)
    settings = dict(n_outer=4, n_inner=36, mtm_dates=[mark, .75, 1.], aligned_grid=True,
                    inner_rng="scenario_v1", engine_mode="exact_event_gbm")
    fan = run_mark_to_future(*args, **settings)
    detail = run_mtf_drilldown(*args, mark, [0], **settings)["scenarios"][0]
    assert fan["results"][0]["pvs"] == [110.] * 4
    assert sorted(flow["e_amount"] for flow in detail["future_flows"]) == [5., 5., 100.]
    assert detail["sum_pv"] == pytest.approx(110.)


def test_discount_curve_dividends_and_p_q_drift_on_nonzero_clock():
    underlying = [{"sigma": 0.24, "q": 0.01, "dividend_curve": _DIVIDENDS}]
    args = (underlying, [[1.]], 0., [0.25, 1.25])
    q = prepare_event_gbm(*args, yield_curve=_YIELD)
    premium = prepare_event_gbm(*args, yield_curve=_YIELD,
                                physical_projection={"convention": "risk_premium", "values": [0.03]})
    total = prepare_event_gbm(*args, yield_curve=_YIELD,
                              physical_projection={"convention": "total_return", "values": [0.08]})
    zero = prepare_event_gbm(*args, yield_curve=_YIELD,
                             physical_projection={"convention": "risk_premium", "values": [0.]})
    rate_integral = 1.25 * 0.035 - 0.25 * 0.01
    dividend_integral = 0.25 * 0.01 + 0.50 * 0.04 + 0.25 * 0.015
    variance = 0.24**2
    assert q.log_drift[0, 0] == pytest.approx(rate_integral - dividend_integral - 0.5 * variance)
    assert premium.log_drift[0, 0] == pytest.approx(q.log_drift[0, 0] + 0.03)
    assert total.log_drift[0, 0] == pytest.approx(0.08 - dividend_integral - 0.5 * variance)
    np.testing.assert_array_equal(q.log_drift, zero.log_drift)
    np.testing.assert_array_equal(q.integrated_variance, premium.integrated_variance)
    draws = np.array([[[-1.2, 0., 0.7]]])
    np.testing.assert_allclose(q.paths(draws, [2.4])[-1, 0],
                               2.4 * np.exp(q.log_drift[0, 0] + 0.24 * draws.ravel()), rtol=2e-15)


def test_integrates_instantaneous_covariance_before_factorizing():
    assets = [{"vol_surface": _surface_segment_vols(0.2, 0.4)},
              {"vol_surface": _surface_segment_vols(0.4, 0.2)}]
    corr = [[1., 0.5], [0.5, 1.]]
    coeff = prepare_event_gbm(assets, corr, 0.01, [0., 2., 2.4], gbm_atm_curve=True)
    # The incorrect correlation times the geometric mean of integrated
    # variances would give 0.10. Here the instantaneous overlap gives 0.08.
    expected = [[0.20, 0.08], [0.08, 0.20]]
    np.testing.assert_allclose(coeff.integrated_covariance[0], expected, atol=1e-15)
    np.testing.assert_allclose(coeff.integrated_covariance[1], [[0.04, 0.02], [0.02, 0.04]], atol=1e-15)
    np.testing.assert_allclose(coeff.factors @ coeff.factors.transpose(0, 2, 1),
                               coeff.integrated_covariance, atol=1e-15)
    common = prepare_event_gbm([{"sigma": 0.2, "q": 0.01}] * 3, np.ones((3, 3)),
                               0.01, [0., 1.3, 2.77])
    normals = np.random.default_rng(2026).standard_normal((2, 3, 400))
    paths = common.paths(normals)
    np.testing.assert_array_equal(paths[:, 0], paths[:, 1])
    np.testing.assert_array_equal(paths[:, 0], paths[:, 2])


def test_invalid_atm_forward_variance_is_rejected():
    invalid = {"atm_nodes": [[1., 0.3], [2., 0.1]], "max_expiry": 2.}
    with pytest.raises(ValueError, match="Variance forward négative"):
        prepare_event_gbm([{"vol_surface": invalid}], [[1.]], 0.01, [0., 2.], gbm_atm_curve=True)


def test_effective_correlation_is_reported_when_rounding_requires_repair():
    script = parse_script("AT MATURITY\n  PAY WOF")
    correlation = np.full((3, 3), -0.51)
    np.fill_diagonal(correlation, 1.)
    diagnostics = {}
    _event_outer_paths(script, [{"sigma": .2}] * 3, correlation, .01, 1., [.4, .8],
                       32, 42, None, diagnostics=diagnostics)
    repair = diagnostics["correlation_repair"]
    assert repair["max_shift"] == pytest.approx(0.01, abs=1e-7)
    actual = diagnostics["effective_underlying_correlations"]
    assert actual[1][0] == pytest.approx(-0.5, abs=1e-7)
    np.testing.assert_allclose(actual, repair["matrix_used"], atol=1e-8)


def test_event_budget_charges_more_for_larger_or_scalar_payoff_programs():
    simple = parse_script("AT MATURITY\n  PAY WOF")
    large = parse_script("AT MATURITY\n" + "  PAY WOF\n" * 25)
    scalar = parse_script("AT MATURITY\n  PAY WOF / 2")
    args = (2., [{"sigma": .2}], [.5, 1., 1.5, 2.], 500, 300, EVENT)
    plans = [estimate_event_fan(script, *args) for script in (simple, large, scalar)]
    assert plans[0].work_units < plans[1].work_units
    assert plans[0].work_units < plans[2].work_units


def test_unexpected_scalar_payoff_charges_cumulative_work_before_fallback(monkeypatch):
    from backend.app.core.payscript import evaluation

    script = parse_script("AT MATURITY\n  PAY WOF")
    guard = EventScalarFallbackBudget(ABSOLUTE_WORK_LIMIT - 60)
    paths = np.ones((2, 1, 10))
    args = (script, paths, 1, 1, 10, .5, 0., {}, {}, script.events, {}, False)
    # The small batch falls back by policy even with a batch-eligible source.
    actual, _ = _eval_paths(*args, fallback_budget=guard)
    assert actual == [1.] * 10
    assert guard.additional_work > 0

    def forbidden(*args, **kwargs):
        pytest.fail("Scalar replay launched after exceeding its cumulative allowance")

    monkeypatch.setattr(evaluation, "_eval_paths_generic", forbidden)
    with pytest.raises(ValueError, match="interpréteur scalaire dépasse le budget"):
        _eval_paths(*args, fallback_budget=guard)


def _evaluate(script, paths, axis, rate, discount):
    steps = len(axis) - 1
    schedule, maturity, payments = _event_schedule(script.events, steps, np.diff(axis),
                                                  horizon=axis[-1], maturity_payment_t=1.30)
    cash, stops = [], []
    pv, *_ = _eval_paths(
        script, paths, steps, 2, paths.shape[-1], np.diff(axis), rate, {}, schedule,
        maturity, {}, False, pay_map=payments,
        pay_df={t: discount(t) for row in payments.values() for t in row},
        mat_pay_t=1.30, mat_pay_df=discount(1.30),
        flows_out=cash, stop_times_out=stops, flows_at_payment=True,
    )
    return pv, cash, stops


def test_coupled_aligned_diffusion_and_exact_event_replay_same_cashflows():
    script = parse_script(_MEMORY_WORST_OF)
    script.events[0].payment_dates = [0.22, 0.74, 1.08]
    rate, maturity = 0.03, 1.27
    marks, atm_knots = [0.31, 0.85], [0.49, 0.93]
    assets = [{"q": 0.01, "dividend_curve": _DIVIDENDS,
               "vol_surface": _surface_segment_vols(0.22, 0.41, middle=atm_knots[0], last=2.)},
              {"q": 0.03,
               "vol_surface": _surface_segment_vols(0.39, 0.14, middle=atm_knots[1], last=2.)}]
    corr = [[1., 0.57], [0.57, 1.]]
    sparse = event_axis(script, maturity, marks=marks)
    fine_steps, fine_intervals = equity_simulation_axis(
        maturity, script, underlyings=assets, additional_dates=[*marks, *atm_knots],
    )
    fine = times(fine_intervals, fine_steps)
    rng = np.random.default_rng(2026)
    coupled = rng.standard_normal((fine_steps, 2, 640))
    chol = cholesky(corr, 2)
    effective_vols = _atm_step_vols(assets, fine_intervals, fine_steps)
    rate_term = _build_rate_term(_YIELD, fine_steps, fine_intervals, rate)
    dense_paths = _simulate_gbm(
        fine_steps, 2, 640, fine_intervals, np.sqrt(fine_intervals), assets,
        rate_term.step_fwd[:, None], chol, coupled, step_vols=effective_vols,
    )
    shared = [int(np.argmin(np.abs(fine - date))) for date in sparse]
    increments = (chol @ coupled) * effective_vols[:, :, None] * np.sqrt(fine_intervals)[:, None, None]
    effective = np.asarray([increments[left:right].sum(axis=0) for left, right in zip(shared, shared[1:])])
    coeff = prepare_event_gbm(assets, corr, rate, sparse, yield_curve=_YIELD, gbm_atm_curve=True)
    sparse_draws = np.linalg.solve(coeff.factors, effective)
    sparse_paths = coeff.paths(sparse_draws)
    np.testing.assert_allclose(dense_paths[shared], sparse_paths, rtol=2e-14, atol=1e-15)
    discount = build_payment_discount(rate, _YIELD, funding_spread=0.015)
    dense_pv, dense_cash, dense_stops = _evaluate(script, dense_paths, fine, rate, discount)
    sparse_pv, sparse_cash, sparse_stops = _evaluate(script, sparse_paths, sparse, rate, discount)
    np.testing.assert_allclose(dense_pv, sparse_pv, rtol=2e-14, atol=1e-15)
    assert 0 < sum(stop < maturity - 1e-10 for stop in dense_stops) < len(dense_cash) == 640
    np.testing.assert_allclose(dense_stops, sparse_stops, atol=1e-14)
    for lhs, rhs in zip(dense_cash, sparse_cash, strict=True):
        np.testing.assert_allclose(lhs, rhs, rtol=2e-14, atol=1e-15)


def test_scenario_repricing_is_batch_invariant_and_reports_draw_counts():
    coeff = prepare_event_gbm([{"sigma": 0.2}, {"sigma": 0.4}], [[1., .6], [.6, 1.]],
                              0.01, [0.31, 0.49, 0.73, 1.51])
    spot = np.array([[0.77, 0.88, 1.22], [1.09, 0.69, 0.89]])
    profile = {}
    batch = event_inner_paths(coeff, spot, 64, 42, 3, [0, 7, 9], profiling=profile)
    subset = event_inner_paths(coeff, spot[:, 1:], 64, 42, 3, [7, 9])
    np.testing.assert_array_equal(batch[:, :, 64:], subset)
    np.testing.assert_array_equal(batch[0], np.repeat(spot, 64, axis=1))
    assert profile["normals"] == 3 * 2 * 3 * 64
    assert profile["rng_s"] > 0 and profile["spots_s"] > 0


@pytest.mark.parametrize("engine,analytic", [("exact_event_gbm", False), ("analytical_repricing", True)])
def test_fan_and_drilldown_agree_with_reset_or_terminal_payoff(engine, analytic):
    source = ("AT 0.21\n  PAY 0.015 \"Coupon contractuel\"\nAT MATURITY\n  PAY MAX(WOF - 0.95, 0.)"
              if analytic else _MEMORY_WORST_OF)
    script = parse_script(source)
    script.events[0].payment_dates = [0.24] if analytic else [0.24, 0.76, 1.10]
    if not analytic:
        script.events[0].window_dates = [[0.17, 0.21], [0.39, 0.73], [1.05, 1.07]]
        script.events[0].reduction = "AVG"
    assets = [{"sigma": 0.28, "q": 0.01, "dividend_curve": _DIVIDENDS}]
    args = (script, assets, [[1.]], 0.03, 1.27, 96.2)
    settings = dict(
        n_outer=24, n_inner=36, mtm_dates=[0.08, 0.22, 0.51, 0.77, 1.27, 1.30],
        maturity_payment_t=1.30, aligned_grid=True, inner_rng="scenario_v1",
        yield_curve=_YIELD, allow_deterministic_curves=True, engine_mode=engine,
        physical_projection={"convention": "risk_premium", "values": [0.02]},
    )
    if not analytic:
        settings["strike_set_t"] = 0.12
    fan = run_mark_to_future(*args, **settings)
    for row in fan["results"]:
        actual = run_mtf_drilldown(*args, row["t"], [1, 5, 17], **settings)
        assert actual["execution"]["engine"] == engine
        assert actual["execution"]["path_grid"] == "contract_observations_and_marks"
        for scenario in actual["scenarios"]:
            i = scenario["id"]
            assert scenario["mtf"] == pytest.approx(row["pvs"][i], abs=0.000051)
            assert scenario["sum_pv"] == pytest.approx(scenario["mtf"], abs=0.000005)
            if row["t"] == 1.27:
                assert all(flow["status"] == "ACQUIRED_UNPAID" for flow in scenario["future_flows"])
            if row["t"] == 1.30:
                assert scenario["mtf"] == 0.
                assert not scenario["future_flows"]
