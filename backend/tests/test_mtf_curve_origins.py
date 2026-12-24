import math
from datetime import date

import numpy as np
import pytest
from fastapi import HTTPException

from backend.app.api import inlife, pricing
from backend.app.core.curve_origins import describe_booked_mtm_curves
from backend.app.core.payscript.mark_to_future import _mtf_discount, _mtf_market_terms
from backend.app.core.schemas import MtfRequest, PricingRequest
from backend.app.core.valuation_context import verify_pricing_receipt
from backend.tests.test_inlife_pricing import STRIKE, USER, _historique, _requete


VALUE = date(2025, 6, 14)
RATES = [[.25, -.008], [1.5, .04], [3., .026]]
DIVIDENDS = [[.5, .03], [1.25, 0.], [3., .041]]
CURVE_ORIGIN = {
    'version': 1, 'origin': 'valuation_market', 'reference_date': VALUE,
    'market_as_of': date(2025, 6, 13), 'source': 'manual', 'snapshot_id': 'synthetic-valuation',
}


def _priced_contract(monkeypatch, **kwargs):
    source = _requete().underlyings[0].model_copy(update={'q': .03, 'dividend_curve': DIVIDENDS})
    monkeypatch.setattr(inlife, 'load_hist_prices', lambda _tickers, start, end, **_kw:
                        _historique(date.fromisoformat(start), date.fromisoformat(end), 90.))
    return _requete(script='AT MATURITY:\n  PAY 1', valuation_date=VALUE, N=1000,
                    underlyings=[source], yield_curve=RATES, **kwargs)


def test_dated_residual_curves_are_not_shifted_and_reconcile_mtf(monkeypatch):
    request = _priced_contract(monkeypatch, curve_origin=CURVE_ORIGIN)
    quote = inlife.price_in_life(request, USER)
    fan = pricing.mtf_endpoint(MtfRequest(**request.model_dump(), main_price=100. * quote['price'],
                                         reference_paths=1000, n_outer=20, n_inner=64, n_dates=3))
    valuation = quote['valuation_context']
    assert valuation['yield_curve'] == RATES
    np.testing.assert_allclose(valuation['underlyings'][0]['dividend_curve'], DIVIDENDS, atol=1e-14)
    assert fan['main_price'] == pytest.approx(100. * quote['price'])
    factor = math.exp(-valuation['maturity_payment_t'] * np.interp(
        valuation['maturity_payment_t'], *np.asarray(RATES).T,
    ))
    assert quote['price'] == pytest.approx(factor, abs=1.01e-6)
    assert quote['curve_conventions']['reference_date'] == VALUE.isoformat()
    assert quote['curve_conventions']['market_as_of'] == '2025-06-13'
    assert quote['curve_conventions']['projection'] == 'deterministic_forward_from_valuation'
    assert fan['curve_conventions'] == quote['curve_conventions']
    assert quote['pricing_receipt']['pricing_input']['curve_origin']['source'] == 'manual'


def test_legacy_replay_preserves_pillar_treatment_and_historical_receipt_shape(monkeypatch):
    request = _priced_contract(monkeypatch)
    quote = inlife.price_in_life(request, USER)
    elapsed = (VALUE - STRIKE).days / 365.25
    valuation = quote['valuation_context']
    assert valuation['yield_curve'] == [[tenor - elapsed, rate] for tenor, rate in RATES if tenor > elapsed]
    dividends = [[tenor - elapsed, rate] for tenor, rate in DIVIDENDS if tenor > elapsed]
    np.testing.assert_allclose(valuation['underlyings'][0]['dividend_curve'], dividends, atol=1e-14)
    assert valuation['underlyings'][0]['q'] == dividends[0][1]
    assert quote['curve_conventions']['origin'] == 'legacy'
    assert quote['curve_conventions']['warning']
    assert 'curve_origin' not in quote['pricing_receipt']['pricing_input']
    assert 'curve_origin' not in verify_pricing_receipt(quote['pricing_receipt'])['market_snapshot']


