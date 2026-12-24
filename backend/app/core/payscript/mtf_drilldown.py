"""Mark-to-Future drill-down on one date: flows, observations and barriers.

Split out of engine.py on 18/11/2026; engine.py re-exports every name.
"""
from __future__ import annotations

import math
import numpy as np
import time
from ..compute_budget import ABSOLUTE_WORK_LIMIT, WORKER_MEMORY_LIMIT_BYTES, count_compiled_dates, ensure_budget, estimate_mc_batch
from ..simulation_grid import grid_frequency, with_simulation_grid
from .parser import CompiledScript
from .time_grid import durations as _durations, step_at as _step_at, time_at as _time_at, times as _times
from .diffusion import _atm_step_vols, _local_vol_at_spot, cholesky, validate_model
from .evaluation import _basket_references, _eval_paths, _fusionner_realise, _rangs_observation
from .exact_event_gbm import event_axis, event_inner_paths, prepare_event_gbm
from .mark_to_future import (
    MTF_MAX_BATCH, _exact_mtf_residual, _mtf_claim_rows, _mtf_discount, _mtf_forward_step,
    _mtf_inner_paths, _mtf_known_only_row, _mtf_market_terms, _mtf_observed_paths,
    _mtf_outer_state, _mtf_payment_args,
    _mtf_realized_fix, _mtf_reject_unsupported, _mtf_releves_realises, _mtf_replay,
    _record_mtf_wing_use, _scenario_realise, mtf_date_grid, mtf_simulation_axis,
)
from .mc_axis import SY, _event_schedule
from .mtf_diagnostics import PhysicalProjection
from .mtf_execution import LEGACY_INNER_RNG, SCENARIO_INNER_RNG
from .mtf_modes import EVENT_ENGINE_VERSION, LEGACY, _event_outer_paths, estimate_event_fan, select_mtf_mode


# ── Analytics: Mark-to-Future drill-down ────────────────────────────
#
# "Why is P05 at 47%?" is not answerable from a fan chart. This reopens one
# mark date and hands back, for a handful of named scenarios, everything that
# produced their number: the market path that got there, what the contract had
# already paid, what it is expected to pay next and with what probability, the
# discount factor on each of those flows, and the payments along that
# trajectory from the valuation origin onward.
#
# The fan and drill-down use the same outer axis and the same inner random
# stream for each mark and scenario. Keeping the engine and stream version
# allows the detailed cash flows to reconcile to the corresponding fan value.

def _mtf_flux_rows(flux_map: dict, n_paths: int, t0: float, *, r: float,
                   discount=None) -> list[dict]:
    """Turn a flux_map (aggregated over the inner paths of ONE outer scenario)
    into the expected-cash-flow table behind a mark.

    Per (date, label): probability of firing, expected amount, contractual discount
    factor and present value. Summing `pv` reconstructs the mark — that identity
    is returned as a check rather than asserted, so a caller can display the
    residual instead of the engine hiding it."""
    rows = []
    for v in flux_map.values():
        n_fire, tot, pv = v["n"], v["sum"], v["pv"]
        payment_years = v.get("t_pay", v["t"])
        payment_t = t0 + payment_years
        df = math.exp(-r * payment_years) if discount is None else discount(t0, payment_t)
        rows.append({
            "t": round(payment_years, 6),
            "t_abs": round(payment_t, 6),
            "observation_t": t0 + v["t"], "payment_t": payment_t,
            "status": 'CONDITIONAL',
            "lbl": v["lbl"],
            "proba": round(n_fire / n_paths * 100, 3),   # % des chemins internes
            "e_amount": round(tot / n_paths * 100, 6),   # espérance, % du nominal
            "amount_if_fires": round(tot / n_fire * 100, 6) if n_fire else 0.0,
            "df": round(df, 6),
            "pv": round(pv / n_paths * 100, 6),          # contribution au mark
        })
    rows.sort(key=lambda x: (x["t"], x["lbl"]))
    return rows


