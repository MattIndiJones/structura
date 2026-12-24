"""Independent discount, price/quote and sensitivity oracles for the Equity engine."""
from datetime import date
import math

import numpy as np
import pytest

from backend.app.core.compute.pricers.mtf import freeze_mtf_script, price_mtf_job
from backend.app.core.payscript.greeks import compute_greeks
from backend.app.core.payscript.local_vol import _build_dividend_step_matrix
from backend.app.core.payscript.monte_carlo import run_mc
from backend.app.core.payscript.parser import parse_script
from backend.app.core.valuation_context import ValuationContext, run_valuation, valuation_context_from_dict
from backend.tests.test_mtf_curves import DIVIDEND_CURVE, MATURITY, PAYMENT, YIELD_CURVE, discount_at_origin


def _zero_discount(t, curve, fallback=0.):
    zero = float(np.interp(t, [x[0] for x in curve], [x[1] for x in curve])) if curve else fallback
    return math.exp(-t * zero)


def test_forward_off_grid_phase_one_divergence_is_removed_in_pricer_and_mtf():
    source = 'AT MATURITY:\n  PAY WOF'
    script = parse_script(source)
    uls = [dict(name='Test', sigma=0., q=.08, dividend_curve=DIVIDEND_CURVE)]
    context = ValuationContext(uls, [[1.]], .02, MATURITY, 16, 'constant',
                              yield_curve=YIELD_CURVE, maturity_payment_t=PAYMENT, script_text=source)
    exact = discount_at_origin(PAYMENT) / discount_at_origin(MATURITY) * math.exp(
        -(.25 * .08 + .5 * .04 + .25 * .02))
    # Historical ordinary price was 94.51760% with the same terms and 52 steps/year.
    assert 100 * exact == pytest.approx(94.44996146824, abs=1e-10)
    quote = run_valuation(script, context)
    assert sum(row['pv'] for row in quote['flux_table'].values()) / context.N == pytest.approx(exact, abs=1e-13)
    fan = price_mtf_job(dict(context=context.to_dict(), script=freeze_mtf_script(script, source), settings=dict(
        mtm_dates=[.25, .6, 1., 1.1], n_outer=8, n_inner=9, n_dates=4,
        initial_terminated=False, initial_flows=[])))
    assert fan['main_price'] == 100 * quote['price'] == 94.45
    assert fan['pricing_reconciliation']['discount_convention'] == 'EXACT_ZERO_PILLARS'
    assert fan['pricing_reconciliation']['reference_steps'] > fan['pricing_reconciliation']['ordinary_grid_steps']


def test_archived_context_without_numerical_profile_replays_the_old_payment_convention():
    source = 'AT MATURITY:\n  PAY WOF'
    script = parse_script(source)
    assets = [dict(name='Test', sigma=0., q=.08, dividend_curve=DIVIDEND_CURVE)]
    new = ValuationContext(assets, [[1.]], .02, MATURITY, 16, 'constant',
                           yield_curve=YIELD_CURVE, maturity_payment_t=PAYMENT, script_text=source)
    archived = new.to_dict()
    archived.pop('numerical_profile')
    replay = valuation_context_from_dict(archived)
    assert run_valuation(script, replay)['price'] == 0.945176
    assert run_valuation(script, valuation_context_from_dict(replay.to_dict()))['price'] == 0.945176
    assert run_valuation(script, valuation_context_from_dict(new.to_dict()))['price'] == 0.944500


def test_archived_dividend_bucket_uses_the_literal_end_of_the_grid_step():
    assets = [dict(q=.04, dividend_curve=[[.25, .04], [1., .02]])]
    dt = .25 + 4e-13
    assert _build_dividend_step_matrix(assets, 2, dt, legacy_grid_pricing=True).ravel().tolist() == [.02, .02]
    assert _build_dividend_step_matrix(assets, 2, dt).ravel().tolist() == [.04, .02]


