"""Prepared MTF jobs carry resolved terms and market state across process boundaries."""
from dataclasses import fields, replace
from time import perf_counter

from ...compute_budget import ABSOLUTE_WORK_LIMIT, WORKER_MEMORY_LIMIT_BYTES, ensure_budget
from ...payscript.engine import mtf_simulation_axis, run_mark_to_future
from ...payscript.mc_axis import aligned_pricing_knots, equity_simulation_axis
from ...payscript.parser import CompiledEvent, parse_script
from ...payscript.rates import build_payment_discount
from ...payscript.exact_event_gbm import event_axis
from ...payscript.mtf_execution import estimate_legacy_reference
from ...payscript.mtf_modes import LEGACY, EventScalarFallbackBudget, estimate_event_fan, select_mtf_mode
from ...payscript.time_grid import times
from ...p0_reconciliation import compare_observed_pricer, pricing_provenance
from ...valuation_context import json_transport_fingerprint, run_valuation, valuation_context_from_dict
from ..pricing_progress import report_pricing_progress
from .mtf_event_reference import event_reference


def freeze_mtf_script(compiled, source):
    # A resolved occurrence retains its original block function, even when
    # lifecycle replay removes earlier blocks or shifts their dates.
    blocks = {event.fn.__code__: i for i, event in enumerate(parse_script(source).events)}
    events = []
    for event in compiled.events:
        index = blocks.get(event.fn.__code__)
        if index is None:
            raise ValueError("Un bloc du payoff résiduel ne correspond pas au script du MTF.")
        values = {field.name: getattr(event, field.name) for field in fields(event) if field.name != 'fn'}
        events.append({'block': index, 'values': values})
    return dict(events=events, strike_fix_dates=compiled.strike_fix_dates,
                strike_fix_reduction=compiled.strike_fix_reduction,
                releves_realises=compiled.releves_realises)


def describe_grid_alignment(ctx, script, marks, mode, diffusion_knots, reference, observed, price_pct,
                            *, sparse=False):
    contractual = {ctx.T, *(script.strike_fix_dates or [])}
    if ctx.strike_set_t is not None:
        contractual.add(ctx.strike_set_t)
    payments = {ctx.maturity_payment_t} if ctx.maturity_payment_t is not None else set()
    for event in script.events:
        contractual.update(event.dates or [])
        payments.update(event.payment_dates or [])
        for fixing_window in event.window_dates or []:
            contractual.update(fixing_window)
    template = dict(mode=mode or 'legacy', contractual_dates=sorted(contractual), payment_dates=sorted(payments),
                    additional_projection_dates=[], settlement_only_marks=[t for t in marks if t > ctx.T + 1e-12],
                    market_knot_dates=[t for t in diffusion_knots if 0 < t < ctx.T],
                    mtf_reference_pct=price_pct, discretization_effect_bp=None)
    if not reference:
        return {**template, 'status': 'known_cashflows_only'}
    ordinary_steps, ordinary_dt = equity_simulation_axis(
        ctx.T, script, underlyings=ctx.underlyings, strike_set_t=ctx.strike_set_t, steps_per_year=ctx.steps_per_year)
    ordinary_axis = times(ordinary_dt, ordinary_steps)
    if sparse:
        projection_axis = event_axis(script, ctx.T, marks=marks, strike_set_t=ctx.strike_set_t)
        projection_steps = len(projection_axis) - 1
    else:
        projection_steps, projection_dt = mtf_simulation_axis(
            script, ctx.T, marks, True, strike_set_t=ctx.strike_set_t,
            underlyings=ctx.underlyings, diffusion_knots=diffusion_knots, steps_per_year=ctx.steps_per_year)
        projection_axis = times(projection_dt, projection_steps)
    projection_fingerprint = json_transport_fingerprint(projection_axis.tolist())
    axis = reference['time_axis']['grid_times']
    reference_fingerprint = json_transport_fingerprint(axis)
    explicit_alignment = mode == 'aligned_pricing_grid'
    comparable_observed = observed and observed.get('status') not in (
        'invalid_receipt', 'legacy_receipt', 'different_context')
    pricing_grid_fingerprint = (observed['grid_fingerprint'] if comparable_observed
                                else json_transport_fingerprint(ordinary_axis.tolist()))
    same_reference_grid = projection_fingerprint == reference_fingerprint
    status = ('event_reference_shared' if sparse and same_reference_grid else
              'event_reference_independent' if sparse else
              'aligned' if explicit_alignment and same_reference_grid else
              'grid_mismatch' if explicit_alignment else
              'shared_dates' if same_reference_grid else 'independent')
    pricing_price_pct = (observed['origin_price_pct'] if comparable_observed else
                         price_pct if mode == 'independent_projection_grid' else None)
    return dict(template, status=status,
                pricing_grid_steps=observed.get('grid_steps') if comparable_observed else ordinary_steps,
                pricing_grid_fingerprint=pricing_grid_fingerprint,
                mtf_grid_steps=projection_steps, mtf_grid_fingerprint=projection_fingerprint,
                reference_grid_fingerprint=reference_fingerprint,
                aligned_grid_steps=len(axis) - 1 if explicit_alignment and same_reference_grid and not sparse else None,
                additional_projection_dates=[t for t in marks if t <= ctx.T
                                             and (abs(ordinary_axis - t) > 1e-12).all()],
                pricing_reference_pct=pricing_price_pct,
                aligned_reference_pct=price_pct if explicit_alignment and same_reference_grid and not sparse else None,
                pricing_difference_bp=(100 * (price_pct - pricing_price_pct)
                                       if comparable_observed else None),
                mc_se_pct=((reference['ic95'][1] - reference['ic95'][0]) * 100 / 3.92))


