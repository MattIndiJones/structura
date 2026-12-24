"""Independent analytical controls on both sides of the equity MtF measure split."""
import math

import numpy as np
import pytest

from backend.app.core.compute.pricers.mtf import freeze_mtf_script, price_mtf_job
from backend.app.core.payscript.mark_to_future import run_mark_to_future
from backend.app.core.payscript.parser import parse_script
from backend.app.core.valuation_context import ValuationContext


RATE = .03
Q = .017
UNIT = [[1.]]


def _norm_cdf(x):
    return .5 * math.erfc(-x / math.sqrt(2))


def test_deterministic_physical_spot_changes_outer_distribution_with_q_continuation():
    script = parse_script('AT MATURITY:\n  PAY WOF')
    marks = [.25, .6, 1.]
    underlying = [dict(name='Test', sigma=0., q=Q)]
    options = dict(aligned_grid=True, mtm_dates=marks, n_outer=6, n_inner=4, diagnostics=True)
    fair_price = 100 * math.exp(-Q)
    neutral = run_mark_to_future(script, underlying, UNIT, RATE, 1., fair_price, **options)
    premium = run_mark_to_future(script, underlying, UNIT, RATE, 1., fair_price,
                                 physical_projection={'convention': 'risk_premium', 'values': [.065]}, **options)
    total_return = run_mark_to_future(script, underlying, UNIT, RATE, 1., fair_price,
                                      physical_projection={'convention': 'total_return', 'values': [.095]}, **options)
    zero = run_mark_to_future(script, underlying, UNIT, RATE, 1., fair_price,
                              physical_projection={'convention': 'risk_premium', 'values': [0.]}, **options)
    assert neutral['projection_measure'] == 'Q/Q'
    assert premium['projection_measure'] == 'P/Q'
    for q_row, p_row, return_row, zero_row in zip(
        neutral['results'], premium['results'], total_return['results'], zero['results'], strict=True
    ):
        mark = q_row['t']
        expected_q_spot = math.exp((RATE-Q)*mark)
        expected_p_spot = math.exp((.095-Q)*mark)
        if mark < 1.:
            continuation_factor = 100 * math.exp(-Q*(1.-mark))
            assert q_row['pvs'] == pytest.approx([expected_q_spot*continuation_factor]*6, abs=5.1e-5)
            assert p_row['pvs'] == pytest.approx([expected_p_spot*continuation_factor]*6, abs=5.1e-5)
        else:
            assert q_row['settled_flows'][0][0]['amount'] == pytest.approx(expected_q_spot)
            assert p_row['settled_flows'][0][0]['amount'] == pytest.approx(expected_p_spot)
        assert p_row == return_row
        assert {k: v for k, v in q_row.items() if k != 'tower_check'} == zero_row
        assert 'tower_check' not in p_row


def _european_job(expression, physical=None):
    source = f'AT MATURITY:\n  PAY {expression}'
    context = ValuationContext(
        underlyings=[dict(name='Test', sigma=.25, q=.04, dividend_curve=[[.25,.04],[.5,.015]])],
        corr_matrix=UNIT, r=RATE, T=.5, N=4000, model='constant',
        yield_curve=[[.15,.02],[.5,.04],[.75,.05]], maturity_payment_t=.61, script_text=source,
    )
    settings = dict(mtm_dates=[.2, .5, .61], n_outer=24, n_inner=32, n_dates=3,
                    initial_flows=[], initial_terminated=False)
    if physical is not None:
        settings['physical_projection'] = physical
    return price_mtf_job(dict(context=context.to_dict(), script=freeze_mtf_script(parse_script(source), source),
                              settings=settings))


def test_european_prices_and_put_call_parity_with_delayed_payment_and_curves():
    call = _european_job('MAX(WOF - 0.97, 0)')
    put = _european_job('MAX(0.97 - WOF, 0)')
    forward = math.exp(.04*.5-.25*(.04+.015))
    discount_at_payment = math.exp(-.61*(.04+(.61-.5)*(.05-.04)/(.75-.5)))
    sd = .25 * math.sqrt(.5)
    strike = .97
    d1 = (math.log(forward / strike) + .5 * sd**2) / sd
    d2 = d1 - sd
    analytic_call = 100 * discount_at_payment * (forward * _norm_cdf(d1) - strike * _norm_cdf(d2))
    analytic_put = 100 * discount_at_payment * (strike * _norm_cdf(-d2) - forward * _norm_cdf(-d1))
    def consistent_with_reference(result, analytic):
        ci = result['reference_ci95']
        standard_error = (ci[1] - ci[0]) / (2 * 1.959963984540054)
        assert result['main_price'] == pytest.approx(analytic, abs=4 * standard_error + .00005)

    consistent_with_reference(call, analytic_call)
    consistent_with_reference(put, analytic_put)
    # Identical random streams give per-path parity, with only output rounding.
    linear = _european_job('WOF - 0.97')
    consistent_with_reference(linear, 100 * discount_at_payment * (forward-strike))
    assert call['main_price'] - put['main_price'] == pytest.approx(linear['main_price'], abs=.000151)
    for call_row, put_row, linear_row in zip(call['results'], put['results'], linear['results'], strict=True):
        assert np.subtract(call_row['pvs'], put_row['pvs']) == pytest.approx(linear_row['pvs'], abs=1.51e-4)


