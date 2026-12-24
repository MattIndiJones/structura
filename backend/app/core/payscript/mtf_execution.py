"""Resource and random-stream conventions for the Equity MtF worker."""
from dataclasses import replace

import numpy as np

from ..compute_budget import count_compiled_dates, estimate_mc
from .mc_axis import equity_simulation_axis


LEGACY_INNER_RNG = "legacy_chunk_v1"
SCENARIO_INNER_RNG = "scenario_v1"
MTF_MAX_BATCH = 20_000
TARGET_INNER_BATCH_BYTES = 192 * 1024**2
TARGET_REFERENCE_STATE_BYTES = 128 * 1024**2
WORKER_RESIDENT_ALLOWANCE_BYTES = 160 * 1024**2


def estimate_legacy_reference(script, context, additional_dates):
    """Budget the dense draws/diffusion and the bounded PayScript workspace separately."""
    assets = len(context.underlyings)
    steps, _ = equity_simulation_axis(
        context.T, script, underlyings=context.underlyings, strike_set_t=context.strike_set_t,
        additional_dates=additional_dates, steps_per_year=context.steps_per_year)
    estimate = estimate_mc(
        operation="mark_to_future_reference", maturity_years=context.T, simulation_steps=steps,
        steps_per_year=context.steps_per_year, underlyings=assets, paths=context.N, model=context.model,
        antithetic=context.antithetic, expanded_dates=count_compiled_dates(script))
    path_bytes = (steps + 1) * assets * 8
    # Running extrema, log returns and their temporaries are computed only for
    # the current slice. The same seed, normal tensors and path order are used.
    workspace_per_path = 12 * path_bytes
    batch_paths = min(context.N, max(1, TARGET_REFERENCE_STATE_BYTES // workspace_per_path))
    dense_bytes = path_bytes * context.N
    stochastic_vol = context.model in {"heston", "sabr", "lsv"}
    # GBM uses whole-grid temporaries for cumulative log returns. The other
    # models keep per-step scratch and may retain a second Brownian family.
    diffusion_bytes = 6 * dense_bytes
    if context.model != "constant":
        diffusion_bytes += 64 * assets * context.N * 8
    saved_windows = sum(len(event.window_dates or ()) for event in script.events if event.reduction)
    saved_windows += bool(script.strike_fix_reduction)
    fixing_bytes = saved_windows * assets * context.N * 8
    retained = (3 if stochastic_vol else 2) * dense_bytes + fixing_bytes
    # A long observation window can temporarily select one more dense tensor.
    observation_bytes = retained + dense_bytes
    payoff_bytes = retained + workspace_per_path * batch_paths
    # Include retained lists of base/antithetic payoffs, stop times and summaries.
    peak = WORKER_RESIDENT_ALLOWANCE_BYTES + 384 * context.N + max(diffusion_bytes, observation_bytes, payoff_bytes)
    return replace(estimate, estimated_peak_bytes=peak), batch_paths


def _slice_paths(value, selection, common_rank):
    if value is not None and np.ndim(value) > common_rank:
        return np.asarray(value)[..., selection]
    return value


def evaluate_legacy_reference(script, S, ts, n, N, dt, r_eff, user_params,
                              step_map, mat_events, flux_map, *, batch_paths, **kwargs):
    """Evaluate views of the original paths in order, preserving scalar sums."""
    from .evaluation import _eval_paths

    args = (dt, r_eff, user_params, step_map, mat_events, flux_map)
    if N <= batch_paths:
        return _eval_paths(script, S, ts, n, N, *args, **kwargs)

    path_axes = {
        "df_arr": 1, "mat_pay_df": 0, "bridge_min": 2, "bridge_max": 2,
        "wof_min_init": 0, "bof_max_init": 0, "wof_max_init": 0, "wof0_init": 0,
        "s_min_init": 1, "s_max_init": 1, "s_prev_init": 1, "reference_spots": 1,
        "index_offset": 0, "accum_init": 0,
    }
    payoffs, undiscounted = [], []
    for start in range(0, N, batch_paths):
        cursor = slice(start, min(start + batch_paths, N))
        options = {
            key: _slice_paths(value, cursor, path_axes[key]) if key in path_axes else value
            for key, value in kwargs.items()
        }
        if options.get("pay_df"):
            options["pay_df"] = {key: _slice_paths(value, cursor, 0) for key, value in options["pay_df"].items()}
        if options.get("lvl_map"):
            options["lvl_map"] = {
                step: _slice_paths(values, cursor, 1) if step == "__initial_ratio" else
                [_slice_paths(value, cursor, 1) for value in values]
                for step, values in options["lvl_map"].items()
            }
        if options.get("realvol_state_init"):
            options["realvol_state_init"] = {
                key: _slice_paths(value, cursor, 0) for key, value in options["realvol_state_init"].items()
            }
        if isinstance(options.get("memo_init"), (list, tuple)):
            options["memo_init"] = options["memo_init"][cursor]
        batch, raw = _eval_paths(script, S[..., cursor], ts, n, cursor.stop - start, *args, **options)
        payoffs.extend(batch)
        undiscounted.extend(raw)
    return payoffs, undiscounted


def mtf_outer_per_batch(n_inner, steps, assets, model, inner_rng):
    if inner_rng == LEGACY_INNER_RNG:
        return max(1, MTF_MAX_BATCH // n_inner)
    if inner_rng != SCENARIO_INNER_RNG:
        raise ValueError("Convention de tirages inner inconnue.")
    # Estimate dense shocks, diffusion, extrema and temporary evaluation arrays.
    # Reserve additional working space on stochastic-variance paths.
    arrays = 7 if model in {"heston", "sabr", "lsv"} else 6
    bytes_per_scenario = n_inner * max(1, steps + 1) * assets * 8 * arrays
    return max(1, min(MTF_MAX_BATCH // n_inner, TARGET_INNER_BATCH_BYTES // bytes_per_scenario))


def scenario_normal_draws(seed, mark_index, positions, n_inner, n_steps, n_assets, family):
    """Keep each continuation independent of batching and of terminated neighbours."""
    shocks = np.empty((n_steps, n_assets, len(positions) * n_inner))
    for batch_index, scenario in enumerate(positions):
        rng = np.random.default_rng(np.random.SeedSequence(
            [int(seed), 0x4D7446, int(mark_index), int(scenario), int(family)],
        ))
        left = batch_index * n_inner
        # A given checkpoint's seed belongs to this scenario and Brownian family.
        shocks[:, :, left:left + n_inner] = rng.standard_normal((n_steps, n_assets, n_inner))
    return shocks


def mtf_result_bytes(n_outer, n_marks, observations):
    """Include returned per-scenario marks and repeated dated cash-flow rows."""
    return n_marks * n_outer * (448 + 224 * observations)


def estimate_scenario_fan(script, maturity, underlyings, model, intervals, marks, n_outer, n_inner,
                          *, initial_flow_count=0):
    """Conservative work before paths are simulated, without assuming early recalls."""
    intervals = np.asarray(intervals, dtype=float)
    steps = len(intervals)
    axis = np.r_[0., np.cumsum(intervals)]
    n_assets = len(underlyings)
    observations = count_compiled_dates(script)
    outer = estimate_mc(operation="mark_to_future_outer", maturity_years=maturity,
                        underlyings=n_assets, paths=n_outer, model=model, antithetic=False,
                        expanded_dates=observations, simulation_steps=steps)
    largest_inner = 0
    work = outer.work_units
    structural_dates = np.asarray([d for event in script.events for d in (event.dates or ())])
    for mark in marks:
        step = min(steps, int(np.searchsorted(axis, mark - 1e-10)))
        # Outer replay uses path history to this mark, including for settled claims.
        work += n_outer * (step * n_assets + 4 * observations)
        if mark >= maturity - 1e-9:
            continue
        remaining_steps = steps - step
        future_events = int(np.count_nonzero(structural_dates > mark + 1e-9)) + len(script.events)
        batch_outer = min(n_outer, mtf_outer_per_batch(n_inner, remaining_steps, n_assets, model, SCENARIO_INNER_RNG))
        batch_paths = n_inner * batch_outer
        dense_bytes = (remaining_steps + 1) * n_assets * batch_paths * 8
        largest_inner = max(largest_inner, dense_bytes * (7 if model in {"heston", "sabr", "lsv"} else 6))
        work += n_outer * n_inner * (remaining_steps * n_assets
                                    * {"heston": 2, "sabr": 2, "localvol": 2.5, "lsv": 3.5}.get(model, 1)
                                    + 4 * future_events)
    # Include retained scenario arrays and an allowance for serializing repeated
    # dated cash-flow rows. No gain from recall is deducted in the estimate.
    result_bytes = mtf_result_bytes(n_outer, len(marks), observations + initial_flow_count)
    # Outer replay keeps run-long spot arrays, rebased paths, extrema,
    # observations and contractual state alongside the next inner batch.
    # Ordinary single-run simulation estimates omit this workspace and the
    # loaded worker. Size them separately, using the long-fan measurements.
    replay_arrays = 12 if model in {"heston", "sabr", "lsv"} else 10
    replay_bytes = (steps + 1) * n_assets * n_outer * 8 * replay_arrays
    peak_bytes = WORKER_RESIDENT_ALLOWANCE_BYTES + max(replay_bytes, outer.estimated_peak_bytes)
    return replace(outer, operation="mark_to_future", work_units=int(work),
                   estimated_peak_bytes=peak_bytes + largest_inner + result_bytes)
