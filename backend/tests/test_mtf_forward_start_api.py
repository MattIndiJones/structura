"""Reconcile the dated forward Pricer, fan and drill-down on one contract."""

import math
from datetime import date

import pytest
from fastapi import HTTPException

from backend.app.api import inlife, pricing
from backend.app.core.schemas import MtfDrilldownRequest, MtfRequest


ORIGIN = date(2026, 9, 3)
STRIKE = date(2026, 9, 15)
SETTLEMENT = date(2026, 9, 17)
MATURITY = date(2027, 9, 15)
PAYMENT = date(2027, 9, 20)
RATE = .03
DIVIDEND = .012


def _t(day):
    return (day - ORIGIN).days / 365.25


def _body(**overrides):
    return dict(script="AT MATURITY:\n  PAY WOF", r=RATE, corr_matrix=[[1.]],
                underlyings=[dict(name="S1", spot0=200., sigma=.0, q=DIVIDEND)],
                valuation_date=ORIGIN, strike_date=STRIKE, value_date=SETTLEMENT,
                maturity_date=MATURITY, payment_date=PAYMENT, settlement_ccy="EUR",
                T=(MATURITY - STRIKE).days / 365.25, N=1000, reference_paths=1000,
                main_price=100., n_outer=20, n_inner=50, mtm_dates=[6 / 365.25, .25, _t(PAYMENT)]) | overrides


def _by_date(fan, t):
    return next(row for row in fan["results"] if abs(row["t"] - t) < 1e-8)


def _drill(body, fan, t, ids=(0,)):
    return MtfDrilldownRequest(**(body | dict(t=t, scenario_ids=ids, main_price=fan["main_price"],
                                             context_fingerprint=fan["context_fingerprint"])))


@pytest.mark.parametrize("value_date", [SETTLEMENT, date(2026, 9, 10)])
def test_forward_mtf_has_same_present_value_as_the_dated_pricer(monkeypatch, value_date):
    def reject_history(*_args, **_kwargs):
        pytest.fail("No historical fixing is available before the contractual strike")

    monkeypatch.setattr(inlife, "load_hist_prices", reject_history)
    body = _body(value_date=value_date)
    price = inlife.price_in_life(inlife.InLifePricingRequest(**body), current=None)
    fan = pricing.mtf_endpoint(MtfRequest(**body))
    expected_p0 = math.exp(-RATE * _t(PAYMENT) + (RATE - DIVIDEND) * (_t(MATURITY) - _t(STRIKE)))
    assert price["pre_strike"] and price["price"] == pytest.approx(expected_p0, abs=1e-6)
    assert fan["pre_strike"] and not fan["in_life"]
    assert fan["origin_date"] == ORIGIN.isoformat()
    assert fan["strike_date"] == STRIKE.isoformat()
    assert fan["value_date"] == value_date.isoformat()
    assert fan["main_price"] == pytest.approx(price["price"] * 100, abs=5.1e-5)
    for t in (6 / 365.25, _t(STRIKE), _t(value_date), .25):
        expected = 100 * math.exp(-RATE * (_t(PAYMENT) - t) + (RATE - DIVIDEND) * (_t(MATURITY) - _t(STRIKE)))
        assert _by_date(fan, t)["pvs"] == pytest.approx([expected] * 20, abs=5.1e-5)
    assert _by_date(fan, _t(PAYMENT))["pvs"] == [0.] * 20

    changed = _drill(body | {"value_date": date(2026, 9, 18)}, fan, .25)
    with pytest.raises(HTTPException) as stale:
        pricing.mtf_drilldown_endpoint(changed)
    assert stale.value.status_code == 409


def test_dupire_drill_only_reveals_its_path_fixing_from_the_fixing_date():
    underlying = dict(name="S1", spot0=200., sigma=.22, q=DIVIDEND, vol_surface=dict(
        rho=-.65, eta=.8, atm_nodes=[[.25, .20], [1., .22], [2., .23]]))
    body = _body(model="localvol", underlyings=[underlying], script="AT MATURITY:\n  PAY MAX(WOF - 1, 0)")
    fan = pricing.mtf_endpoint(MtfRequest(**body))
    observed_fixings = []
    for mark in (6 / 365.25, _t(STRIKE), .25):
        drill = pricing.mtf_drilldown_endpoint(_drill(body, fan, mark, (0, 7)))
        assert drill["value_date"] == SETTLEMENT.isoformat()
        for scenario in drill["scenarios"]:
            assert scenario["mtf"] == pytest.approx(_by_date(fan, mark)["pvs"][scenario["id"]], abs=5.1e-5)
            fixing = scenario["initial_fixing"]
            assert fixing["t"] == pytest.approx(_t(STRIKE))
            if mark < _t(STRIKE):
                assert fixing["status"] == "pending" and fixing["levels"] is None
                assert fixing["ratios"] is None
                assert scenario["wof_t0"] is None
            else:
                assert fixing["status"] == "fixed"
                if mark == _t(STRIKE):
                    observed_fixings.append(fixing["levels"][0])
                    assert fixing["levels"][0] == pytest.approx(200. * fixing["ratios"][0])
                    assert scenario["wof_t0"] == pytest.approx(1.)
    assert abs(observed_fixings[0] - observed_fixings[1]) > .01
