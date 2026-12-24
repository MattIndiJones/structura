"""Independent time-zero risk-neutral reference on the certified GBM grid."""

import numpy as np

from ...payscript.evaluation import _eval_paths, _rangs_observation
from ...payscript.exact_event_gbm import event_axis, prepare_event_gbm
from ...payscript.mark_to_future import _mtf_discount, _mtf_forward_step, _mtf_observed_paths, _mtf_payment_args
from ...payscript.mc_axis import _event_schedule
from ...payscript.mtf_modes import EVENT_ENGINE_VERSION


def event_reference(ctx, script, seed, marks, unpaid, *, fallback_budget=None):
    axis = event_axis(script, ctx.T, marks=marks, strike_set_t=ctx.strike_set_t)
    dt = np.diff(axis)
    steps = len(dt)
    assets = len(ctx.underlyings)
    normals = np.random.default_rng(seed).standard_normal((steps, assets, ctx.N))
    coefficients = prepare_event_gbm(ctx.underlyings, ctx.corr_matrix, ctx.r, axis,
                                     yield_curve=ctx.yield_curve, gbm_atm_curve=ctx.gbm_atm_curve)
    inherited = dict(ctx.state or {})
    spot = inherited.pop("spot_mult", None)
    inherited.pop("spot_base", None)
    fix_state = inherited.pop("fix_state_init", None)
    strike_step = _mtf_forward_step(script, ctx.strike_set_t, ctx.T, dt, aligned_grid=True, model=ctx.model)
    step_map, maturity, _ = _event_schedule(script.events, steps, dt, horizon=ctx.T)
    payment = _mtf_payment_args(script, step_map, ctx.T, ctx.maturity_payment_t, dt, ctx.r,
                               discount=_mtf_discount(ctx.r, ctx.yield_curve))

    def evaluate(shocks):
        paths = coefficients.paths(shocks, spot)
        paths, levels, references = _mtf_observed_paths(
            script, paths, dt, step_map, ctx.underlyings, fix_state=fix_state, strike_step=strike_step)
        values, _ = _eval_paths(
            script, paths, steps, assets, ctx.N, dt, ctx.r, ctx.user_params,
            step_map, maturity, {}, record=False, lvl_map=levels, reference_spots=references,
            state_start_step=strike_step, rank_map=_rangs_observation(step_map, dt),
            fallback_budget=fallback_budget, **payment, **inherited)
        return np.asarray(values, dtype=np.float64)

    values = evaluate(normals)
    if ctx.antithetic:
        np.negative(normals, out=normals)
        values = (values + evaluate(normals)) * .5
    price = float(values.mean()) + unpaid
    half_width = 1.96 * float(values.std(ddof=1)) / np.sqrt(ctx.N)
    return dict(price=price, ic95=[price - half_width, price + half_width],
                time_axis=dict(steps=steps, grid_times=axis.tolist()),
                reference_engine=EVENT_ENGINE_VERSION, normals=int(normals.size))
