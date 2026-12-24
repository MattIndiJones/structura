"""Resource and random-stream conventions for the Equity MtF worker."""
from dataclasses import replace

import numpy as np

from ..compute_budget import count_compiled_dates, estimate_mc


LEGACY_INNER_RNG = "legacy_chunk_v1"
SCENARIO_INNER_RNG = "scenario_v1"
MTF_MAX_BATCH = 20_000
TARGET_INNER_BATCH_BYTES = 192 * 1024**2
WORKER_RESIDENT_ALLOWANCE_BYTES = 160 * 1024**2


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
