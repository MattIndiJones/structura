import math

import numpy as np
import pytest
from scipy.special import ndtr

from backend.app.core.payscript.diffusion import (
    _heston_qe_scalar,
    _heston_qe_vectorized,
    _simulate_heston,
)
from backend.app.core.payscript.greeks import compute_greeks
from backend.app.core.payscript.mark_to_future import run_mark_to_future
from backend.app.core.payscript.monte_carlo import run_mc
from backend.app.core.payscript.mtf_drilldown import run_mtf_drilldown
from backend.app.core.payscript.parser import parse_script


PARAMETERS = dict(name="Equity", q=.01, v0=.0625, theta=.04, kappa=2., xi=1e-8, rho_h=-.4)
RATE = .025
MATURITY = .55


def _integrated_variance(t, asset):
    kappa = asset["kappa"]
    return asset["theta"] * t + (asset["v0"] - asset["theta"]) * (1 - np.exp(-kappa * t)) / kappa


def _call(spot, horizon, variance, dividend):
    root = math.sqrt(variance)
    d1 = (math.log(spot) + (RATE - dividend) * horizon + variance / 2) / root
    return spot * math.exp(-dividend * horizon) * ndtr(d1) - math.exp(-RATE * horizon) * ndtr(d1 - root)


def test_tiny_qe_ratio_fits_the_actual_variance_instead_of_the_floor():
    variance = .0625
    kappa, theta, xi, dt = 2., .04, 1e-8, .11
    z = np.random.default_rng(42).standard_normal(20_000)
    values = _heston_qe_vectorized(np.full_like(z, variance), kappa, theta, xi, dt, z)
    e = math.exp(-kappa * dt)
    expected_sd = xi * math.sqrt((variance * e * (1 - e) + theta * (1 - e)**2 / 2) / kappa)
    assert values.std() / z.std() == pytest.approx(expected_sd, rel=2e-6)
    assert values[0] == pytest.approx(_heston_qe_scalar(variance, kappa, theta, xi, dt, z[0]), abs=1e-15)


@pytest.mark.parametrize("rho", [-1., -.4, 0., .65, 1.])
def test_heston_has_the_full_spot_brownian_in_the_deterministic_variance_limit(rho):
    asset = dict(PARAMETERS, rho_h=rho)
    intervals = np.array([.007, .101, .21, .232])
    times = np.r_[0., intervals.cumsum()]
    integrated = np.diff(_integrated_variance(times, asset))
    count = 20_000
    spot, variance = np.random.default_rng(82).standard_normal((2, len(intervals), 1, count))
    paths = _simulate_heston(len(intervals), 1, count, intervals, np.sqrt(intervals),
                             [asset], RATE, np.eye(1), spot, variance)
    returns = (RATE - asset["q"]) * intervals - integrated / 2
    oracle = np.exp(np.cumsum(returns[:, None] + np.sqrt(integrated)[:, None] * spot[:, 0], axis=0))
    np.testing.assert_allclose(paths[1:, 0], oracle, rtol=2e-7, atol=1e-10)
    log_variance = np.var(np.log(paths[-1, 0]))
    assert log_variance == pytest.approx(integrated.sum(), rel=.03)
    assert paths[-1, 0].mean() == pytest.approx(math.exp((RATE - asset["q"]) * MATURITY), abs=.004)


def test_heston_spot_paths_are_continuous_across_the_small_noise_transition():
    dt = np.full(29, MATURITY / 29)
    z, zv = np.random.default_rng(21).standard_normal((2, len(dt), 1, 64))
    scale = math.sqrt(2 * PARAMETERS["kappa"] * PARAMETERS["theta"])

    def paths(xi):
        return _simulate_heston(len(dt), 1, 64, dt, np.sqrt(dt),
                                [dict(PARAMETERS, xi=xi)], RATE, np.eye(1), z, zv)

    tiny = paths(1e-12)
    for xi in [1e-8, 1e-5, .001]:
        np.testing.assert_allclose(paths(xi), tiny, atol=.002, rtol=0)
    for boundary in [.01 * scale, .05 * scale]:
        np.testing.assert_allclose(paths(boundary * .99999), paths(boundary * 1.00001), atol=1e-6, rtol=0)


