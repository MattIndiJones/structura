"""Model and restart controls for deterministic rates and dividends under stochastic volatility."""

import math
from dataclasses import replace

import numpy as np
import pytest
from scipy.special import ndtr

from backend.app.core.compute.pricers.mtf import freeze_mtf_script, price_mtf_job
from backend.app.core.payscript.diffusion import _simulate_heston
from backend.app.core.payscript.greeks import compute_greeks
from backend.app.core.payscript.lsv_leverage import (
    _fit_marginal, frozen_leverage, prepare_mtf_leverage, supports_frozen_lsv,
)
from backend.app.core.payscript.mark_to_future import run_mark_to_future
from backend.app.core.payscript.mtf_drilldown import run_mtf_drilldown
from backend.app.core.payscript.parser import parse_script
from backend.app.core.smile_calibration import heston_prices
from backend.app.core.valuation_context import ValuationContext, run_valuation


PARAMETERS = dict(name="Equity", sigma=.2, q=.021, v0=.04, theta=.045, kappa=2.2, xi=.23, rho_h=-.52)
SURFACE = dict(atm_nodes=[[1., .2], [2., .2]], rho=-.45, eta=.12, shape_scale=.04, max_expiry=2.)


def _analytic_rate(t, nodes):
    maturities, quotes = np.asarray(nodes).T
    return float(np.interp(t, maturities, quotes))


def _spot_sample(parameters, intervals, zero_rates, dividend_steps, shocks):
    axis = np.r_[0., np.cumsum(intervals)]
    log_discount = np.array([-t * _analytic_rate(t, zero_rates) for t in axis])
    forwards = -np.diff(log_discount) / intervals
    n = shocks.shape[-1]
    return _simulate_heston(len(intervals), 1, n, intervals, np.sqrt(intervals), [parameters], .023,
                            np.eye(1), shocks[0], shocks[1], r_path=forwards[:, None],
                            dividend_steps=dividend_steps[:, None])[-1, 0]


def test_heston_qe_forwards_and_vanillas_against_independent_fourier():
    """Piecewise-carry drift enters once and leaves the Fourier variance law."""
    dt = np.full(104, .75 / 104)
    zeros = [[.1, -.006], [.31, .035], [.57, .014], [.82, .039]]
    divs = np.repeat([.018, .029, 0., .023], 26)
    rng = np.random.default_rng(7491)
    draws = rng.standard_normal((2, len(dt), 1, 14_000))
    plus = _spot_sample(PARAMETERS, dt, zeros, divs, draws)
    minus = _spot_sample(PARAMETERS, dt, zeros, divs, -draws)
    rate = _analytic_rate(.75, zeros)
    dividend = float(dt @ divs) / .75
    df = math.exp(-rate * .75)
    paired_spots = (plus + minus) / 2
    forward = math.exp((rate - dividend) * .75)
    assert abs(paired_spots.mean() - forward) < 4 * paired_spots.std(ddof=1) / math.sqrt(len(plus))
    strikes = np.array([.85, 1., 1.15])
    calls, digits, _ = heston_prices(PARAMETERS, [.75], strikes, rate, dividend)
    payoffs = [
        df * (np.maximum(plus[:, None]-strikes, 0.) + np.maximum(minus[:, None]-strikes, 0.)) / 2,
        df * ((plus[:, None] < strikes).astype(float) + (minus[:, None] < strikes)) / 2,
    ]
    for paired, analytic in zip(payoffs, [calls[0], digits[0]], strict=True):
        error = abs(paired.mean(axis=0) - analytic)
        assert np.all(error < 4 * paired.std(axis=0, ddof=1) / math.sqrt(len(plus)))


def test_heston_constant_variance_limit_and_flat_curve_equivalence():
    intervals = np.full(52, 1 / 52.)
    rng = np.random.default_rng(819)
    n = 12_000
    z, zv = rng.standard_normal((2, len(intervals), 1, n))
    u = dict(PARAMETERS, v0=.04, theta=.04, xi=1e-4, rho_h=0.)
    args = (len(intervals), 1, n, intervals, np.sqrt(intervals), [u], .032, np.eye(1), z, zv)
    flat = _simulate_heston(*args)
    term = _simulate_heston(*args, r_path=np.full((52, 1), .032), dividend_steps=np.full((52, 1), u['q']))
    np.testing.assert_array_equal(flat, term)
    s = term[-1, 0]
    discounted_payoff = math.exp(-.032) * np.maximum(s - 1., 0.)
    d1 = (.032 - u["q"] + .02) / .2
    analytic = math.exp(-u["q"]) * ndtr(d1) - math.exp(-.032) * ndtr(d1-.2)
    assert abs(discounted_payoff.mean() - analytic) < 4 * discounted_payoff.std(ddof=1) / math.sqrt(n)