@pytest.mark.parametrize('curve', [
    [[.2, -.012], [.7, .015], [1.4, .037]],
    [[.2, .039], [.7, .024], [1.4, .012]],
    [[.2, -.009], [.7, .035], [1.4, -.021]],
    [[.2, -.013], [.7, -.02], [1.4, -.027]],
    [[.2, .023], [.7, .023], [1.4, .023]],
    [],
])
def test_exact_discount_at_each_coupon_and_delayed_maturity_on_three_grids(curve):
    script = parse_script('AT .31:\n  PAY .04 "C1"\nAT .72:\n  PAY .05 "C2"\nAT MATURITY:\n  PAY 1 "Capital"')
    script.events[0].payment_dates = [.377]
    script.events[1].payment_dates = [.783]
    terms = [(.377, .04), (.783, .05), (1.107, 1.)]
    value_date = .031
    funding = [[.2, .007], [.8, .019], [1.3, .011]]
    for frequency in [52, 104, 208]:
        mc = run_mc(script, [dict(sigma=.16, q=.01)], [[1.]], .023, 1., 12,
                    yield_curve=curve, funding_curve=funding, steps_per_year=frequency,
                    maturity_payment_t=terms[-1][0], value_date_t=value_date)
        ds = lambda t: _zero_discount(t, curve, .023) * _zero_discount(t, funding)
        entries = sorted(mc['flux_table'].values(), key=lambda row: row['t_pay'])
        assert [row['t_pay'] for row in entries] == [payment for payment, _ in terms]
        for row, (payment, amount) in zip(entries, terms, strict=True):
            assert row['pv'] / 12 == pytest.approx(amount * ds(payment) / ds(value_date), abs=1e-14)
        assert mc['price'] == round(sum(amount * ds(payment) / ds(value_date) for payment, amount in terms), 6)


def test_deterministic_rho_and_funding_sensitivity_use_contractual_payment():
    script = parse_script('AT MATURITY:\n  PAY 1')
    payment, settlement = 1.129, .034
    rates, funding = [[.25, -.008], [1.25, .029]], [[.5, .012], [1.5, .022]]
    greeks = compute_greeks(script, [dict(sigma=.2, q=.01)], [[1.]], .02, 1., 1000, 'constant', 42,
                            {}, selected=['rho', 'credit'], yield_curve=rates, funding_curve=funding,
                            maturity_payment_t=payment, value_date_t=settlement)
    base = _zero_discount(payment, rates) * _zero_discount(payment, funding) / (
        _zero_discount(settlement, rates) * _zero_discount(settlement, funding))
    shift = .01 * (payment - settlement)
    expected_price_change = base * (math.exp(-shift) - math.exp(shift)) / .02
    assert greeks['rho'] == pytest.approx(expected_price_change, abs=1.1e-4)
    assert greeks['credit'] == greeks['rho']


def test_same_draws_same_grid_reconcile_pricer_settlement_basis_to_mtf_under_q_and_pq():
    source = 'AT MATURITY:\n  PAY MAX(WOF - 1, 0)'
    script = parse_script(source)
    uls = [dict(name='Test', sigma=.21, q=.017)]
    marks, value_date, seed = [.29, .59, 1., 1.06], .035, 19
    ctx = ValuationContext(uls, [[1.]], .018, 1., 128, 'constant', seed=seed, yield_curve=YIELD_CURVE,
                          value_date_t=value_date, maturity_payment_t=1.06, script_text=source)
    settings = dict(mtm_dates=marks, n_outer=10, n_inner=12, n_dates=4, initial_terminated=False,
                    initial_flows=[dict(amount=.012, payment_t=.3, observation_t=-.02, lbl='Créance')])
    script_payload = freeze_mtf_script(script, source)
    q_fan = price_mtf_job(dict(context=ctx.to_dict(), settings=settings, script=script_payload))
    from dataclasses import replace
    pricer = run_valuation(script, replace(ctx, seed=q_fan['reference_seed']),
                           additional_grid_dates=marks, acquired_cashflows=settings['initial_flows'])
    p_fan = price_mtf_job(dict(context=ctx.to_dict(), script=script_payload, settings={
        **settings, 'physical_projection': {'convention': 'risk_premium', 'values': [.05]},
    }))
    exact_df = discount_at_origin(value_date)
    recon = q_fan['pricing_reconciliation']
    assert q_fan['main_price'] == p_fan['main_price']
    assert recon == p_fan['pricing_reconciliation']
    assert recon['measure'] == 'Q'
    assert recon['settlement_discount_factor'] == pytest.approx(exact_df, abs=1e-15)
    # Both MC prices are rounded to the closest 1e-6 of nominal independently.
    assert q_fan['main_price'] / 100 == pytest.approx(pricer['price'] * exact_df, abs=1.01e-6)
    assert recon['unpaid_at_origin_pct'] == pytest.approx(.012 * discount_at_origin(.3) * 100)


