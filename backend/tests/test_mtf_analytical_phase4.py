"""Independent checks of the payoff proof and conditional GBM values."""

import math
from dataclasses import replace
from datetime import date

import numpy as np
import pytest
from scipy.integrate import quad
from scipy.special import ndtri

from backend.app.core.payscript.mtf_analytical import prepare_analytical_repricing
from backend.app.core.payscript.parser import parse_script, resolve_constats
from backend.app.core.payscript.templates import TEMPLATES


def _plan(payoff, *, params=None, underlying=None, maturity=2., **kwargs):
    script = parse_script(payoff)
    plan, reason = prepare_analytical_repricing(script, maturity, params, [underlying or {'sigma': .2}], **kwargs)
    assert reason is None
    return plan


def _cdf(x):
    return .5 * math.erfc(-x / math.sqrt(2.))


def test_call_put_parity_across_spots_and_delayed_payment():
    r, q, sigma, t, maturity, payment, strike = .031, .018, .27, .61, 2., 2.43, 1.05
    u = {'q': q, 'sigma': sigma}
    call = _plan('AT MATURITY:\n    PAY MAX(0., S[1]-1.05)', underlying=u, r=r, maturity_payment_t=payment)
    put = _plan('AT MATURITY:\n    PAY MAX(0., 1.05-BOF)', underlying=u, r=r, maturity_payment_t=payment)
    forward_plan = _plan('AT MATURITY:\n    PAY BASKET()-1.05', underlying=u, r=r, maturity_payment_t=payment)
    spots = np.array([0., .05, .6, strike - 1e-8, strike, strike + 1e-8, 1.3, 10.])
    forwards = spots * np.exp((r-q)*(maturity-t))
    df = math.exp(-r*(payment-t))
    call_values, put_values = call.value(t, spots), put.value(t, spots)
    np.testing.assert_allclose(call_values-put_values, df*(forwards-strike), atol=2e-15)
    np.testing.assert_allclose(forward_plan.value(t, spots), df*(forwards-strike), atol=2e-15)
    for spot_forward, call_value, put_value in zip(forwards[1:], call_values[1:], put_values[1:]):
        vs = sigma * math.sqrt(maturity-t)
        d1 = math.log(spot_forward/strike)/vs + .5*vs
        d2 = d1-vs
        assert call_value == pytest.approx(df*(spot_forward*_cdf(d1)-strike*_cdf(d2)), abs=1e-14)
        assert put_value == pytest.approx(df*(strike*_cdf(-d2)-spot_forward*_cdf(-d1)), abs=1e-14)
    assert call_values[0] == 0.
    assert put_values[0] == pytest.approx(df*strike)


def test_digital_portfolio_uses_forward_variance_curve_and_absolute_cash_dates():
    script = '''PARAM K = 1.05
AT 0.25:
    PAY 0.02 "Fixed coupon"
AT MATURITY:
    IF WOF >= K:
        PAY WOF * 0.8 "Asset digital"
    ELSE:
        PAY 0.4 "Cash digital"
    PAY 0.25 * INDIC(WOF >= K) "Additional cash digital"
'''
    u = {'q': .01, 'dividend_curve': [[1., .01], [2., .025]],
         'vol_surface': {'atm_nodes': [[1., .2], [2., .27]], 'max_expiry': 3.}}
    mark, spot, payment = .5, 1.03, 2.5
    plan = _plan(script, underlying=u, maturity_payment_t=payment, gbm_atm_curve=True,
                 yield_curve=[[.5, .012], [1., .02], [2., .03], [2.5, .036]], r=.01)
    forward = spot * math.exp(.03*2. - .012*.5 - .01*.5 - .025)
    variance = 2.*.27**2 - .5*.2**2
    d1 = (math.log(forward/1.05) + variance/2.)/math.sqrt(variance)
    d2 = d1 - math.sqrt(variance)
    df = math.exp(-.036*payment+.012*mark)
    oracle = df*(.8*forward*_cdf(d1) + .4*_cdf(-d2) + .25*_cdf(d2))
    assert float(plan.value(mark, spot)) == pytest.approx(oracle, abs=1e-14)
    rows = {r['lbl']: r for r in plan.flow_rows(mark, spot)}
    assert set(rows) == {'Additional cash digital', 'Asset digital', 'Cash digital'}
    assert all(r['payment_t'] == payment and r['observation_t'] == 2. for r in rows.values())
    assert rows['Asset digital']['proba'] == pytest.approx(100.*_cdf(d2), abs=.0005)
    assert rows['Cash digital']['proba'] == pytest.approx(100.*_cdf(-d2), abs=.0005)
    assert sum(r['pv'] for r in rows.values()) == pytest.approx(100.*oracle, abs=1.5e-6)
    assert plan.value(2., spot) == 0.
    assert plan.flow_rows(2.1, spot) == []


def test_exact_digital_equality_and_null_strike_with_no_diffusion():
    plan = _plan('''AT MATURITY:
    IF WOF > 1:
        PAY 2
    ELSE IF WOF = 1:
        PAY 1
    ELSE:
        PAY 0.5
    PAY MAX(0, WOF-0)
    PAY MAX(0, -0.5-WOF)
''', underlying={'sigma': 0., 'q': 0.})
    np.testing.assert_array_equal(plan.value(1., [0., .99, 1., 1.01]), [.5, 1.49, 2., 3.01])


