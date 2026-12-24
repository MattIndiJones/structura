"""Exercise Phase 4 through the Pricer API, admitted worker and detail."""

import math
import pickle
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from fastapi.encoders import jsonable_encoder

from backend.app.api import inlife, pricing, pricing_jobs
from backend.app.core.compute.interactive import execute
from backend.app.core.schemas import MtfRequest
from backend.tests.test_booked_pricer_official_history import (
    _detail_request_for, _mtf_request_for, booked_pricer,
)
from backend.tests.test_inlife_pricing import _historique
from backend.tests.test_review_fixes_2026_10_24 import payload


def _draft(**changes):
    request = payload(strike_date='2026-01-01', payment_date='2027-02-01')
    request.update(script='AT MATURITY:\n  PAY 0.1 "Coupon fixe"\n  PAY MAX(0, WOF - 1) "Call"',
                   main_price=25., T=1., n_outer=24, n_inner=50, n_dates=3,
                   reference_paths=1000, inner_rng='scenario_v1', engine_mode='auto',
                   mtm_dates=[.3, 1., 1.04, 1.1])
    return request | changes


def _post(client, data):
    response = client.post('/api/mtf', json=data)
    assert response.status_code == 200, response.text
    return response.json()


def test_http_analytic_has_no_inner_sampling_and_reconciles_the_drilldown(authenticated_client):
    authenticated_client.app.include_router(pricing.router)
    request = _draft(engine_mode='analytical_repricing')
    fan = _post(authenticated_client, request)
    assert fan['execution']['engine'] == 'analytical_repricing'
    assert fan['results'][0]['tower_check']['inner_se_pct'] == 0.
    assert fan['results'][0]['n_alive'] == request['n_outer']
    assert fan['results'][1]['n_pending_settlement'] == request['n_outer']
    assert fan['results'][2]['n_pending_settlement'] == request['n_outer']
    assert fan['results'][3]['pvs'] == [0.] * request['n_outer']
    alternate = _post(authenticated_client, request | {'n_inner': 5000})
    assert alternate['n_inner'] == 5000
    assert alternate['calculation_budget']['work_units'] == fan['calculation_budget']['work_units']
    assert [row['pvs'] for row in alternate['results']] == [row['pvs'] for row in fan['results']]

    payment = round((date(2027, 2, 1) - date(2026, 1, 1)).days/365.25, 6)
    for row in fan['results']:
        response = authenticated_client.post('/api/mtf/drilldown', json=request | {
            't': row['t'], 'scenario_ids': [0, 7], 'main_price': fan['main_price'],
            'context_fingerprint': fan['context_fingerprint'], 'mtm_dates': fan['mtm_dates'],
        })
        assert response.status_code == 200, response.text
        for scenario in response.json()['scenarios']:
            assert scenario['mtf'] == pytest.approx(row['pvs'][scenario['id']], abs=5.1e-5)
            assert scenario['sum_pv'] == pytest.approx(scenario['mtf'], abs=2e-6)
            if row['t'] < 1.:
                assert {flow['status'] for flow in scenario['future_flows']} == {'CONDITIONAL'}
            elif row['t'] < payment:
                assert {flow['status'] for flow in scenario['future_flows']} == {'ACQUIRED_UNPAID'}
                assert all(flow['payment_t'] == pytest.approx(payment) for flow in scenario['future_flows'])
                assert scenario['mtf'] == pytest.approx(
                    sum(flow['e_amount'] for flow in scenario['future_flows']) * math.exp(-.03*(payment-row['t'])), abs=1e-6)
            else:
                assert not scenario['future_flows']
                assert scenario['realized_cash'] >= 10.


def test_http_explicit_incompatibility_and_disclosed_auto_fallback(authenticated_client):
    authenticated_client.app.include_router(pricing.router)
    path_dependent = _draft(script='AT MATURITY:\n  PAY 1 - MAX(0, 0.65 - WOF_MIN)')
    for mode in ('exact_event_gbm', 'analytical_repricing'):
        response = authenticated_client.post('/api/mtf', json=path_dependent | {'engine_mode': mode})
        assert response.status_code == 422, response.text
        assert 'extrémum' in response.json()['detail']
    fallback = _post(authenticated_client, path_dependent)
    forced = _post(authenticated_client, path_dependent | {'engine_mode': 'legacy_full_grid_mc'})
    assert fallback['execution']['engine'] == 'legacy_full_grid_mc'
    assert fallback['execution']['requested_engine'] == 'auto'
    assert 'extrémum' in fallback['execution']['eligibility_note']
    assert [r['pvs'] for r in fallback['results']] == [r['pvs'] for r in forced['results']]

    early_recall = _draft(script='AT 0.5:\n  IF WOF >= 1:\n    PAY 1.04\n    STOP\nAT MATURITY:\n  PAY WOF')
    event = _post(authenticated_client, early_recall)
    assert event['execution']['engine'] == 'exact_event_gbm'
    assert 'arrêt' in event['execution']['eligibility_note']
    response = authenticated_client.post('/api/mtf', json=early_recall | {'engine_mode': 'analytical_repricing'})
    assert response.status_code == 422, response.text
    assert 'arrêt' in response.json()['detail']


