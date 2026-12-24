"""Analytic controls for the aligned Mark-to-Future term structure."""
import math

import numpy as np
import pytest

from backend.app.core.payscript.mark_to_future import run_mark_to_future
from backend.app.core.payscript.monte_carlo import run_mc
from backend.app.core.payscript.mtf_drilldown import run_mtf_drilldown
from backend.app.core.payscript.parser import parse_script


YIELD_CURVE = [[.25, .01], [.75, .04], [1.25, .07]]
DIVIDEND_CURVE = [[.25, .08], [.75, .04], [1., .02]]
MATURITY = 1.
PAYMENT = 1.1
MARKS = [.125, .375, .875, MATURITY, 1.05, PAYMENT]
OPTIONS = {
    'aligned_grid': True,
    'allow_deterministic_curves': True,
    'n_outer': 4,
    'n_inner': 6,
    'mtm_dates': MARKS,
    'maturity_payment_t': PAYMENT,
    'yield_curve': YIELD_CURVE,
}


def discount_at_origin(t):
    """Zero-rate interpolation oracle, independent of the MTF helpers."""
    maturities, rates = np.asarray(YIELD_CURVE).T
    return math.exp(-t * float(np.interp(t, maturities, rates)))


def test_curve_drift_and_exact_payment_share_one_clock_before_and_after_maturity():
    script = parse_script('AT MATURITY:\n  PAY WOF')
    underlyings = [dict(name='Test', sigma=0., q=.08, dividend_curve=DIVIDEND_CURVE)]
    fan = run_mark_to_future(script, underlyings, [[1.]], .02, MATURITY, 100., **OPTIONS)
    dividend_integral = .25 * .08 + .5 * .04 + .25 * .02
    payoff = math.exp(-dividend_integral) / discount_at_origin(MATURITY)
    origin_pv = discount_at_origin(PAYMENT) * payoff
    for row in fan['results']:
        t = row['t']
        expected = 0. if t == PAYMENT else 100 * origin_pv / discount_at_origin(t)
        assert row['pvs'] == pytest.approx([expected] * 4, abs=5.1e-5)
        if MATURITY <= t < PAYMENT:
            assert row['pending_pvs'] == pytest.approx([expected] * 4)
    assert fan['results'][-1]['settled_flows'][0][0]['amount'] == pytest.approx(payoff)
    reference = run_mc(script, underlyings, [[1.]], .02, MATURITY, 16, yield_curve=YIELD_CURVE,
                       maturity_payment_t=PAYMENT, additional_grid_dates=MARKS,
                       deterministic_payment_discount=discount_at_origin)
    assert reference['price'] == pytest.approx(origin_pv)
    for t in [.375, 1.05]:
        scenario = run_mtf_drilldown(script, underlyings, [[1.]], .02, MATURITY, 100.,
                                    t, [0], **OPTIONS)['scenarios'][0]
        assert scenario['sum_pv'] == pytest.approx(100 * origin_pv / discount_at_origin(t), abs=1e-5)
        assert scenario['mtf'] == pytest.approx(scenario['sum_pv'])
        assert scenario['final']['pv_at_0'] == pytest.approx(100 * origin_pv)


def test_acquired_receivable_uses_curved_discount_at_the_exact_off_grid_payment():
    script = parse_script('AT MATURITY:\n  PAY 999')
    claims = [dict(observation_t=-.02, payment_t=PAYMENT, amount=1.08, lbl='Créance')]
    fan = run_mark_to_future(script, [dict(sigma=.2,q=0.)], [[1.]], .02, 0., 100.,
                             initial_flows=claims, initial_terminated=True, **OPTIONS)
    for row in fan['results'][:-1]:
        ratio = discount_at_origin(PAYMENT) / discount_at_origin(row['t'])
        assert row['pvs'] == pytest.approx([108. * ratio] * 4)
        assert row['unsettled_flows'][0][0]['df'] == pytest.approx(ratio)
    assert fan['results'][-1]['pvs'] == [0.] * 4


def test_flat_smile_dupire_agrees_with_gbm_on_the_same_nonflat_carry_and_clock():
    script = parse_script('AT MATURITY:\n  PAY MAX(WOF - 1, 0)')
    surface = dict(atm_nodes=[[1., .2], [2., .2]], rho=-.5, eta=0., max_expiry=2.)
    underlyings = [dict(name='Test', sigma=.2, q=.08, dividend_curve=DIVIDEND_CURVE, vol_surface=surface)]
    gbm = run_mark_to_future(script, underlyings, [[1.]], .02, MATURITY, 100., **OPTIONS)
    dupire = run_mark_to_future(script, underlyings, [[1.]], .02, MATURITY, 100., model='localvol', **OPTIONS)
    for left, right in zip(gbm['results'], dupire['results'], strict=True):
        assert left['pvs'] == pytest.approx(right['pvs'], abs=1e-4)


@pytest.mark.parametrize(
    'model, flags, expected',
    [
        ('constant', {'allow_deterministic_curves': False}, 'courbe de taux'),
        ('sabr', {}, 'SABR|Heston QE et LSV qualifié'),
        ('constant', {'sigma_r': .01}, 'taux stochastiques'),
        ('constant', {'outer_simulator': object()}, 'courbe de taux'),
    ],
)
def test_curves_stay_guarded_for_out_of_scope_paths(model, flags, expected):
    with pytest.raises(ValueError, match=expected):
        run_mark_to_future(parse_script('AT MATURITY:\n  PAY 1'), [dict(q=0.)], [[1.]],
                           .02, MATURITY, 100., model=model, **{**OPTIONS, **flags})