def test_joint_conditions_and_piecewise_model_against_quadrature():
    plan = _plan('''AT MATURITY:
    IF WOF > 0.85 AND (WOF <= 1.15 OR WOF > 1.4):
        PAY ABS(WOF - 1)
    ELSE:
        PAY 0.03
''', underlying={'sigma': .21, 'q': .01}, r=.032)
    spot, mark = 1.12, .8
    drift = (.032-.01-.5*.21**2)*(2.-mark)
    sd = .21*math.sqrt(2.-mark)

    def integrand(z):
        terminal = spot * math.exp(drift + sd*z)
        amount = abs(terminal-1.) if .85 < terminal <= 1.15 or terminal > 1.4 else .03
        return amount*math.exp(-z*z/2.)/math.sqrt(2.*math.pi)

    cutoffs = [(math.log(k/spot)-drift)/sd for k in (.85, 1., 1.15, 1.4)]
    expected, _ = quad(integrand, -10., 10., points=cutoffs, epsabs=1e-14)
    assert plan.value(mark, spot) == pytest.approx(math.exp(-.032*(2.-mark))*expected, abs=1e-14)


def test_absolute_deterministic_payment_dates_and_official_memo_override():
    script = parse_script('''PARAM COUPON = 0.07
AT 1:
    PAY COUPON
AT MATURITY:
    PAY 1
''')
    script = replace(script, events=[replace(script.events[0], payment_dates=[1.8]), script.events[1]])
    plan, reason = prepare_analytical_repricing(script, 2., {'COUPON': .08}, [{'sigma': .2}],
                                               r=.03, state={'memo_init': {'COUPON': .09}}, maturity_payment_t=2.2)
    assert reason is None
    assert plan.value(.5, 1.03) == pytest.approx(.09*math.exp(-.03*1.3)+math.exp(-.03*1.7))
    assert plan.value(1., .96) == pytest.approx(math.exp(-.03*1.2))
    assert plan.value(2., 1.09) == 0.
    assert [row['payment_t'] for row in plan.flow_rows(.5, 1.03)] == [1.8, 2.2]


def test_real_call_template_after_calendar_resolution_and_independent_mc():
    script = resolve_constats(parse_script(TEMPLATES['call']['script']), {
        'StartDate': '2026-01-05', 'MaturityDate': '2028-01-05',
    }, anchor=date(2026, 1, 5), currency='EUR')
    maturity = script.events[0].dates[0]
    spot, mark, rate, dividend, sigma = 1.02, .38, .025, .04, .31
    plan, reason = prepare_analytical_repricing(script, maturity, {'STRIKE': 1.}, [{'sigma': sigma, 'q': dividend}], r=rate)
    assert reason is None
    assert plan.flow_rows(mark, spot)[0]['lbl'] == 'Call'
    z = np.random.default_rng(42).standard_normal(240_000)
    tau = maturity-mark
    payoff = math.exp(-rate*tau) * np.maximum(0., spot*np.exp((rate-dividend-.5*sigma**2)*tau+sigma*math.sqrt(tau)*z)-1.)
    assert float(plan.value(mark, spot)) == pytest.approx(payoff.mean(), abs=3.5*payoff.std(ddof=1)/math.sqrt(len(z)))


def test_conditional_mark_quantiles_against_monotone_lognormal_oracle():
    r, q, sigma, t, strike = .019, .01, .28, 1.2, 1.04
    plan = _plan('AT MATURITY:\n    PAY MAX(0., WOF-1.04)', underlying={'sigma': sigma, 'q': q}, r=r)
    # Evaluate on midpoint quantiles of the continuous outer distribution.
    probabilities = (np.arange(100_000)+.5)/100_000
    spots = np.exp((r-q-.5*sigma**2)*t + sigma*math.sqrt(t)*ndtri(probabilities))
    requested = np.array([.05, .5, .95])
    spot_quantiles = np.exp((r-q-.5*sigma**2)*t + sigma*math.sqrt(t)*ndtri(requested))
    tau = 2.-t
    f = spot_quantiles * math.exp((r-q)*tau)
    s = sigma*math.sqrt(tau)
    d1 = np.log(f/strike)/s+.5*s
    oracle = math.exp(-r*tau)*(f*np.array([_cdf(x) for x in d1])-strike*np.array([_cdf(x-s) for x in d1]))
    np.testing.assert_allclose(np.interp(requested, probabilities, plan.value(t, spots)), oracle, rtol=1e-6, atol=1e-10)


@pytest.mark.parametrize(('source', 'kwargs'), [
    ('AT MATURITY:\n    PAY WOF_MIN', {}),
    ('AT MATURITY:\n    PAY REALVOL', {}),
    ('AT MATURITY:\n    PAY MAX(0, WOF * WOF - 1)', {}),
    ('AT MATURITY:\n    PAY 1 / WOF', {}),
    ('AT 1:\n    PAY WOF\nAT MATURITY:\n    PAY 1', {}),
    ('AT 1:\n    IF WOF > 1:\n        PAY 1\n        STOP\nAT MATURITY:\n    PAY 1', {}),
    ('SET MEMORY = 0\nAT MATURITY:\n    PAY MEMORY', {}),
    ('AT MATURITY:\n    PAY 1', {'model': 'localvol'}),
    ('AT MATURITY:\n    PAY 1', {'strike_set_t': .25}),
    ('AT MATURITY:\n    PAY 1', {'sigma_r': .01}),
    ('AT MATURITY:\n    PAY 1', {'state': {'memo_init': [{}, {}]}}),
])
def test_unsupported_products_fail_with_an_explicit_reason(source, kwargs):
    plan, reason = prepare_analytical_repricing(parse_script(source), 2., {}, [{'sigma': .2}], **kwargs)
    assert plan is None
    assert reason