def test_curve_cache_keys_include_rates_and_dividends_even_for_the_same_local_target():
    intervals = (.1, .2, .15)
    nodes = 31
    grid = ([np.full((len(intervals), nodes), .2)], nodes, math.log(.2), math.log(3))
    rates = (.018, .023, .017)
    dividends = np.array([[.021], [.035], [.012]])
    opts = dict(training_paths=8192, dividend_steps=dividends)
    first, = frozen_leverage([PARAMETERS], rates, intervals, grid, **opts)
    same, = frozen_leverage([PARAMETERS], rates, intervals, grid, **opts)
    after_rate, = frozen_leverage([PARAMETERS], (.012, .023, .017), intervals, grid, **opts)
    after_dividend, = frozen_leverage([PARAMETERS], rates, intervals, grid,
                                      **dict(opts, dividend_steps=dividends + .003))
    assert same is first
    assert after_rate is not first and after_dividend is not first
    assert not np.array_equal(after_rate, first)
    assert not np.array_equal(after_dividend, first)


def test_issuance_greeks_keep_the_frozen_lsv_estimator(monkeypatch):
    from backend.app.core.payscript import lsv_leverage

    calls = []

    def leverage(underlyings, rate_path, intervals, local_grid, **kwargs):
        calls.append((rate_path, kwargs["dividend_steps"]))
        return tuple(np.ones_like(grid) for grid in local_grid[0])

    monkeypatch.setattr(lsv_leverage, "frozen_leverage", leverage)
    zeros = [[.02, .014], [.25, .025], [.4, .016]]
    u = dict(PARAMETERS, vol_surface=SURFACE, dividend_curve=[[.07, .021], [.25, .032]])
    script = parse_script('AT MATURITY:\n  PAY WOF')
    options = dict(seed=42, user_params={}, selected=["delta"], yield_curve=zeros, antithetic=True)
    greeks = compute_greeks(script, [u], [[1.]], .014, .12, 4000, "lsv", **options)
    assert greeks["delta_1"] > 0.
    assert len(calls) == 2  # Positive and negative spot bumps.
    assert len(set(calls[0][0])) > 1
    np.testing.assert_allclose(calls[0][1][[0, -1], 0], [.021, .032], atol=1e-14)

    calls.clear()
    compute_greeks(script, [u], [[1.]], .014, .12, 4000, "lsv",
                   state={"spot_base": [.83]}, **options)
    assert not calls  # An existing residual history without an anchor keeps its legacy estimator.


