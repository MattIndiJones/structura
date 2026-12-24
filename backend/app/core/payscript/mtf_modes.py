"""Engine selection and work estimates for the versioned Equity MtF engines."""

import ast
from functools import lru_cache

import numpy as np

from ..compute_budget import ABSOLUTE_WORK_LIMIT, CalculationEstimate, count_compiled_dates, validate_problem_dimensions
from .exact_event_gbm import event_axis, exact_event_rejection, prepare_event_gbm
from .mtf_execution import SCENARIO_INNER_RNG, WORKER_RESIDENT_ALLOWANCE_BYTES, mtf_result_bytes


LEGACY = "legacy_full_grid_mc"
EVENT = "exact_event_gbm"
ANALYTICAL = "analytical_repricing"
EVENT_ENGINE_VERSION = "equity-event-v1"
EVENT_BATCH_PATHS = 100_000
EVENT_BATCH_BYTES = 192 * 1024**2
EVENT_WORKSPACE_ARRAYS = 12


def select_mtf_mode(engine_mode, script, model, underlyings, r, maturity, user_params, *,
                    state=None, barrier_monitoring="weekly", sigma_r=0., gbm_atm_curve=False,
                    yield_curve=None, strike_set_t=None, maturity_payment_t=None,
                    inner_rng=SCENARIO_INNER_RNG):
    if engine_mode in (None, LEGACY):
        return LEGACY, None, None
    if engine_mode not in ("auto", EVENT, ANALYTICAL):
        raise ValueError("Moteur Mark to Future inconnu.")
    reason = exact_event_rejection(script, model, underlyings,
                                   barrier_monitoring=barrier_monitoring, sigma_r=sigma_r)
    if reason is None and engine_mode in ("auto", ANALYTICAL):
        from .mtf_analytical import prepare_analytical_repricing

        plan, analytical_reason = prepare_analytical_repricing(
            script, maturity, user_params, underlyings, model=model, strike_set_t=strike_set_t,
            maturity_payment_t=maturity_payment_t, gbm_atm_curve=gbm_atm_curve,
            yield_curve=yield_curve, r=r, state=state,
            barrier_monitoring=barrier_monitoring, sigma_r=sigma_r)
        if plan is not None:
            return ANALYTICAL, None, plan
        if engine_mode == ANALYTICAL:
            raise ValueError(analytical_reason or "Payoff non qualifié pour la valorisation analytique.")
    if reason is None and inner_rng != SCENARIO_INNER_RNG:
        reason = "La diffusion événementielle exige la convention de tirages scenario_v1."
    if reason is None:
        return EVENT, analytical_reason if engine_mode == "auto" else None, None
    if engine_mode != "auto":
        raise ValueError(reason)
    return LEGACY, reason, None


def _event_outer_paths(script, underlyings, corr, r, maturity, marks, n_outer, seed, spot, *,
                       gbm_atm_curve=False, yield_curve=None, strike_set_t=None, physical_projection=None,
                       diagnostics=None):
    axis = event_axis(script, maturity, marks=marks, strike_set_t=strike_set_t)
    coefficients = prepare_event_gbm(underlyings, corr, r, axis, gbm_atm_curve=gbm_atm_curve,
                                     yield_curve=yield_curve, physical_projection=physical_projection)
    if diagnostics is not None:
        diagnostics["effective_underlying_correlations"] = coefficients.effective_correlation.tolist()
        if coefficients.correlation_report:
            diagnostics["correlation_repair"] = coefficients.correlation_report
    normals = np.random.default_rng(seed).standard_normal((len(axis) - 1, len(underlyings), n_outer))
    return coefficients.paths(normals, spot, consume_normals=True), np.diff(axis)