@pytest.mark.parametrize('engine_mode', ['analytical_repricing', 'exact_event_gbm'])
def test_api_keeps_q_reference_and_pq_erp_zero_is_paired(engine_mode):
    request = _draft(engine_mode=engine_mode)
    if engine_mode == 'exact_event_gbm':
        request['script'] = 'AT 0.5:\n  IF WOF >= 1:\n    PAY 1.04\n    STOP\nAT MATURITY:\n  PAY WOF'
    neutral = pricing.mtf_endpoint(MtfRequest(**request))
    physical = {'projection_measure': 'P/Q', 'physical_projection': {'convention': 'risk_premium', 'values': [0.]}}
    zero = pricing.mtf_endpoint(MtfRequest(**(request | physical)))
    premium = pricing.mtf_endpoint(MtfRequest(**(request | physical | {
        'physical_projection': {'convention': 'risk_premium', 'values': [.11]},
    })))
    for path in ('main_price', 'reference_ci95', 'reference_seed', 'reference_paths'):
        assert neutral[path] == zero[path] == premium[path]
    assert premium['pricing_reconciliation']['measure'] == 'Q'
    assert zero['projection_measure'] == premium['projection_measure'] == 'P/Q'
    assert [r['pvs'] for r in neutral['results']] == [r['pvs'] for r in zero['results']]
    assert premium['results'][0]['pvs'] != neutral['results'][0]['pvs']


def test_booked_european_analytic_mark_keeps_official_strike_and_product_terms(booked_pricer, monkeypatch):
    request, user, _ = booked_pricer
    official_script = 'PARAM PARTICIPATION = 1.15\nAT MATURITY:\n  PAY PARTICIPATION * WOF "Participation"'
    load = inlife.load_product

    def product(*args, **kwargs):
        canonical = load(*args, **kwargs)
        canonical.terms.script = official_script
        canonical.terms.pricing_fields = lambda: {
            'user_params': {'PARTICIPATION': 1.15}, 'constats': {}, 'frozen_schedule': None,
        }
        return canonical

    monkeypatch.setattr(inlife, 'load_product', product)
    mtf = _mtf_request_for(request, script=official_script, constats={},
                           user_params={'PARTICIPATION': .05}, deal_contract_version=2,
                           product_id=14, product_terms_version=3, mtm_dates=[.3, .7],
                           engine_mode='auto', inner_rng='scenario_v1')
    fan = pricing.mtf_endpoint(mtf, user)
    assert fan['execution']['engine'] == 'analytical_repricing'
    assert fan['product_terms_version'] == 3
    assert fan['fixing_registry']['official_fixings'][0]['version_id'] == 1
    detail = pricing.mtf_drilldown_endpoint(_detail_request_for(mtf, fan), user)
    scenario = detail['scenarios'][0]
    assert scenario['path']['assets'][0][0] == pytest.approx(.25)
    remaining = (request.maturity_date-request.valuation_date).days/365.25
    payment = (request.payment_date-request.valuation_date).days/365.25
    q, mark, spot = request.underlyings[0].q, detail['t'], scenario['path']['assets'][0][detail['step_k']]
    expected = 115.*spot*math.exp((request.r-q)*(remaining-mark)-request.r*(payment-mark))
    assert scenario['mtf'] == pytest.approx(expected, abs=1e-4)
    assert scenario['mtf'] == pytest.approx(fan['results'][0]['pvs'][0], abs=5.1e-5)


def test_booked_official_terminal_fixing_survives_worker_boundary_in_auto(booked_pricer, monkeypatch):
    request, user, versions = booked_pricer
    valuation = request.maturity_date + timedelta(days=1)
    payment = (request.payment_date - valuation).days/365.25
    first_mark = 1/365.25
    monkeypatch.setattr(inlife, 'business_today', lambda: valuation)
    monkeypatch.setattr(inlife, 'load_hist_prices', lambda _, start, end, **kwargs:
                        _historique(date.fromisoformat(start), request.maturity_date - timedelta(days=1), 20.))
    mtf = _mtf_request_for(request, valuation_date=valuation, mtm_dates=[first_mark, payment],
                           engine_mode='auto', inner_rng='scenario_v1')

    def submit(kind, admitted, _user_id):
        queued = pickle.loads(pickle.dumps(admitted))
        assert (queued.product_id, queued.product_terms_version, queued.deal_contract_version) == (14, 3, 2)
        versions[3].status = 'PENDING'
        try:
            result = execute(kind, queued)
            assert result['ok'], result
            return result['result']
        finally:
            versions[3].status = 'VALIDATED'

    monkeypatch.setattr(pricing_jobs, 'get_runner', lambda: SimpleNamespace(submit=submit))
    fan = pricing_jobs.submit_mtf(mtf, user)
    assert fan['execution']['engine'] == 'known_cashflows_only'
    assert [row['version_id'] for row in fan['fixing_registry']['official_fixings']] == [1, 2, 3]
    expected = 122. * math.exp(-request.r*(payment-first_mark))
    assert fan['results'][0]['pvs'] == pytest.approx([expected] * mtf.n_outer)
    assert fan['results'][1]['pvs'] == [0.] * mtf.n_outer
    detail = pricing_jobs.submit_mtf_drilldown(_detail_request_for(mtf, fan), user)
    assert detail['fixing_registry'] == jsonable_encoder(fan['fixing_registry'])
    assert detail['scenarios'][0]['mtf'] == pytest.approx(expected, abs=1e-4)
    assert all(flow['status'] == 'ACQUIRED_UNPAID' for flow in detail['scenarios'][0]['future_flows'])
