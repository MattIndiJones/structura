"""Use exact contractual clocks across pricing, projection, and scenario replay."""
from dataclasses import replace

import numpy as np
import pytest

from backend.app.core.compute.pricers.mtf import freeze_mtf_script, price_mtf_job
from backend.app.core.payscript.mc_axis import aligned_pricing_knots, equity_simulation_axis
from backend.app.core.payscript.mtf_drilldown import run_mtf_drilldown
from backend.app.core.payscript.parser import parse_script
from backend.app.core.payscript.time_grid import times
from backend.app.core.valuation_context import run_valuation, ValuationContext


SOURCE = "AT MATURITY:\n  PAY MAX(WOF - 1, 0)"


def _job(ctx, script, dates, mode):
    settings = dict(mtm_dates=dates, n_outer=24, n_inner=32, n_dates=len(dates),
                    initial_flows=[], initial_terminated=False)
    return price_mtf_job(dict(context=ctx.to_dict(), script=freeze_mtf_script(script, ctx.script_text),
                              settings=settings, grid_mode=mode))


def test_aligned_pricer_and_mtf_reference_use_exactly_the_same_grid_and_sample():
    ctx = ValuationContext([dict(sigma=.23, q=.02, dividend_curve=[[.42, .02], [2., .03]])],
                           [[1.]], .02, 1.07, 1024, 'constant', seed=79, script_text=SOURCE,
                           maturity_payment_t=1.09, yield_curve=[[.23, .019], [.77, .028], [2., .044]])
    script = parse_script(SOURCE)
    marks = [.367, .928, ctx.T, ctx.maturity_payment_t]
    fan = _job(ctx, script, marks, 'aligned_pricing_grid')
    grid = fan['pricing_reconciliation']['grid_alignment']
    knots = aligned_pricing_knots(ctx.underlyings, ctx.yield_curve)
    sample = run_valuation(script, replace(ctx, seed=fan['reference_seed']),
                           additional_grid_dates=[*marks, *knots])
    assert grid['status'] == 'aligned'
    assert grid['mtf_grid_fingerprint'] == grid['reference_grid_fingerprint']
    assert grid['mtf_grid_steps'] == grid['aligned_grid_steps'] == sample['time_axis']['steps']
    assert fan['main_price'] == 100 * sample['price']
    assert grid['aligned_reference_pct'] == fan['main_price']
    assert grid['additional_projection_dates'] == [.367, .928]
    assert grid['settlement_only_marks'] == [ctx.maturity_payment_t]
    assert grid['payment_dates'] == [ctx.maturity_payment_t]
    assert grid['market_knot_dates'] == [.23, .77]
    details = run_mtf_drilldown(
        script, ctx.underlyings, ctx.corr_matrix, ctx.r, ctx.T, fan['main_price'], marks[0], [1, 9],
        n_outer=24, n_inner=32, n_dates=len(marks), mtm_dates=marks, seed=ctx.seed,
        aligned_grid=True, maturity_payment_t=ctx.maturity_payment_t, diffusion_knots=knots,
        yield_curve=ctx.yield_curve, allow_deterministic_curves=True, script_source=SOURCE)
    assert [row['mtf'] for row in details['scenarios']] == pytest.approx(
        [fan['results'][0]['pvs'][i] for i in [1, 9]], abs=5.1e-5)


def test_independent_price_runs_on_ordinary_axis_and_legacy_preserves_its_reference():
    ctx = ValuationContext([dict(sigma=.2, q=.02)], [[1.]], .02, 1.07, 1024, 'constant',
                           script_text=SOURCE)
    script = parse_script(SOURCE)
    marks = [.24, .58, .92]
    independent = _job(ctx, script, marks, 'independent_projection_grid')
    legacy = _job(ctx, script, marks, None)
    grid = independent['pricing_reconciliation']['grid_alignment']
    old_grid = legacy['pricing_reconciliation']['grid_alignment']
    ordinary = run_valuation(script, replace(ctx, seed=independent['reference_seed']))
    assert independent['main_price'] == 100 * ordinary['price']
    assert grid['pricing_grid_fingerprint'] == grid['reference_grid_fingerprint']
    assert grid['reference_grid_fingerprint'] != grid['mtf_grid_fingerprint']
    assert grid['status'] == 'independent'
    assert grid['aligned_reference_pct'] is None
    assert old_grid['mode'] == 'legacy'
    assert old_grid['reference_grid_fingerprint'] == old_grid['mtf_grid_fingerprint']
    # The independent mode changes only the P0 reference on this fixture, not the sampled paths.
    for before, after in zip(legacy['results'], independent['results'], strict=True):
        assert before['pvs'] == after['pvs']
        assert before['settled_flows'] == after['settled_flows']


