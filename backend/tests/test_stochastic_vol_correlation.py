"""Stochastic-vol legs of a basket move with the spots (07/12/2026).

Heston, SABR and LSV drew each asset's vol shock independently, so two vols were
correlated at rho_i * rho_j * corr only and a basket decorrelated as the vol of
vol rose: a BNP / GLE / ACA worst-of priced in LSV like a Dupire basket at 0.63
instead of the 0.84 entered. The vol legs now go through the asset factor.
"""
import math

import numpy as np
import pytest

from pydantic import ValidationError

from backend.app.core.payscript import diffusion, engine
from backend.app.core.payscript.diffusion import _correlated_vol_shocks, cholesky, vol_leg_factor
from backend.app.core.payscript.parser import parse_script
from backend.app.core.schemas import UnderlyingParams

ASSET = dict(sigma=.2, q=0., v0=.04, theta=.04, kappa=2., xi=1., rho_h=-.7,
             alpha=.2, beta=1., rho=-.7, nu=1., skew=0., curvature=0.)
MODELS = ("heston", "sabr", "lsv")


def simulate(model, corr, vol_factor=None, N=4000, ts=52, seed=7, share=None):
    n = len(corr)
    dt = np.full(ts, 1 / 52)
    rng = np.random.default_rng(seed)
    Z, Zv = rng.standard_normal((ts, n, N)), rng.standard_normal((ts, n, N))
    underlyings = [dict(ASSET, name=f"A{i}", **({} if share is None else {"vol_corr_share": share}))
                   for i in range(n)]
    args = (ts, n, N, dt, np.sqrt(dt), underlyings, .03, cholesky(corr, n), Z, Zv)
    if model == "heston":
        return engine._simulate_heston(*args, vol_factor=vol_factor)
    if model == "sabr":
        return engine._simulate_sabr(*args, vol_factor=vol_factor)
    flat = np.ones((ts, 301))  # leverage 1: the spot runs on its own variance
    return engine._simulate_lsv(*args, [flat] * n, 301, math.log(.01), math.log(10.),
                                leverage_grids=[flat] * n, vol_factor=vol_factor)


@pytest.mark.parametrize("model", MODELS)
def test_identical_assets_at_perfect_correlation_follow_one_path(model):
    perfect = [[1., 1.], [1., 1.]]
    paths = simulate(model, perfect)
    np.testing.assert_array_equal(paths[:, 0, :], paths[:, 1, :])
    # The former independent vol legs split one asset into two.
    split = simulate(model, perfect, vol_factor=np.eye(2))
    assert np.max(np.abs(split[:, 0, :] - split[:, 1, :])) > .05


@pytest.mark.parametrize("model", MODELS)
def test_basket_correlation_survives_the_vol_of_vol(model):
    corr = [[1., .84], [.84, 1.]]

    def terminal_correlation(paths):
        logs = np.log(paths[-1])
        return np.corrcoef(logs[0], logs[1])[0, 1]

    correlated = terminal_correlation(simulate(model, corr))
    independent = terminal_correlation(simulate(model, corr, vol_factor=np.eye(2)))
    # Measured at 1 year, vol of vol 100 %: about 0.72-0.76 against 0.50-0.58.
    assert correlated > independent + .1
    assert correlated < .84


@pytest.mark.parametrize("model", MODELS)
def test_single_asset_paths_ignore_the_vol_factor(model):
    raw = np.random.default_rng(1).standard_normal((1, 8))
    assert _correlated_vol_shocks(raw, np.array([[1.]])) is raw
    np.testing.assert_array_equal(simulate(model, [[1.]]),
                                  simulate(model, [[1.]], vol_factor=np.array([[.5]])))


@pytest.mark.parametrize("model", MODELS)
def test_vol_legs_use_the_asset_correlation_under_a_rate_factor(model, monkeypatch):
    """The rate-coupled spot block chol(R - a a') has rows shorter than one:
    feeding it to the vol legs would shrink every vol of vol."""
    factors = []
    original = diffusion._correlated_vol_shocks

    def capture(raw, factor):
        factors.append(np.array(factor))
        return original(raw, factor)

    monkeypatch.setattr(diffusion, "_correlated_vol_shocks", capture)
    corr = [[1., .3], [.3, 1.]]
    underlyings = [dict(ASSET, name="A", ticker="TK1", ccy="EUR", xi=.3, nu=.4, rho_rS=.6),
                   dict(ASSET, name="B", ticker="TK2", ccy="EUR", xi=.3, nu=.4, rho_rS=-.2)]
    engine.run_mc(parse_script("AT MATURITY:\n  PAY 1"), underlyings, corr, .03, 1 / 365.25, 64,
                  model=model, antithetic=False, sigma_r=.02, a_r=.3)
    assert factors
    np.testing.assert_allclose(factors[0] @ factors[0].T, corr, atol=1e-12)