def test_prepared_pq_job_keeps_initial_price_and_reference_interval_in_q():
    payoff = 'MAX(WOF - 0.97, 0)'
    neutral = _european_job(payoff)
    physical = _european_job(payoff, {'convention': 'total_return', 'values': [.14]})
    for field in ('main_price', 'reference_ci95', 'reference_seed', 'reference_paths'):
        assert neutral[field] == physical[field]
    assert physical['projection_measure'] == 'P/Q'
    assert neutral['results'][0]['pvs'] != physical['results'][0]['pvs']


def test_first_recall_probability_matches_digital_call_and_moves_to_paid_cash():
    script = parse_script('AT 0.5:\n  IF WOF >= 1.05:\n    PAY 1.08\n    STOP\nAT MATURITY:\n  PAY 0')
    script.events[0].payment_dates = [.625]
    sigma, scenarios = .27, 1600
    fan = run_mark_to_future(script, [dict(sigma=sigma,q=Q)], UNIT, RATE, 1., 100.,
                             aligned_grid=True, mtm_dates=[.5,.625,1.], n_outer=scenarios, n_inner=4)
    recall, payment, _ = fan['results']
    expected = _norm_cdf(((RATE-Q-.5*sigma**2)*.5 - math.log(1.05))/(sigma*math.sqrt(.5)))
    sampling_se = math.sqrt(expected*(1.-expected)/scenarios)
    assert recall['n_pending_settlement']/scenarios == pytest.approx(expected, abs=4.*sampling_se)
    assert recall['n_pending_settlement'] == sum(
        any(flow['amount'] > 0. for flow in row) for row in payment['settled_flows'])
    assert payment['n_pending_settlement'] == 0


def test_conditional_noise_scales_with_inner_draws_across_multiple_seeds():
    script = parse_script('AT MATURITY:\n  PAY WOF')
    underlying = [dict(sigma=.26,q=Q)]
    comparisons = []
    for seed in [7,41,97]:
        for n_inner in [32,128]:
            fan = run_mark_to_future(script, underlying, UNIT, RATE, 1., 100*math.exp(-Q),
                                     aligned_grid=True, mtm_dates=[.25], n_outer=16, n_inner=n_inner,
                                     diagnostics=True, seed=seed)
            comparisons.append(fan['results'][0]['tower_check']['inner_se_pct'])
    assert all(fine < coarse for coarse, fine in zip(comparisons[::2], comparisons[1::2], strict=True))


def test_inner_noise_moves_percentiles_away_from_exact_conditional_marks():
    from backend.app.core.payscript.mark_to_future import mtf_simulation_axis, _mtf_outer_state
    from backend.app.core.payscript.time_grid import durations, step_at

    script = parse_script('AT MATURITY:\n  PAY MAX(WOF - 1, 0)')
    sigma, mark, maturity = .27, .25, 1.
    underlyings = [dict(sigma=sigma, q=Q)]
    steps, dt = mtf_simulation_axis(script, maturity, [mark, maturity], True)
    dt = durations(dt, steps)
    expiry = maturity - mark
    quantiles = [.05, .50, .95]
    errors = {16: [], 128: []}
    for seed, n_outer in [(7, 128), (41, 256), (97, 256)]:
        paths, _, _ = _mtf_outer_state('constant', underlyings, UNIT, RATE, [mark, maturity],
                                        n_outer, seed, None, dt)
        spot = paths[step_at(dt, mark), 0]
        variance = sigma * math.sqrt(expiry)
        d1 = (np.log(spot) + (RATE - Q + .5 * sigma**2) * expiry) / variance
        exact = 100 * (spot * math.exp(-Q * expiry) * np.array([_norm_cdf(x) for x in d1])
                       - math.exp(-RATE * expiry) * np.array([_norm_cdf(x - variance) for x in d1]))
        for n_inner in errors:
            fan = run_mark_to_future(script, underlyings, UNIT, RATE, maturity, 10.,
                                     aligned_grid=True, mtm_dates=[mark], n_outer=n_outer,
                                     n_inner=n_inner, seed=seed)
            simulated = np.quantile(fan['results'][0]['pvs'], quantiles)
            errors[n_inner].extend(np.abs(simulated - np.quantile(exact, quantiles)))
    # Match the outer paths before comparing quantiles so this tests inner noise.
    assert np.mean(errors[128]) < np.mean(errors[16])