def price_mtf_job(payload):
    ctx = valuation_context_from_dict(payload['context'])
    script = parse_script(ctx.script_text)
    frozen = payload['script']
    events = [CompiledEvent(fn=script.events[row['block']].fn, **row['values']) for row in frozen['events']]
    script = replace(script, **{**frozen, 'events': events})
    if not ctx.contractual_payoff_time and any(event.reads_payoff_time for event in events):
        raise ValueError("Le payoff utilise T. Relancez le Mark to Future pour appliquer l’horloge contractuelle.")
    settings = payload['settings']
    flows, terminated = settings['initial_flows'], settings['initial_terminated']
    mode = payload.get('grid_mode')
    independent = mode == 'independent_projection_grid'
    diffusion_knots = aligned_pricing_knots(ctx.underlyings, ctx.yield_curve) if mode == 'aligned_pricing_grid' else ()
    marks = settings['mtm_dates']
    engine_mode = payload.get('engine_mode')
    sparse = False
    fallback_budget = None
    if not terminated:
        actual_mode, _, _ = select_mtf_mode(
            engine_mode, script, ctx.model, ctx.underlyings, ctx.r, ctx.T, ctx.user_params,
            state=ctx.state, yield_curve=ctx.yield_curve, barrier_monitoring=ctx.barrier_monitoring,
            sigma_r=ctx.sigma_r, gbm_atm_curve=ctx.gbm_atm_curve, strike_set_t=ctx.strike_set_t,
            maturity_payment_t=ctx.maturity_payment_t, inner_rng=settings.get('inner_rng', 'legacy_chunk_v1'))
        sparse = actual_mode != LEGACY
        if not sparse:
            additional_dates = () if independent else (*marks, *diffusion_knots)
            estimate, batch_paths = estimate_legacy_reference(script, ctx, additional_dates)
            ensure_budget(estimate, memory_limit_bytes=WORKER_MEMORY_LIMIT_BYTES, work_limit=ABSOLUTE_WORK_LIMIT)
    wing_policy = 'edge' if ctx.model == 'localvol' else None
    # The reference sample is independent of the outer sample. Both models
    # in a comparison still share the reference seed and spot shocks.
    reference_seed = ctx.seed + 7919
    leverage = None
    if ctx.model == 'lsv' and not terminated:
        report_pricing_progress("Qualification du levier LSV")
        from ...payscript.lsv_leverage import prepare_mtf_leverage
        leverage = prepare_mtf_leverage(script, ctx, marks, qualify=True, diffusion_knots=diffusion_knots)
    at_origin = build_payment_discount(ctx.r, ctx.yield_curve)
    unpaid = sum(flow['amount'] * at_origin(flow['payment_t'])
                 for flow in flows if flow['payment_t'] > 1e-9)
    reference = {}
    reference_started = perf_counter()
    if terminated:
        price, ci = unpaid, [unpaid, unpaid]
    elif sparse:
        report_pricing_progress("Calcul du prix initial P₀ sur la grille événementielle")
        reference_marks = () if independent else marks
        estimate = estimate_event_fan(
            script, ctx.T, ctx.underlyings, marks, settings['n_outer'], settings['n_inner'], actual_mode,
            strike_set_t=ctx.strike_set_t, initial_flow_count=len(flows), reference_paths=ctx.N,
            antithetic=ctx.antithetic, reference_marks=reference_marks)
        ensure_budget(estimate, memory_limit_bytes=WORKER_MEMORY_LIMIT_BYTES, work_limit=ABSOLUTE_WORK_LIMIT)
        fallback_budget = EventScalarFallbackBudget(estimate.work_units)
        reference = event_reference(ctx, script, reference_seed, reference_marks, unpaid,
                                    fallback_budget=fallback_budget)
        price, ci = reference['price'], reference['ic95']
    else:
        # Marks and acquired claims are on the origin axis. The issue
        # price is quoted at the value date, so recompute P0 at the origin.
        report_pricing_progress("Calcul du prix initial P₀")
        reference_leverage = leverage
        if independent and leverage is not None:
            reference_leverage = prepare_mtf_leverage(script, ctx, (), qualify=True)
        reference_options = dict(additional_grid_dates=additional_dates,
                                 lsv_leverage=reference_leverage,
                                 acquired_cashflows=flows, mtf_wing_policy=wing_policy,
                                 mtf_reference_batch_paths=batch_paths)
        reference = run_valuation(script, replace(ctx, seed=reference_seed, value_date_t=0.), **reference_options)
        price, ci = reference['price'], reference['ic95']
    reference_ms = (perf_counter() - reference_started) * 1000
    reference_ci = [100 * value for value in ci]
    if not terminated:
        report_pricing_progress("Simulation des trajectoires extérieures")

    def report_date(completed, total):
        message = (f"MtF · valorisation {completed + 1}/{total}" if completed < total
                   else f"MtF · {total}/{total} valorisations terminées")
        report_pricing_progress(message)

    def report_inner(date_index, total, completed, alive):
        report_pricing_progress(f"MtF · date {date_index + 1}/{total} · scénarios {completed}/{alive}")

    fan = run_mark_to_future(
        script, ctx.underlyings, ctx.corr_matrix, ctx.r, ctx.T, round(100 * price, 4),
        model=ctx.model, seed=ctx.seed, state=ctx.state, user_params=ctx.user_params,
        barrier_monitoring=ctx.barrier_monitoring, maturity_payment_t=ctx.maturity_payment_t,
        strike_set_t=ctx.strike_set_t,
        aligned_grid=True, local_vol_anchor=ctx.local_vol_anchor, gbm_atm_curve=ctx.gbm_atm_curve, lsv_leverage=leverage,
        yield_curve=ctx.yield_curve, sigma_r=ctx.sigma_r, allow_deterministic_curves=True,
        diagnostics=True, reference_ci95=reference_ci, progress=report_date, wing_policy=wing_policy,
        engine_mode=engine_mode, event_fallback_budget=fallback_budget,
        chunk_progress=report_inner if settings.get('inner_rng') == 'scenario_v1' else None,
        steps_per_year=ctx.steps_per_year, diffusion_knots=diffusion_knots, **settings)
    fan.update(model=ctx.model, reference_ci95=reference_ci,
               reference_paths=ctx.N, reference_seed=reference_seed)
    if sparse:
        fan['execution'].update(reference_ms=reference_ms, reference_normals=reference['normals'])
    elif not terminated:
        fan['execution'].update(reference_ms=reference_ms, reference_batch_paths=batch_paths,
                                reference_estimated_peak_bytes=estimate.estimated_peak_bytes)
    settlement_df = at_origin(ctx.value_date_t)
    reference_steps = reference.get('time_axis', {}).get('steps', 0)
    ordinary_steps = 0
    if reference_steps:
        ordinary_steps, _ = equity_simulation_axis(
            ctx.T, script, underlyings=ctx.underlyings, strike_set_t=ctx.strike_set_t, steps_per_year=ctx.steps_per_year)
    fan['pricing_reconciliation'] = dict(
        basis='VALUATION_ORIGIN', measure='Q', discount_convention='EXACT_ZERO_PILLARS',
        model=ctx.model, origin_price_pct=fan['main_price'],
        settlement_equivalent_price_pct=100 * price / settlement_df,
        settlement_discount_factor=settlement_df, settlement_time_years=ctx.value_date_t,
        unpaid_at_origin_pct=100 * unpaid, continuation_at_origin_pct=100 * (price - unpaid),
        origin_ci95_pct=reference_ci, settlement_equivalent_ci95_pct=[x / settlement_df for x in reference_ci],
        mc_se_pct=(reference_ci[1] - reference_ci[0]) / (2 * 1.96),
        reference_seed=reference_seed if reference_steps else None,
        reference_paths=ctx.N if reference_steps else 0,
        steps_per_year=ctx.steps_per_year, reference_steps=reference_steps, ordinary_grid_steps=ordinary_steps,
        extra_diffusion_dates=reference_steps - ordinary_steps,
        evaluation='SAME_SAMPLE_RESCALE' if reference_steps else 'OFFICIAL_CASHFLOWS_ONLY')
    observed_pricer = payload.get('observed_pricer')
    observed_diagnostics = None
    if observed_pricer:
        provenance = (None if 'status' in observed_pricer else
                      pricing_provenance(replace(ctx, seed=reference_seed), script, reference, flows))
        observed_diagnostics = compare_observed_pricer(
            observed_pricer, provenance, fan['main_price'], reference_ci)
        fan['pricing_reconciliation']['observed_pricer'] = observed_diagnostics
    grid_alignment = describe_grid_alignment(
        ctx, script, fan['mtm_dates'], mode, diffusion_knots, reference, observed_diagnostics, fan['main_price'],
        sparse=sparse)
    if (not sparse and grid_alignment['status'] == 'aligned' and observed_diagnostics
            and observed_diagnostics['status'] not in ('invalid_receipt', 'legacy_receipt', 'different_context')
            and observed_diagnostics['paths'] == ctx.N):
        observed_seed = observed_diagnostics['seed']
        aligned_context = replace(ctx, seed=observed_seed, value_date_t=0.)
        if observed_seed == reference_seed:
            aligned_control = reference
        else:
            report_pricing_progress("Contrôle Pricer sur la grille commune")
            aligned_control = run_valuation(script, aligned_context, **reference_options)
        aligned_price = 100 * aligned_control['price']
        grid_alignment.update(aligned_reference_pct=aligned_price, aligned_reference_seed=observed_seed,
                              aligned_reference_paths=ctx.N,
                              aligned_pricing_comparison=compare_observed_pricer(
                                  observed_pricer, pricing_provenance(aligned_context, script, aligned_control, flows),
                                  aligned_price, [100 * value for value in aligned_control['ic95']]))
    fan['pricing_reconciliation']['grid_alignment'] = grid_alignment
    if getattr(ctx, 'curve_conventions', None) is not None:
        fan['curve_conventions'] = ctx.curve_conventions
    if reference.get('surface_context') is not None:
        fan['surface_context'] = reference['surface_context']
    if reference.get('lsv_calibration') is not None:
        fan['lsv_calibration'] = reference['lsv_calibration']
    if leverage is not None:
        from ...payscript.lsv_leverage import leverage_digest
        fan['lsv_leverage_digest'] = leverage_digest(leverage)
    return fan
