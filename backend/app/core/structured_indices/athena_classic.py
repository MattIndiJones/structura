"""Projection of the approved single-name Athena on existing Monte Carlo paths.

This path only serves the structured-indices price, confidence interval and
next-call analytics. PayScript owns the time grid, levels, ranks and discounts.
"""
from functools import partial

import numpy as np

from ..payscript.evaluation import _eval_paths
from ..payscript.mc_axis import _event_times
from ..payscript.qualification import APPROVED_SOURCES
from .schemas import ATHENA_TEMPLATE_VERSION


# Pin the exact code as well as its approval. A new approved script still
# requires its own parity tests before it can use this projection.
_SOURCE = "e072633239f8e58d37ee96ec7bd716a76c7152fff8d5de7f141a6d97a104f9eb"


def classic_evaluator(terms, pricing, source_hash, barrier_paths=None):
    if (terms.fx_mode is None and terms.payoff_version == ATHENA_TEMPLATE_VERSION
            and source_hash == _SOURCE == APPROVED_SOURCES["autocall_athena"]):
        if barrier_paths is not None:
            # At issuance the requested model only affects the simulated levels.
            return partial(_classic_paths, barrier_paths=barrier_paths)
        if pricing.model == "constant" and len(terms.observations) <= 4:
            return _classic_paths
    return None


def _classic_paths(script, S, ts, n, N, dt, r_eff, user_params, step_map, mat_events, flux_map, *,
                   barrier_paths=None, **options):
    """First call takes precedence over protection on the final observation."""
    steps = sorted(step_map)
    ranks = options["rank_map"]
    payments = options["pay_map"]
    discounts = options["pay_df"]
    # A residual script can start at any contractual rank. Its two last
    # occurrences are the call test then the terminal protection at the same time.
    if (n != 1 or mat_events or not steps or steps[-1] != ts or (barrier_paths is None and len(steps) > 4)
            or script.init_fn or script.strike_fix_dates or len(script.events) != 2
            or any(len(step_map[k]) != (2 if k == ts else 1)
                   or step_map[k][0].fn is not script.events[0].fn
                   or ranks[k][0] is None or any(level is not None for level in options["lvl_map"][k])
                   or any(t is None or np.ndim(discounts[t]) for t in payments[k]) for k in steps)
            or step_map[ts][1].fn is not script.events[1].fn
            or payments[ts][0] != payments[ts][1]
            or isinstance(options.get("memo_init"), (list, tuple))
            or set(options.get("memo_init") or {}).intersection(user_params)):
        return _eval_paths(script, S, ts, n, N, dt, r_eff, user_params, step_map, mat_events, flux_map, **options)

    # Keep only observation levels, never the full simulation tensor, across
    # barrier trials. A fresh request owns the list and both antithetic legs.
    levels = {k: S[k, 0] if barrier_paths is None else S[k, 0].copy() for k in steps}
    project = partial(_project, N, ts, levels, step_map, ranks, _event_times(step_map, dt),
                      payments, discounts, options["pv_rebase"])
    if barrier_paths is not None:
        barrier_paths.append(project)
    return project(user_params, flux_map), None


def _project(N, ts, levels, step_map, ranks, times, payments, discounts, rebase, user_params, flux_map=None):
    alive = np.ones(N, dtype=bool)
    pv = np.zeros(N)
    for k, spot in levels.items():
        called = alive & (spot >= user_params["M_AC_BAR"])
        if called.any():
            _flows(step_map[k][0], spot, called, ranks[k][0], user_params, times[k][0],
                   payments[k][0], discounts, rebase, pv, flux_map)
            alive[called] = False
        if not alive.any():
            break
        if k == ts:
            level = spot[alive]
            loss = -(level < user_params["M_KI_BAR"]).astype(float) * np.maximum(1 - level, 0)
            _flows(step_map[k][1], spot, alive, ranks[k][1], user_params, times[k][1],
                   payments[k][1], discounts, rebase, pv, flux_map, loss=loss)
    return pv


def _flows(event, spot, mask, rank, params, when, payment, discounts, rebase, pv, flux_map, *, loss=None):
    # All called paths at a given rank share the same coupon and principal.
    # Run the actual compiled block once for these amounts and the source leg
    # identifiers. Only the terminal short put varies across surviving paths.
    indices = np.flatnonzero(mask)
    context = {"done": False, "memo": dict(params), "spots": [spot[indices[0]]], "index": rank, "t": when}
    state = {"flows": [], "done": False}
    event.fn(context, state)
    discount = discounts[payment] * rebase
    for i, flow in enumerate(state["flows"]):
        amounts = loss if loss is not None and i == 1 else np.full(len(indices), flow["v"], dtype=float)
        discounted = amounts * discount
        pv[indices] += discounted
        if flux_map is None:
            continue
        # The scalar evaluator adds in path order, never using a pairwise sum.
        key = f"{when:.6f}|{flow['lbl']}|{flow['leg']}|{payment}"
        flux_map[key] = {"t": when, "lbl": flow["lbl"], "n": int(np.count_nonzero(amounts)),
                         "sum": np.add.accumulate(amounts)[-1], "pv": np.add.accumulate(discounted)[-1],
                         "t_pay": payment}