def _mtf_observations(script: CompiledScript, wof_path: np.ndarray, ts_full: int,
                      step_k: int, stop_step: int | None,
                      fired: dict[int, list], dt=1.0 / SY) -> list[dict]:
    """Observation calendar of one trajectory, with its status at each date.

    `vivant` before the stop, `rappelé` at the stop itself, `éteint` after it —
    an observation the contract never reached is not a missing row, it is a row
    that says the product was already gone."""
    steps = sorted({max(1, _step_at(dt, d))
                    for ev in script.events if ev.type == "AT" for d in ev.dates})
    if any(ev.type == "AT_MATURITY" for ev in script.events) and ts_full not in steps:
        steps.append(ts_full)
    out = []
    for s in steps:
        if stop_step is None or s < stop_step:
            status = "vivant"
        elif s == stop_step:
            status = "rappelé" if s < ts_full else "maturité"
        else:
            status = "éteint"
        out.append({
            "step": int(s),
            "t": round(_time_at(dt, s), 6),
            "wof": round(float(wof_path[s - 1]), 6),
            "past": bool(s <= step_k),
            "status": status,
            "flows": fired.get(s, []),
        })
    return out


def _mtf_barriers(script: CompiledScript, source: str, user_params: dict) -> list[dict]:
    """Levels the script actually COMPARES an observable against.

    Derived from the script text by the same static analysis the M_ watchlist
    uses (_analyze_monitors), applied to every PARAM rather than only the
    M_-prefixed ones. A PARAM that is never compared to WOF/BOF/S[i] — a coupon
    rate, a participation — comes back with observable None and is dropped:
    guessing "which PARAM is a barrier" from its value would put CPN = 8% next
    to PDI = 60% and call both barriers."""
    from .parser import _analyze_monitors
    names = [p.name for p in script.params]
    if not names:
        return []
    out = []
    for mon in _analyze_monitors(source, names):
        if not mon["observable"]:
            continue
        p = next(p for p in script.params if p.name == mon["name"])
        lvl = user_params.get(p.name, p.stored_val)
        try:
            lvl = float(lvl)
        except (TypeError, ValueError):
            continue          # PARAM() en tableau : pas un niveau unique
        out.append({"name": p.name, "level": round(lvl, 6), "is_pct": bool(p.is_pct),
                    "observable": mon["observable"], "direction": mon["direction"],
                    "desc": p.desc})
    return out


def _mtf_mark_index(dates, mark):
    index = min(range(len(dates)), key=lambda i: abs(dates[i] - mark), default=None)
    if index is None or not abs(dates[index] - mark) < 1e-6:
        raise ValueError(
            f"La date {mark} ne figure pas dans la grille de l'éventail {dates}. "
            "Le tirage interne dépend du rang de la date. Demandez une date de la grille."
        )
    return index