@pytest.mark.parametrize("steps_per_year,kappa,rho", [(52, 2., -.95), (52, 40., -.98), (104, 40., .98)])
def test_transition_and_fast_mean_reversion_keep_the_conditional_forward(steps_per_year, kappa, rho):
    # Integrate both independent normals directly to resolve sub-bp drift
    # without Monte Carlo error. Include the Heston independent-leg bump.
    nodes, weights = np.polynomial.hermite.hermgauss(20)
    z, zv = np.meshgrid(np.sqrt(2) * nodes, np.sqrt(2) * nodes)
    weights = np.outer(weights, weights).ravel() / math.pi
    dt = 1 / steps_per_year
    asset = dict(PARAMETERS, v0=.09, theta=.04, kappa=kappa, rho_h=rho)
    scale = math.sqrt(2 * kappa * asset["theta"])
    for relative_xi in [.02, .04, .06, .10]:
        spots = _simulate_heston(1, 1, z.size, dt, math.sqrt(dt), [dict(asset, xi=relative_xi * scale)],
                                 RATE, np.eye(1), z.reshape(1, 1, -1), zv.reshape(1, 1, -1), vol_add=[.01])
        assert weights @ spots[-1, 0] == pytest.approx(math.exp((RATE - asset["q"]) * dt), abs=2e-6)


def test_pricer_and_mtf_match_the_heston_deterministic_variance_vanilla_oracle():
    call = parse_script("AT MATURITY:\n  PAY MAX(S[1]-1, 0)")
    # Reproduce the original failing call for P₀ and independent-leg Greeks.
    asset = dict(PARAMETERS, theta=PARAMETERS["v0"])
    corr = [[1.]]
    reference = _call(1., MATURITY, _integrated_variance(MATURITY, asset), asset["q"])
    issue = run_mc(call, [asset], corr, r=RATE, T_max=MATURITY, N=48_000, model="heston",
                   seed=42, antithetic=True, user_params={})
    assert issue["ic95"][0] <= reference <= issue["ic95"][1]
    forward = run_mc(parse_script("AT MATURITY:\n  PAY S[1]"), [asset], corr, r=RATE,
                     T_max=MATURITY, N=48_000, model="heston", seed=42, antithetic=True, user_params={})
    assert forward["price"] == pytest.approx(math.exp(-asset["q"] * MATURITY), abs=.001)
    greeks = compute_greeks(call, [asset], corr, RATE, MATURITY, 48_000, "heston",
                            seed=42, user_params={}, selected=["delta", "vega"])
    vol = math.sqrt(asset["v0"])
    d1 = (RATE - asset["q"] + vol**2 / 2) * math.sqrt(MATURITY) / vol
    analytical_delta = math.exp(-asset["q"] * MATURITY) * ndtr(d1)
    analytical_vega = (math.exp(-asset["q"] * MATURITY) * math.sqrt(MATURITY) *
                       math.exp(-d1**2 / 2) / math.sqrt(2 * math.pi) * (1 - asset["rho_h"]**2))
    assert greeks["delta_1"] == pytest.approx(analytical_delta, abs=.015)
    assert greeks["vega_1"] == pytest.approx(analytical_vega, abs=.015)

    # The future mark must continue from its reached variance when v0 != theta.
    asset = PARAMETERS
    mark = .21
    elapsed_var = _integrated_variance(mark, asset)
    final_var = _integrated_variance(MATURITY, asset)
    reference = _call(1., MATURITY, final_var, asset["q"])
    opts = dict(model="heston", seed=42, aligned_grid=True, mtm_dates=[mark], n_outer=32, n_inner=4096)
    fan = run_mark_to_future(call, [asset], corr, RATE, MATURITY, 100 * reference, **opts)
    detail = run_mtf_drilldown(call, [asset], corr, RATE, MATURITY, 100 * reference,
                              mark, [0, 3], **opts)
    for index, scenario in zip([0, 3], detail["scenarios"], strict=True):
        spot, = scenario["spots_t0"]
        conditional = 100 * _call(spot, MATURITY - mark, final_var - elapsed_var, asset["q"])
        assert scenario["mtf"] == pytest.approx(fan["results"][0]["pvs"][index], abs=5.1e-5)
        assert scenario["mtf"] == pytest.approx(conditional, abs=.25)