def test_aligned_control_replays_verified_pricer_draws_without_reusing_them_for_the_tower():
    from backend.app.api.pricing import mtf_endpoint, price_endpoint
    from backend.app.core.schemas import MtfRequest, PricingRequest

    terms = dict(script=SOURCE, underlyings=[dict(name='Test', sigma=.22, q=.02)],
                 corr_matrix=[[1.]], r=.025, T=1., model='constant')
    pricing = price_endpoint(PricingRequest(**terms, N=1000))
    inputs = dict(**terms, main_price=100 * pricing.price, reference_paths=1000, n_outer=20,
                  n_inner=50, n_dates=3, pricer_receipt=pricing.pricing_receipt,
                  grid_mode='aligned_pricing_grid')
    same = mtf_endpoint(MtfRequest(**inputs, mtm_dates=[.25, .50, .75]))
    same_grid = same['pricing_reconciliation']['grid_alignment']
    assert same_grid['pricing_grid_fingerprint'] == same_grid['mtf_grid_fingerprint']
    assert same_grid['aligned_reference_pct'] == pytest.approx(pricing.price * 100, abs=1e-12)
    assert same_grid['aligned_pricing_comparison']['status'] == 'same_sample'
    assert same_grid['aligned_reference_seed'] != same['reference_seed']

    enriched = mtf_endpoint(MtfRequest(**inputs, mtm_dates=[.263, .50, .75]))
    enriched_grid = enriched['pricing_reconciliation']['grid_alignment']
    assert enriched_grid['pricing_grid_fingerprint'] != enriched_grid['mtf_grid_fingerprint']
    assert enriched_grid['pricing_reference_pct'] == same_grid['pricing_reference_pct']
    assert enriched_grid['aligned_pricing_comparison']['status'] == 'different_grid'
    assert 'difference_ci95_bp' not in enriched_grid['aligned_pricing_comparison']


@pytest.mark.parametrize('period', [1 / 12, 1 / 4, 1.])
def test_refinement_does_not_create_discrete_observations(period):
    source = "AT .25, .6, .9:\n  IF WOF >= 1:\n    PAY 1.1\n    STOP\nAT MATURITY:\n  PAY 1"
    horizon = 1.37
    script = parse_script(source)
    # Resolved calendar observations independent of any refinement step or payment date.
    dated = replace(script.events[0], dates=[period / 2, period, period * 1.3],
                    payment_dates=[period / 2 + .003, period + .01, period * 1.3 + .025])
    script = replace(script, events=[dated, *script.events[1:]])
    ctx = ValuationContext([dict(sigma=0., q=.02), dict(sigma=0., q=.02)],
                           [[1., .42], [.42, 1.]], .02, horizon, 128, 'constant',
                           script_text=source, maturity_payment_t=horizon + .02)
    dividend_breaks = [dict(dividend_curve=[[.23, .02], [.72, .01]])]
    axis_args = dict(underlyings=dividend_breaks, strike_set_t=.035)
    primary = equity_simulation_axis(horizon, script, **axis_args)
    refined = equity_simulation_axis(horizon, script, **axis_args, additional_dates=[.2, .4, .8])
    for axis in (times(primary[1], primary[0]), times(refined[1], refined[0])):
        assert np.all(np.diff(axis) > 0)
        assert all(np.any(np.isclose(axis, value, atol=1e-13, rtol=0))
                   for value in [*dated.dates, .035, .23, .72])
        assert not np.any(np.isclose(axis, ctx.maturity_payment_t, atol=1e-13, rtol=0))
    control = run_valuation(script, ctx, per_path_flows=True, flows_at_payment=True)
    enriched = run_valuation(script, ctx, per_path_flows=True, flows_at_payment=True,
                             additional_grid_dates=[.2, .4, .8])
    assert control['price'] == enriched['price']
    assert control['path_flows'] == enriched['path_flows']
    assert control['path_flows'][0] == [(dated.payment_dates[0], 1.1)]