def mtf_drilldown_budget(script, maturity, underlyings, model, dates, mark, n_outer, n_inner,
                         scenario_ids, *, aligned_grid=False, strike_set_t=None,
                         initial_terminated=False, simulation_steps=None, diffusion_knots=(),
                         inner_rng=LEGACY_INNER_RNG, engine_mode=None, initial_flow_count=0):
    """Estimate the outer replay and needed inner batches for API and engine."""
    mark = dates[_mtf_mark_index(dates, mark)]
    if initial_terminated:
        return None
    valid_ids = {i for i in scenario_ids if 0 <= i < n_outer}
    if engine_mode not in (None, LEGACY):
        return estimate_event_fan(
            script, maturity, underlyings, dates, n_outer, n_inner, engine_mode,
            strike_set_t=strike_set_t, initial_flow_count=initial_flow_count,
            drilldown_counts={mark: len(valid_ids)},
        )
    if simulation_steps is None:
        simulation_steps, _ = mtf_simulation_axis(
            script, maturity, dates, aligned_grid, strike_set_t=strike_set_t, underlyings=underlyings,
            diffusion_knots=diffusion_knots)
    chunk_paths = []
    if mark < maturity - 1e-9 and inner_rng == SCENARIO_INNER_RNG:
        chunk_paths = [n_inner] * len(valid_ids)
    elif mark < maturity - 1e-9:
        outer_per_chunk = max(1, MTF_MAX_BATCH // n_inner)
        starts = {(i // outer_per_chunk) * outer_per_chunk for i in valid_ids}
        chunk_paths = [(min(n_outer, start + outer_per_chunk) - start) * n_inner for start in starts]
    peak_paths = max([n_outer, *chunk_paths])
    return estimate_mc_batch(
        operation="mark_to_future_drilldown",
        simulation_steps=simulation_steps,
        maturity_years=maturity,
        underlyings=len(underlyings),
        paths_per_run=peak_paths,
        total_runs=(n_outer + sum(chunk_paths)) / peak_paths,
        model=model,
        antithetic=False,
        expanded_dates=count_compiled_dates(script),
    )


def _mtf_mark_volatility(model, underlying, asset, step, scenario, spot, factors, step_vols,
                         local_grid, local_vol_anchor):
    if model == 'constant':
        return (underlying.get('sigma', .20), 'constant') if step_vols is None else (
            float(step_vols[step, asset]), 'forward_atm')
    if model == 'heston':
        return float(np.sqrt(max(factors[step, asset, scenario], 0.))), 'spot_variance_state'
    if model == 'sabr':
        alpha = factors[step, asset, scenario]
        beta = underlying.get('beta', 1.)
        vol = alpha if abs(beta - 1.) < 1e-4 else alpha * max(spot, 1e-8)**(beta-1.)
        return float(np.clip(vol, .001, 3.)), 'sabr_cev'
    if model in {'localvol', 'lsv'} and local_grid is not None:
        grids, nodes, log_min, log_max = local_grid[:4]
        coord = spot if local_vol_anchor is None else spot / local_vol_anchor[asset]
        log_step = (log_max-log_min) / (nodes-1)
        if model == 'localvol':
            return float(_local_vol_at_spot(coord, grids[asset][step], log_min, log_step)), 'dupire_grid'
        leverage = _local_vol_at_spot(coord, local_grid[4][asset][step], log_min, log_step)
        vol = leverage * np.sqrt(max(factors[step, asset, scenario], 0.))
        return float(np.clip(vol, .001, 3.)), 'lsv_effective'
    return None, None


def _mtf_mark_payment(maturity, maturity_payment_t, mark, r, discount):
    payment = maturity if maturity_payment_t is None else maturity_payment_t
    fields = dict(remaining_maturity_years=max(maturity-mark, 0.), maturity_payment_t=payment,
                  maturity_payment_discount_factor=None)
    if payment > mark + 1e-9:
        fields['maturity_payment_discount_factor'] = (
            float(np.exp(-r*(payment-mark))) if discount is None else discount(mark, payment))
    return fields


@with_simulation_grid
def run_mtf_drilldown(script: CompiledScript,
                      underlyings,
                      corr_matrix,
                      r: float,
                      T_max: float,
                      main_price: float,
                      t0: float,
                      scenario_ids: list[int],
                      labels: list[str] | None = None,
                      script_source: str = "",
                      model: str = "constant",
                      n_outer: int = 200,
                      n_inner: int = 500,
                      n_dates: int = 5,
                      seed: int = 42,
                      user_params=None,
                      barrier_monitoring: str = "weekly",
                      mtm_dates: list[float] | None = None,
                      yield_curve=None,
                      sigma_r: float = 0.0,
                      max_scenarios: int = 12, state=None, maturity_payment_t=None,
                      initial_flows=None, initial_terminated=False, aligned_grid=False,
                      gbm_atm_curve=False, lsv_leverage=None, local_vol_anchor=None,
                      strike_set_t: float | None = None, *,
                      initial_recalled: bool = True, initial_stop_t: float = 0.,
                      allow_deterministic_curves=False, physical_projection=None, wing_policy=None,
                      diffusion_knots=(), inner_rng=LEGACY_INNER_RNG, engine_mode=None) -> dict:
    """Full explain of a handful of outer scenarios at one Mark-to-Future date.

    `scenario_ids` are indices into the fan's `pvs` / `alive` arrays. The date
    grid arguments (n_dates / mtm_dates) must match the run being explained:
    they fix the date index k, which keys the inner random draws. Get them wrong
    and the marks come back plausible and slightly different — the one failure
    mode this whole design exists to prevent, so the grid is echoed back in the
    response for the caller to check against the fan it came from."""
    _mtf_reject_unsupported(model, barrier_monitoring, yield_curve, sigma_r,
                            underlyings, aligned_grid=aligned_grid,
                            allow_deterministic_curves=allow_deterministic_curves)
    if aligned_grid:
        validate_model(model, underlyings)
    projection = None
    if physical_projection is not None:
        if not aligned_grid:
            raise ValueError("La projection P/Q exige les scénarios extérieurs du Pricer.")
        projection = PhysicalProjection.model_validate(physical_projection)
        projection.validate_market(model, underlyings)
    projection_info = dict(projection_measure="P/Q" if projection else "Q/Q")
    if projection:
        projection_info['physical_projection'] = projection.disclosure(model, underlyings)
    t_run0 = time.perf_counter()
    user_params = user_params or {}
    n = len(underlyings)
    if engine_mode is not None and not aligned_grid:
        raise ValueError("Le choix du moteur exige le parcours Pricer du Mark to Future.")

    grid = mtf_date_grid(script,T_max,n_dates,maturity_payment_t,mtm_dates)
    k = _mtf_mark_index(grid, float(t0))
    t0 = grid[k]
    ids = []
    for i in scenario_ids:
        i = int(i)
        if not 0 <= i < n_outer:
            raise ValueError(f"Scénario {i} hors bornes (0..{n_outer - 1}).")
        if i not in ids:
            ids.append(i)
    if not ids:
        raise ValueError("Aucun scénario demandé.")
    if len(ids) > max_scenarios:
        raise ValueError(
            f"{len(ids)} scénarios demandés, {max_scenarios} au maximum — chacun "
            f"rejoue {n_inner} chemins internes et renvoie sa trajectoire complète.")
    # Known payments still due at origin belong to the trajectory's final cash.
    # They enter the cash-to-mark view upon settlement, as any simulated flow.
    discount = _mtf_discount(r, yield_curve)
    payment_state = _mtf_mark_payment(T_max, maturity_payment_t, t0, r, discount)
    origin_claims = _mtf_claim_rows(initial_flows or [], 0., r, discount=discount)
    carried_cash = sum(f['e_amount'] for f in origin_claims)
    carried_pv = sum(f['pv'] for f in origin_claims)
    carried_flows = [dict(t=f['payment_t'], v=f['e_amount']) for f in origin_claims]
    if initial_terminated:
        row = _mtf_known_only_row(initial_flows or [],t0,r,n_outer,main_price,discount=discount)
        claims = row['unsettled_flows'][0]
        settled = row['settled_flows'][0]
        scenarios = []
        for i in ids:
            scenarios.append(dict(id=i,label=(labels[scenario_ids.index(i)] if labels and scenario_ids.index(i)<len(labels) else None),
                alive=False,outstanding=bool(claims),status='PENDING_SETTLEMENT' if claims else 'SETTLED',
                mtf=row['pvs'][i],pending_pv=row['pvs'][i],residual_mark=0.,sum_pv=row['pvs'][i],pv_residual=0.,
                future_flows=claims,unsettled_flows=claims,
                realized_flows=[dict(t=f['payment_t'],observation_t=f['observation_t'],v=f['amount']*100,lbl=f['lbl']) for f in settled],
                realized_cash=sum(f['amount']*100 for f in settled),recall_proba=None,expected_life=None,
                wof_t0=None,spots_t0=[],path=dict(t=[],wof=[],assets=[[] for _ in underlyings]),observations=[],
                market_state={**payment_state, 'next_interval': None, 'assets': []},
                final=dict(stop_t=initial_stop_t, recalled=initial_recalled, total_undiscounted=carried_cash,
                           pv_at_0=carried_pv, flows=carried_flows)))
        return dict(t=t0,k=k,step_k=0,mtm_dates=grid,main_price=main_price,n_outer=n_outer,n_inner=n_inner,
            T_max=T_max,r=r,n_assets=n,asset_names=[u.get('name','Sous-jacent') for u in underlyings],
            barriers=[],scenarios=scenarios,terminated_at_origin=True,elapsed_ms=(time.perf_counter()-t_run0)*1000,
            **projection_info,
            **({"execution": {"requested_engine": engine_mode, "engine": "known_cashflows_only"}}
               if engine_mode is not None else {}))
    actual_mode, mode_reason, analytical = select_mtf_mode(
        engine_mode, script, model, underlyings, r, T_max, user_params, state=state,
        barrier_monitoring=barrier_monitoring, sigma_r=sigma_r, gbm_atm_curve=gbm_atm_curve,
        yield_curve=yield_curve, strike_set_t=strike_set_t, maturity_payment_t=maturity_payment_t,
        inner_rng=inner_rng,
    )
    sparse = actual_mode != LEGACY
    if sparse:
        full_dt = np.diff(event_axis(script, T_max, marks=grid, strike_set_t=strike_set_t))
        ts_full = len(full_dt)
    else:
        ts_full, full_dt = mtf_simulation_axis(script, T_max, grid, aligned_grid, strike_set_t=strike_set_t,
                                              underlyings=underlyings, diffusion_knots=diffusion_knots)
        full_dt = _durations(full_dt, ts_full)
    market_terms = _mtf_market_terms(underlyings, r, full_dt, yield_curve)
    rate_steps = market_terms.rates.step_fwd if market_terms is not None else None
    dividend_steps = market_terms.dividend_steps if market_terms is not None else None
    forwards = np.full(ts_full, r) if rate_steps is None else rate_steps
    drift_shift = projection.drift_shift(forwards) if projection else None
    strike_step = _mtf_forward_step(script, strike_set_t, T_max, full_dt,
                                    aligned_grid=aligned_grid, model=model)
    step_k = _step_at(full_dt, min(t0,T_max))
    past_dt = full_dt[:step_k]
    if step_k < 1:
        raise ValueError(f"Date de valorisation trop proche de t=0 : {t0}.")

    ensure_budget(
        mtf_drilldown_budget(script, T_max, underlyings, model, grid, t0, n_outer, n_inner,
                             ids, aligned_grid=aligned_grid, strike_set_t=strike_set_t,
                             simulation_steps=ts_full, inner_rng=inner_rng, engine_mode=actual_mode,
                             initial_flow_count=len(initial_flows or [])),
        memory_limit_bytes=WORKER_MEMORY_LIMIT_BYTES,
        work_limit=ABSOLUTE_WORK_LIMIT,
    )
    lab = {i: (labels[j] if labels and j < len(labels) else None)
           for j, i in enumerate(ids)}

    step_vols = None
    if gbm_atm_curve and sparse:
        outer_axis = event_axis(script, T_max, marks=grid, strike_set_t=strike_set_t)
        integrated = prepare_event_gbm(underlyings, corr_matrix, r, outer_axis,
                                       yield_curve=yield_curve, gbm_atm_curve=True)
        step_vols = np.sqrt(integrated.integrated_variance / full_dt[:, None])
    elif gbm_atm_curve:
        step_vols = _atm_step_vols(underlyings, full_dt, ts_full)
    local_vol_wings = []
    if sparse:
        S_full, _ = _event_outer_paths(
            script, underlyings, corr_matrix, r, T_max, grid, n_outer, seed, (state or {}).get('spot_mult'),
            gbm_atm_curve=gbm_atm_curve, yield_curve=yield_curve, strike_set_t=strike_set_t,
            physical_projection=projection)
        factors = local_grid = None
    else:
        S_full, factors, local_grid = _mtf_outer_state(
            model, underlyings, corr_matrix, r, grid, n_outer, seed,
            (state or {}).get('spot_mult'), full_dt, step_vols, wing_diagnostics=local_vol_wings,
            lsv_leverage=lsv_leverage, local_vol_anchor=local_vol_anchor, market_terms=market_terms,
            spot_drift_shift=drift_shift, wing_policy=wing_policy)
    if projection and (not np.all(np.isfinite(S_full)) or np.any(S_full <= 0)):
        raise ValueError("La projection P/Q produit des spots numériquement invalides. Vérifiez les hypothèses économiques.")
    _record_mtf_wing_use(local_vol_wings, S_full, local_vol_anchor, phase='outer')

    # ── Replay to the mark date (same call as the fan) ──────────────
    _S_past, outer_states, outer_flows, ledger, alive = _mtf_replay(
        script,S_full,step_k,past_dt,T_max,maturity_payment_t,r,user_params,underlyings,state,initial_flows,
        strike_step=strike_step, discount=discount)
    fix_state_k = _fusionner_realise((state or {}).get('fix_state_init'),
                                    _mtf_realized_fix(script,S_full,step_k,full_dt)[0])
    releves_k = _mtf_releves_realises(script,_S_past,step_k,full_dt)
    matured = t0 >= T_max-1e-9
    if not matured and analytical is None:
        residual_axis = event_axis(script, T_max, start=t0, strike_set_t=strike_set_t) if sparse else None
        intervals = np.diff(residual_axis) if sparse else full_dt[step_k:] if aligned_grid else None
        residual_script, step_map, mat_events, ts_eff, dt = _exact_mtf_residual(
            script, t0, T_max, intervals)
        dt = _durations(dt, ts_eff)
        if sparse:
            inner_coefficients = prepare_event_gbm(underlyings, corr_matrix, r, residual_axis,
                                                   yield_curve=yield_curve, gbm_atm_curve=gbm_atm_curve)
            inner_strike_step = (
                _step_at(dt, strike_set_t - t0)
                if strike_step > step_k else 0
            )
        else:
            inner_strike_step = max(strike_step - step_k, 0)
        final_pay = (maturity_payment_t if maturity_payment_t is not None else T_max)-t0
        inner_payment_args = _mtf_payment_args(residual_script,step_map,T_max-t0,final_pay,dt,r,
                                                origin=t0,discount=discount)
    else:
        ts_eff, dt = 0, np.array([])
        inner_payment_args = {}

    L = None if sparse else cholesky(corr_matrix, n)
    outer_per_chunk = max(1, MTF_MAX_BATCH // n_inner)

    # ── Full-script evaluation of each trajectory, out to maturity ──
    # One path, the real script (maturity block included): what this scenario
    # ends up being worth. This is a single realization along an outer path,
    # NOT a price — it is the number the mark is an expectation of, and showing
    # the two side by side is the point of the panel.
    contract_steps = _step_at(full_dt,T_max)
    contract_dt = full_dt[:contract_steps]
    full_step_map, full_mat, _ = _event_schedule(script.events,contract_steps,contract_dt,horizon=T_max)
    full_payment_args = _mtf_payment_args(script,full_step_map,T_max,maturity_payment_t,contract_dt,r,
                                           collect=True,discount=discount)
    inherited = dict(state or {})
    inherited.pop('spot_mult',None); inherited.pop('spot_base',None)
    inherited_fix = inherited.pop('fix_state_init',None)
    axis = _times(full_dt, ts_full).tolist()
    before_fixing = bool(strike_step and step_k < strike_step)
    fixing_unfinished = before_fixing or any(d > t0 + 1e-12 for d in (script.strike_fix_dates or ()))
    base_references = _basket_references(underlyings) if strike_step else None

    out_scen: list[dict] = []
    for i in ids:
        path_i = np.ascontiguousarray(S_full[:contract_steps+1, :, i:i + 1])          # (ts_full+1, n, 1)
        flux_full: dict = {}
        stops: list = []
        flows_full: list = []
        _p_i, _p_lvl, references_i = _mtf_observed_paths(
            script, path_i, contract_dt, full_step_map, underlyings,
            fix_state=inherited_fix, strike_step=strike_step)
        pay_full, pay_raw = _eval_paths(
            script,_p_i,contract_steps,n,1,contract_dt,r,user_params,
            full_step_map,full_mat,flux_full,record=True,
            stop_times_out=stops,flows_out=flows_full,lvl_map=_p_lvl,
            rank_map=_rangs_observation(full_step_map,contract_dt),
            **full_payment_args,**inherited,state_start_step=strike_step,reference_spots=references_i)
        stop_t = float(stops[0]) if stops else T_max
        stop_step = _step_at(full_dt, stop_t)
        fired: dict[int, list] = {}
        for v in flux_full.values():
            s = max(1, _step_at(full_dt, v["t"]))
            fired.setdefault(s, []).append(
                {"lbl": v["lbl"], "v": round(v["sum"] * 100, 6)})

        acquired = _mtf_claim_rows(ledger[i],t0,r,discount=discount)
        settled = [f for f in ledger[i] if f['payment_t'] <= t0+1e-9]
        outstanding = bool(alive[i]) or bool(acquired)
        if strike_step:
            # The completed outer trajectory is available for the explain,
            # but its contractual levels only exist on/after its own fixing.
            historical = [None] * strike_step
            contract_path = _p_i[strike_step:, :, 0]
            wof_i = _p_i[1:, :, 0].min(axis=1)
            path = dict(t=axis[:contract_steps + 1],
                        wof=historical + [round(float(v), 6) for v in contract_path.min(axis=1)],
                        assets=[historical + [round(float(v), 6) for v in series]
                                for series in contract_path.T])
            marked_spot = _S_past[step_k, :, i]
        else:
            path_wof = S_full[:, :, i].min(axis=1)
            wof_i = path_wof[1:contract_steps+1]
            path = dict(t=axis, wof=[round(float(v), 6) for v in path_wof],
                        assets=[[round(float(v), 6) for v in S_full[:, a, i]] for a in range(n)])
            marked_spot = S_full[_step_at(full_dt,t0), :, i]
        next_interval = None
        if not matured:
            next_interval = dict(t_end=axis[step_k+1], risk_free_forward_rate=float(forwards[step_k]))
        assets = []
        for asset, underlying in enumerate(underlyings):
            raw_spot = S_full[step_k, asset, i]
            origin_spot = S_full[0, asset, i]
            row = dict(name=underlying.get('name', ''),
                       spot_ratio_to_valuation=float(raw_spot / origin_spot) if origin_spot > 0 else None,
                       spot_ratio_to_fixing=None if fixing_unfinished else float(_S_past[step_k, asset, i]))
            if next_interval is not None:
                row['dividend_forward_rate'] = (underlying.get('q', .02) if dividend_steps is None
                                                else float(dividend_steps[step_k, asset]))
                row['volatility'], row['volatility_kind'] = _mtf_mark_volatility(
                    model, underlying, asset, step_k, i, raw_spot, factors, step_vols, local_grid, local_vol_anchor)
            assets.append(row)
        path_flows = [dict(t=round(t, 6), v=round(v * 100, 6)) for t, v in flows_full[0]]
        out_scen.append({
            "id": i,
            "label": lab[i],
            "alive": bool(alive[i]),
            "outstanding": outstanding,
            "status": 'PAYOFF_ACTIVE' if alive[i] else 'PENDING_SETTLEMENT' if acquired else 'SETTLED',
            "unsettled_flows": acquired, "pending_pv": sum(f['pv'] for f in acquired),

            "wof_t0": None if before_fixing else round(float(marked_spot.min()), 6),
            "spots_t0": [] if before_fixing else [round(float(v), 6) for v in marked_spot],
            "path": path,
            "market_state": {**payment_state, "next_interval": next_interval, "assets": assets},
            "observations": _mtf_observations(script, wof_i, contract_steps, step_k,
                                              stop_step, fired, full_dt),
            # Ce qui a DÉJÀ été encaissé avant la date de valorisation.
            "realized_flows": [dict(t=f['payment_t'],observation_t=f['observation_t'],v=f['amount']*100,
                                     lbl=f['lbl']) for f in settled],
            "realized_cash": sum(f['amount']*100 for f in settled),
            # Payments along this trajectory from the valuation origin onward.
            "final": {
                "stop_t": round(stop_t, 6),
                "recalled": bool(stop_step < contract_steps),
                "total_undiscounted": round(carried_cash + float(pay_raw[0]) * 100, 6),
                "pv_at_0": round(carried_pv + float(pay_full[0]) * 100, 6),
                "flows": sorted(carried_flows + path_flows, key=lambda flow: flow["t"]),
            },
        })
        if strike_step:
            ratios = None if before_fixing else S_full[strike_step, :, i]
            out_scen[-1]["initial_fixing"] = dict(
                t=axis[strike_step], status="pending" if before_fixing else "fixed",
                ratios=ratios.tolist() if ratios is not None else None,
                levels=(np.asarray(base_references) * ratios).tolist()
                if ratios is not None and base_references is not None else None)

    # ── Inner repricing, chunk by chunk, exactly as the fan drew it ──
    by_chunk: dict[int, list[int]] = {}
    for i in ids:
        start = i if inner_rng == SCENARIO_INNER_RNG else (i // outer_per_chunk) * outer_per_chunk
        by_chunk.setdefault(start, []).append(i)

    marks: dict[int, dict] = {}
    for start, members in by_chunk.items():
        if matured or (inner_rng == SCENARIO_INNER_RNG and not alive[start]):
            for i in members:
                marks[i] = dict(mtf=0.,future_flows=[],sum_pv=0.,recall_proba=None,expected_life=None)
            continue
        if analytical is not None:
            for i in members:
                spot = _S_past[step_k, 0, i]
                rows = analytical.flow_rows(t0, spot)
                value = 100. * float(analytical.value(t0, spot))
                marks[i] = dict(mtf=round(value, 6), future_flows=rows,
                                sum_pv=round(sum(row["pv"] for row in rows), 6),
                                recall_proba=0., expected_life=T_max)
            continue

        end = start + 1 if inner_rng == SCENARIO_INNER_RNG else min(n_outer, start + outer_per_chunk)
        n_chunk = end - start
        N_chunk = n_chunk * n_inner
        sl = slice(start, end)
        if sparse:
            S_in = event_inner_paths(inner_coefficients, S_full[step_k][:, sl], n_inner,
                                      seed, k, range(start, end))
        else:
            S_in = _mtf_inner_paths(model, underlyings, r, L, dt, n_inner, seed, k,
                                    start, end, S_full[step_k], factors, local_grid, step_k, step_vols,
                                    market_terms=market_terms,
                                    **({"inner_rng": inner_rng} if inner_rng != LEGACY_INNER_RNG else {}))
        _record_mtf_wing_use(local_vol_wings, S_in, local_vol_anchor, phase='inner', first_step=step_k)

        for i in members:
            j = i - start
            cols = slice(j * n_inner, (j + 1) * n_inner)
            flux: dict = {}
            stops_in: list = []
            known_strike = (np.repeat(S_full[strike_step, :, i:i+1], n_inner, axis=1)
                            if strike_step and not before_fixing else None)
            _S_i, _lvl_i, references_i = _mtf_observed_paths(
                residual_script, np.ascontiguousarray(S_in[:, :, cols]), dt, step_map, underlyings,
                fix_state=_scenario_realise(fix_state_k, i),
                realized={cle: _scenario_realise(etat, i) for cle, etat in releves_k.items()},
                strike_step=inner_strike_step, known_strike=known_strike)
            payoffs, _ = _eval_paths(
                residual_script, _S_i, ts_eff, n,
                n_inner, dt, r, user_params, step_map, mat_events, flux, record=True,
                stop_times_out=stops_in,
                wof_min_init=float(outer_states[i]["wof_min"]),
                bof_max_init=float(outer_states[i]["bof_max"]),
                wof_max_init=float(outer_states[i].get("wof_max", 1.0)),
                index_offset=int(outer_states[i]["index"]),
                memo_init=outer_states[i]["memo"],
                accum_init=float(outer_states[i]["accum"]),
                s_min_init=np.asarray(outer_states[i]["s_min"], dtype=float),
                s_max_init=np.asarray(outer_states[i]["s_max"], dtype=float),
                s_prev_init=np.asarray(outer_states[i]["s_prev"], dtype=float),
                # Même point de départ que l'éventail : contre S0, pas le spot brut.
                wof0_init=float(_S_past[step_k, :, i].min()),
                realvol_state_init={"sumsq": float(outer_states[i]["realvol_sumsq"]),
                                    "t": float(outer_states[i]["realvol_t"])},
                lvl_map=_lvl_i,
                rank_map=_rangs_observation(step_map, dt),
                **inner_payment_args, state_start_step=inner_strike_step, reference_spots=references_i)
            mtf_i = float(np.mean(payoffs)) * 100
            rows = _mtf_flux_rows(flux, n_inner, t0, r=r, discount=discount)
            mat_t = T_max-t0
            recalled = sum(1 for s in stops_in if s < mat_t - 1e-9)
            marks[i] = {
                "mtf": round(mtf_i, 6),
                "future_flows": rows,
                "sum_pv": round(sum(x["pv"] for x in rows), 6),
                "recall_proba": round(recalled / n_inner * 100, 3),
                "expected_life": round(float(np.mean(stops_in)) + t0, 6),
            }

    for sc in out_scen:
        m = marks[sc["id"]]
        conditional = m['future_flows'] if sc['alive'] else []
        sc['mtf'] = (m['mtf'] if sc['alive'] else 0.) + sc['pending_pv']
        sc['residual_mark'] = m['mtf']
        sc['future_flows'] = sc['unsettled_flows'] + conditional
        sc['sum_pv'] = sum(f['pv'] for f in sc['future_flows'])
        sc['recall_proba'] = m['recall_proba'] if sc['alive'] else None
        sc['expected_life'] = m['expected_life'] if sc['alive'] else None
        # Écart de reconstitution : somme des VA des flux futurs - mark. Nul par
        # construction, publié pour que le tableau soit vérifiable à l'écran.
        sc["pv_residual"] = round(sc["sum_pv"] - sc["mtf"], 9)

    return {
        "t": t0,
        "k": k,
        "step_k": _step_at(full_dt,t0),
        "mtm_dates": grid,
        "main_price": round(main_price, 4),
        "steps_per_year": grid_frequency(),
        "n_outer": n_outer,
        "n_inner": n_inner,
        "T_max": round(T_max, 6),
        "r": r,
        "n_assets": n,
        "asset_names": [u.get("name") or f"S{a + 1}" for a, u in enumerate(underlyings)],
        "barriers": _mtf_barriers(script, script_source, user_params),
        "scenarios": out_scen,
        **projection_info,
        **({"execution": {"requested_engine": engine_mode, "engine": actual_mode,
                         "eligibility_note": mode_reason, "engine_version": EVENT_ENGINE_VERSION if sparse else None,
                         "path_grid": "contract_observations_and_marks" if sparse else "full_diffusion_grid"}}
           if engine_mode is not None else {}),
        **({"local_vol_wings": local_vol_wings} if local_vol_wings else {}),
        "elapsed_ms": round((time.perf_counter() - t_run0) * 1000, 1),
    }