# ── The share of the spot correlation carried by the vol legs, per asset ──

def test_vol_leg_factor_scales_the_spot_correlation_pair_by_pair():
    corr = [[1., .8, .6], [.8, 1., .7], [.6, .7, 1.]]
    spot = cholesky(corr, 3)
    shares = [1., .5, 0.]
    legs = vol_leg_factor(spot, [{"vol_corr_share": s} for s in shares])
    expected = np.array(corr) * np.sqrt(np.outer(shares, shares))
    np.fill_diagonal(expected, 1.)
    np.testing.assert_allclose(legs @ legs.T, expected, atol=1e-12)
    assert vol_leg_factor(spot, [{}, {}, {}]) is spot


@pytest.mark.parametrize("model", MODELS)
def test_zero_share_restores_the_independent_legs(model):
    corr = [[1., .84], [.84, 1.]]
    np.testing.assert_array_equal(simulate(model, corr, share=0.),
                                  simulate(model, corr, vol_factor=np.eye(2)))
    np.testing.assert_array_equal(simulate(model, corr, share=1.), simulate(model, corr))


@pytest.mark.parametrize("model", MODELS)
def test_share_moves_a_worst_of_put(model):
    """Lower the share and the vols disperse: the worst-of put must get dearer."""
    script = parse_script("AT MATURITY:\n  PAY MAX(1 - WOF, 0)")
    corr = [[1., .84], [.84, 1.]]

    def put(share):
        underlyings = [dict(ASSET, name=n, ticker=n, ccy="EUR", vol_corr_share=share) for n in ("A", "B")]
        return engine.run_mc(script, underlyings, corr, .03, 2., 6000, model=model, antithetic=True)["price"]

    prices = [put(share) for share in (1., .5, 0.)]
    assert prices[0] < prices[1] < prices[2]
    assert prices[2] - prices[0] > .002


def test_share_outside_zero_one_is_refused():
    with pytest.raises(ValidationError):
        UnderlyingParams(name="A", ticker="A", vol_corr_share=1.2)
    with pytest.raises(ValidationError):
        UnderlyingParams(name="A", ticker="A", vol_corr_share=-.1)
    underlyings = [dict(ASSET, name=n, vol_corr_share=1.5) for n in ("A", "B")]
    with pytest.raises(ValueError, match="vol_corr_share"):
        engine.run_mc(parse_script("AT MATURITY:\n  PAY 1"), underlyings, [[1., .5], [.5, 1.]], .03, 1., 64,
                      model="heston")


def test_share_is_left_out_of_a_saved_payload_at_its_default():
    assert "vol_corr_share" not in UnderlyingParams(name="A", ticker="A").model_dump()
    assert UnderlyingParams(name="A", ticker="A", vol_corr_share=.5).model_dump()["vol_corr_share"] == .5


# ── A booked deal keeps its share through the lifecycle conversions ──

def test_booked_share_reaches_the_lifecycle_engine():
    """The in-life path copies the underlying field by field, between display
    units (60) and engine units (0.6): a share left out would reprice at 100 %."""
    from backend.app.api.inlife import _snapshot_underlying
    from backend.app.core.inlife_valuation import _engine_underlyings
    from backend.app.core.valuation_context import _display_underlying

    snapshot = _snapshot_underlying(UnderlyingParams(name="BNP", ticker="BNP.PA", vol_corr_share=.6))
    assert snapshot["vol_corr_share"] == pytest.approx(60.)
    [booked] = _engine_underlyings({"underlyings": [snapshot]}, [{"name": "BNP"}])
    assert booked["vol_corr_share"] == pytest.approx(.6)
    [legacy] = _engine_underlyings({"underlyings": [{"name": "BNP", "sigma": 25}]}, [{"name": "BNP"}])
    assert legacy["vol_corr_share"] == 1.
    assert _display_underlying({"name": "BNP", "vol_corr_share": .6})["vol_corr_share"] == pytest.approx(60.)