def test_pricer_and_mtf_agree_on_in_life_acquired_coupon(monkeypatch):
    from backend.app.api import inlife, pricing
    from backend.app.core.schemas import MtfRequest
    from backend.tests.test_inlife_pricing import _historique, _requete, CALENDRIER, USER

    req = _requete(
        script='CONSTAT() OBS\nAT OBS:\n  PAY .02 "Coupon"\nAT MATURITY:\n  PAY 1',
        valuation_date=date(2024, 9, 17), yield_curve=[[.25, .01], [1.5, .04], [3., .06]],
        constats={'OBS': {**CALENDRIER['OBS'], 'settlement_lag': 3}},
    )
    monkeypatch.setattr(inlife, 'load_hist_prices', lambda _, start, end, **kwargs:
                        _historique(date.fromisoformat(start), date.fromisoformat(end), 90.))
    pricer = inlife.price_in_life(req, USER)
    for date_row in pricer['past']['realized_flows']:
        assert date_row['payment_date'] == '2024-09-19'
    assert pricer['acquired_pv'] > 0.
    fan = pricing.mtf_endpoint(MtfRequest(**req.model_dump(), main_price=100. * pricer['price'],
                                         reference_paths=1000, n_outer=20, n_inner=50, n_dates=2))
    assert fan['main_price'] / 100 == pytest.approx(pricer['price'], abs=1e-6)
    assert fan['pricing_reconciliation']['unpaid_at_origin_pct'] == pytest.approx(100 * pricer['acquired_pv'])


def test_observed_pricer_quote_only_gets_sampling_interval_on_matching_context_and_grid():
    from backend.app.api.pricing import mtf_endpoint, price_endpoint
    from backend.app.core.schemas import MtfRequest, PricingRequest

    terms = dict(script='AT MATURITY:\n  PAY MAX(WOF - 1, 0)', underlyings=[dict(name='Test', sigma=.22, q=.02)],
                 corr_matrix=[[1.]], r=.025, T=1., model='constant',
                 yield_curve=[[.25, .02], [1., .03], [2., .045]])
    quote = price_endpoint(PricingRequest(**terms, N=1000))
    common = dict(main_price=100 * quote.price, reference_paths=1000, n_outer=20, n_inner=50,
                  n_dates=3, pricer_receipt=quote.pricing_receipt)
    same = mtf_endpoint(MtfRequest(**terms, **common, mtm_dates=[.25, .5, .75]))
    observed = same['pricing_reconciliation']['observed_pricer']
    assert observed['status'] in {'within_sampling_interval', 'outside_sampling_interval'}
    assert observed['combined_se_pct'] > 0.
    assert observed['difference_bp'] == pytest.approx(100 * (same['main_price'] - quote.price * 100))

    extra_step = mtf_endpoint(MtfRequest(**terms, **common, mtm_dates=[.263, .5, .75]))
    observed = extra_step['pricing_reconciliation']['observed_pricer']
    assert observed['status'] == 'different_grid'
    assert 'difference_ci95_bp' not in observed

    bumped = mtf_endpoint(MtfRequest(**(terms | dict(r=.03)), **common, mtm_dates=[.25, .5, .75]))
    observed = bumped['pricing_reconciliation']['observed_pricer']
    assert observed['status'] == 'different_context'
    assert observed['differences'] == ['market_and_calibration']
    assert 'difference_ci95_bp' not in observed

    invalid = mtf_endpoint(MtfRequest(**terms, **(common | dict(pricer_receipt={})), mtm_dates=[.25, .5, .75]))
    assert invalid['pricing_reconciliation']['observed_pricer']['status'] == 'invalid_receipt'
    assert invalid['main_price'] == same['main_price']