def test_explicit_curve_at_another_date_refuses_to_load_history(monkeypatch):
    request = _priced_contract(monkeypatch, curve_origin={
        'version': 1, 'origin': 'issuance_market', 'reference_date': STRIKE,
    })
    monkeypatch.setattr(inlife, 'load_hist_prices',
                        lambda *_args, **_kw: pytest.fail('Loaded history before checking curve date'))
    with pytest.raises(HTTPException, match='date de référence') as error:
        inlife.price_in_life(request, USER)
    assert error.value.status_code == 422


def test_issuance_pricer_receipt_rebuild_preserves_explicit_curve_metadata():
    terms = dict(script='AT MATURITY:\n  PAY 1', underlyings=[dict(name='Test', sigma=.22, q=.02)],
                 corr_matrix=[[1.]], T=1., N=1000, strike_date=STRIKE, yield_curve=RATES,
                 curve_origin={'version': 1, 'origin': 'issuance_market', 'reference_date': STRIKE})
    quote = pricing.price_endpoint(PricingRequest(**terms))
    snapshot = verify_pricing_receipt(quote.pricing_receipt)['market_snapshot']
    assert snapshot['curve_origin']['origin'] == 'issuance_market'
    assert snapshot['curve_origin']['reference_date'] == STRIKE.isoformat()
    assert quote.curve_conventions['warning'] is None


def test_frozen_deal_pillars_are_distinguished_from_a_new_market_curve():
    archived = dict(version=1, origin='issuance_market', reference_date=STRIKE.isoformat())
    report = describe_booked_mtm_curves(
        {'curve_origin': archived, 'yieldCurve': [{'T': 3., 'rate': 2.7}]}, VALUE,
        manual_rate=False, dividend_sources={'U1': 'booking', 'U2': 'current'},
    )
    assert report['snapshot_curve_origin'] == archived
    assert report['interest_rate'] == 'booked_zero_pillars_on_residual_clock'
    assert report['dividend_sources'] == {'U1': 'booking', 'U2': 'current'}
    assert report['warning']


@pytest.mark.parametrize('rate_curve', [
    [[.25, .02], [1.5, .02], [3., .02]],
    [[.25, .01], [1.5, .02], [3., .05]],
    [[.25, .03], [1.5, .02], [3., .01]],
    RATES,
])
def test_conditional_rate_and_dividend_compose_at_fractional_projection_dates(rate_curve):
    axis = np.array([0., .1, .53, 1.21, 1.67, 2.4])
    intervals = np.diff(axis)
    market = _mtf_market_terms([{'q': .03, 'dividend_curve': DIVIDENDS}], .02, intervals, rate_curve)
    rates, dividends = market
    origin_discount = _mtf_discount(.02, rate_curve)
    dividend_log_discount = np.r_[0., -np.cumsum(dividends[:, 0] * intervals)]
    from_time, to_time = axis[2], axis[-1]
    residual_df = origin_discount(from_time, to_time)
    assert origin_discount(0., from_time) * residual_df == pytest.approx(origin_discount(0., to_time), abs=1e-14)
    assert residual_df == pytest.approx(math.exp(-rates.step_fwd[2:] @ intervals[2:]), abs=1e-14)
    residual_dividend = math.exp(dividend_log_discount[-1] - dividend_log_discount[2])
    assert residual_dividend == pytest.approx(math.exp(-.041 * (to_time - 1.25)), abs=1e-14)
    assert math.exp(dividend_log_discount[2]) * residual_dividend == pytest.approx(
        math.exp(dividend_log_discount[-1]), abs=1e-14,
    )
    forward = .72 * residual_dividend / residual_df
    assert forward == pytest.approx(.72 * math.exp(
        (rates.step_fwd[2:] - dividends[2:, 0]) @ intervals[2:]
    ), abs=1e-14)