@pytest.mark.parametrize("model", ["heston", "lsv"])
def test_stochastic_volatility_curve_fan_price_tower_detail_and_erp_zero(model):
    script = parse_script('AT MATURITY:\n  PAY WOF')
    zeros = [[.03, .014], [.14, .025], [.4, .016]]
    dividends = [[.10, .021], [.25, .032], [.50, .0]]
    u = dict(PARAMETERS, vol_surface=SURFACE, dividend_curve=dividends, xi=.13)
    payment = .28
    context = ValuationContext(underlyings=[u], corr_matrix=[[1.]], r=.014, T=.25, N=16_384, model=model,
                               yield_curve=zeros, maturity_payment_t=payment)
    marks = [.075, .175, .25, payment]
    common = dict(
        aligned_grid=True, allow_deterministic_curves=True, n_outer=512, n_inner=64,
        mtm_dates=marks, maturity_payment_t=payment, yield_curve=zeros, model=model, seed=481,
    )
    if model == "lsv":
        assert supports_frozen_lsv([u], yield_curve=zeros, allow_deterministic_curves=True)
        for flags in [{"strike_set_t": .08}, {"sigma_r": .01}, {"residual": True}]:
            assert not supports_frozen_lsv([u], yield_curve=zeros, allow_deterministic_curves=True, **flags)
        fit = prepare_mtf_leverage(script, context, marks, qualify=True)
        common["lsv_leverage"] = fit
        replayed = prepare_mtf_leverage(script, context, marks, qualify=False)
        assert replayed[0] is fit[0]
        assert _fit_marginal.cache_info().hits > 0
    reference = run_valuation(script, replace(context, seed=88), additional_grid_dates=marks)
    if model == "lsv":
        assert reference["lsv_calibration"]["status"] == "QUALIFIED"
        assert reference["lsv_calibration"]["underlyings"][0]["worst_vanilla_bp"] <= 5.
        assert reference["lsv_calibration"]["underlyings"][0]["worst_digital_bp"] <= 10.
    integrated_q = .10*.021 + .15*.032
    expected_price = math.exp(_analytic_rate(.25, zeros)*.25 - integrated_q - _analytic_rate(payment, zeros)*payment)
    price_half_ci = (reference["ic95"][1] - reference["ic95"][0]) / 2
    assert abs(reference["price"] - expected_price) < 2 * price_half_ci
    fan = run_mark_to_future(script, [u], [[1.]], .014, .25, 100*reference["price"],
                             diagnostics=True, reference_ci95=[100*x for x in reference["ic95"]], **common)
    physical = run_mark_to_future(
        script, [u], [[1.]], .014, .25, 100*reference["price"], diagnostics=True,
        physical_projection={"convention": "risk_premium", "values": [0.]}, **common,
    )
    for neutral_row, physical_row in zip(fan["results"], physical["results"], strict=True):
        assert {k: v for k,v in neutral_row.items() if k != "tower_check"} == physical_row
        diagnostic = neutral_row["tower_check"]
        assert abs(diagnostic["difference_pct"]) < 4 * diagnostic["combined_se_pct"]
    point = run_mtf_drilldown(script, [u], [[1.]], .014, .25, 100*reference["price"], marks[1], [4], **common)
    assert point["scenarios"][0]["mtf"] == pytest.approx(fan["results"][1]["pvs"][4], abs=5.1e-5)
    assert point["scenarios"][0]["sum_pv"] == pytest.approx(point["scenarios"][0]["mtf"])


def test_curved_residual_lsv_risk_neutral_reference_reconciles_with_same_market_and_draws():
    source = "AT MATURITY:\n  PAY WOF"
    script = parse_script(source)
    zeros = [[.03, .014], [.14, .025], [.4, .016]]
    dividends = [[.10, .021], [.25, .032], [.50, .0]]
    u = dict(PARAMETERS, vol_surface=SURFACE, dividend_curve=dividends, xi=.13)
    current_spot = .83
    payment = .28
    acquired = [dict(observation_t=-.02, payment_t=.10, amount=.013, lbl="Coupon acquis")]
    context = ValuationContext(underlyings=[u], corr_matrix=[[1.]], r=.014, T=.25, N=16_384, model="lsv",
                               script_text=source, yield_curve=zeros, maturity_payment_t=payment,
                               local_vol_anchor=[current_spot],
                               state=dict(spot_mult=[current_spot], spot_base=[current_spot]))
    marks = [.075, .175, .25, payment]
    fan = price_mtf_job(dict(
        context=context.to_dict(), script=freeze_mtf_script(script, source),
        settings=dict(mtm_dates=marks, n_outer=512, n_inner=64,
                      initial_flows=acquired, initial_terminated=False),
    ))
    pricer = run_valuation(script, replace(context, seed=fan['reference_seed']),
                           additional_grid_dates=marks, acquired_cashflows=acquired)
    assert fan["main_price"] == pytest.approx(100 * pricer["price"], abs=1e-12)
    assert fan["lsv_calibration"]["digest"] == pricer["lsv_calibration"]["digest"]
    assert fan["surface_context"]["anchor_spot_over_contract_strike"] == [current_spot]
    assert pricer["lsv_calibration"]["status"] == "QUALIFIED"
    assert pricer["lsv_calibration"]["underlyings"][0]["worst_vanilla_bp"] <= 5.
    assert pricer["lsv_calibration"]["underlyings"][0]["worst_digital_bp"] <= 10.
    expected_acquired = .013 * math.exp(-.10 * _analytic_rate(.10, zeros))
    expected_terminal = current_spot * math.exp(
        _analytic_rate(.25, zeros)*.25 - (.10*.021 + .15*.032) - _analytic_rate(payment, zeros)*payment)
    assert pricer["acquired_pv"] == pytest.approx(expected_acquired)
    assert abs(pricer["price"] - (expected_acquired + expected_terminal)) <= (
        pricer["ic95"][1] - pricer["ic95"][0])