def event_outer_per_batch(n_inner, steps, assets):
    bytes_per_scenario = n_inner * (steps + 1) * assets * 8 * EVENT_WORKSPACE_ARRAYS
    return max(1, min(EVENT_BATCH_PATHS // n_inner, EVENT_BATCH_BYTES // bytes_per_scenario))


@lru_cache(maxsize=256)
def _function_complexity(function):
    ast_body = getattr(function, "payoff_ast", ())
    # 80 expression/statement nodes cover one Athena observation program.
    # Above this scale, charge proportional work for larger blocks.
    count = sum(isinstance(node, (ast.stmt, ast.expr)) for stmt in ast_body for node in ast.walk(stmt))
    return max(1., count / 80.)


def _payoff_work(occurrences, initializer, steps, assets, *, scalar=False):
    functions = [initializer] if initializer is not None else []
    functions.extend(occurrences)
    if scalar or any(getattr(fn, "batch_program", None) is None for fn in functions):
        return 4. * sum(map(_function_complexity, functions)) + steps * assets
    return .6 * sum(map(_function_complexity, functions))


def _payoff_occurrences(script, maturity, mark=None):
    for event in script.events:
        if event.type == "AT_MATURITY":
            yield event.fn
        else:
            for time in event.dates:
                if time <= maturity + 1e-6 and (mark is None or time > mark + 1e-12):
                    yield event.fn


class EventScalarFallbackBudget:
    """Meter scalar fallback before the interpreter processes an unexpected batch."""

    def __init__(self, planned_work):
        self.planned_work = planned_work
        self.additional_work = 0.

    def __call__(self, args):
        script, steps, assets, count = (args[key] for key in ("script", "ts", "n", "N"))
        occurrences = [event.fn for group in args["step_map"].values() for event in group]
        occurrences.extend(event.fn for event in args["mat_events"])
        baseline = _payoff_work(occurrences, script.init_fn, steps, assets)
        scalar = _payoff_work(occurrences, script.init_fn, steps, assets, scalar=True)
        self.additional_work += (scalar - baseline) * count
        if self.planned_work + self.additional_work > ABSOLUTE_WORK_LIMIT:
            raise ValueError(
                "La reprise par l’interpréteur scalaire dépasse le budget du Mark to Future. "
                "Réduisez les trajectoires ou le nombre de dates.")


def estimate_event_fan(script, maturity, underlyings, marks, n_outer, n_inner, mode, *,
                       strike_set_t=None, initial_flow_count=0, reference_paths=0, antithetic=False,
                       reference_marks=(), drilldown_counts=None):
    assets = len(underlyings)
    validate_problem_dimensions(maturity, assets)
    observations = count_compiled_dates(script)
    outer_steps = len(event_axis(script, maturity, marks=marks, strike_set_t=strike_set_t)) - 1
    diffusion_weight = assets + .5 * assets * (assets - 1)
    whole_payoff = list(_payoff_occurrences(script, maturity))
    replay_cost = _payoff_work(whole_payoff, script.init_fn, outer_steps, assets, scalar=True)
    work = n_outer * (outer_steps * diffusion_weight + len(marks) * replay_cost)
    max_inner = 0
    for mark in marks:
        paths = n_outer if drilldown_counts is None else drilldown_counts.get(mark, 0)
        if mark >= maturity - 1e-9 or not paths:
            continue
        remaining_steps = len(event_axis(script, maturity, start=mark, strike_set_t=strike_set_t)) - 1
        if mode == ANALYTICAL:
            work += paths * (10 + 3 * observations)
            continue
        steps = remaining_steps + 1
        continuation = _payoff_occurrences(script, maturity, mark)
        payoff_cost = _payoff_work(continuation, script.init_fn, remaining_steps, assets,
                                   scalar=drilldown_counts is not None)
        work += paths * n_inner * (remaining_steps * diffusion_weight + payoff_cost + .06)
        batch_paths = n_inner * min(paths, event_outer_per_batch(n_inner, remaining_steps, assets))
        max_inner = max(max_inner, steps * assets * batch_paths * 8 * EVENT_WORKSPACE_ARRAYS)
    reference_steps = len(event_axis(script, maturity, marks=reference_marks, strike_set_t=strike_set_t)) - 1
    reference_count = reference_paths * (2 if antithetic else 1)
    reference_cost = _payoff_work(whole_payoff, script.init_fn, reference_steps, assets)
    work += reference_count * (reference_steps * diffusion_weight + reference_cost)
    # P0 and the fan run sequentially. Budget for the larger peak, including
    # dated cash-flow ledgers, temporary tensors and output serialization.
    reference_bytes = (reference_steps + 1) * assets * reference_count * 8 * EVENT_WORKSPACE_ARRAYS
    replay_bytes = (outer_steps + 1) * assets * n_outer * 8 * 10
    result_bytes = mtf_result_bytes(n_outer, len(marks), observations + initial_flow_count)
    peak = WORKER_RESIDENT_ALLOWANCE_BYTES + max(reference_bytes, replay_bytes + max_inner + result_bytes)
    return CalculationEstimate("mark_to_future_" + mode, maturity, outer_steps, assets, n_outer,
                               len(marks), observations, int(work), peak, ())
