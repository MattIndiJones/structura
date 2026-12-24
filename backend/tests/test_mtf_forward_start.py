"""Pathwise fixing before and after the Mark-to-Future mark."""
import numpy as np
import pytest

from backend.app.core.payscript import mark_to_future as mtf
from backend.app.core.payscript.monte_carlo import run_mc
from backend.app.core.payscript.parser import parse_script
from backend.app.core.payscript.time_grid import step_at, times


UNDERLYINGS = [{"name": "Valeur témoin", "spot0": 200., "sigma": .30, "q": 0.}]


def test_nested_forward_start_uses_each_paths_fixing_and_keeps_market_coordinates(monkeypatch):
    seen_starts = []
    strike = .4
    script = parse_script("AT MATURITY:\n  PAY WOF")

    def outer(model, underlyings, corr, rate, marks, n_outer, seed, spot, intervals, *args, **kwargs):
        axis = times(intervals, len(intervals))
        assert axis[step_at(intervals, strike)] == pytest.approx(strike)
        raw = np.stack([
            np.interp(axis, [0., .2, strike, .6, 1.], [1., 1.3, 1.5, 1.8, 1.65]),
            np.interp(axis, [0., .2, strike, .6, 1.], [1., .9, .6, .54, .66]),
        ], axis=1)
        return raw[:, None, :], None, None

    def inner(model, underlyings, rate, L, dt, n_inner, seed, k, start, end,
              spot, factors, local_grid, step, step_vols, *, market_terms=None):
        raw = np.repeat(spot[:, start:end], n_inner, axis=1)
        seen_starts.append(raw[0].tolist())
        paths = np.broadcast_to(raw, (len(dt) + 1, *raw.shape)).copy()
        if k == 0:
            paths[step_at(dt, .2), 0] = [1., 2., .5, 1.]
            paths[-1, 0] = [1., 4., .5, .5]
        else:
            paths[-1, 0] = [1.65, 1.65, .66, .66]
        return paths

    monkeypatch.setattr(mtf, "_mtf_outer_state", outer)
    monkeypatch.setattr(mtf, "_mtf_inner_paths", inner)
    result = mtf.run_mark_to_future(
        script, UNDERLYINGS, [[1.]], 0., 1., 100., n_outer=2, n_inner=2,
        mtm_dates=[.2, strike, .6, 1., 1.1], maturity_payment_t=1.1,
        aligned_grid=True, strike_set_t=strike)

    assert result["results"][0]["pvs"] == [150., 75.]
    assert result["results"][1]["pvs"] == result["results"][2]["pvs"] == [110., 110.]
    assert result["results"][3]["pending_pvs"] == pytest.approx([110., 110.])
    assert result["results"][4]["pvs"] == [0., 0.]
    assert np.asarray(seen_starts) == pytest.approx(np.array([
        [1.3, 1.3, .9, .9], [1.5, 1.5, .6, .6], [1.8, 1.8, .54, .54]]))


def test_forward_replay_starts_realvol_clock_and_absolute_reference_at_fixing():
    script = parse_script("AT MATURITY:\n  PAY WOF")
    intervals = np.array([.2, .2, .2])
    paths = np.array([[[1., 1.]], [[1.2, .9]], [[1.4, .8]], [[1.5, .7]]])
    observed, states, *_ = mtf._mtf_replay(
        script, paths, 1, intervals[:1], 1., None, 0., {}, UNDERLYINGS, strike_step=2)
    assert observed[:, 0].tolist() == [[1., 1.], [1., 1.]]
    assert all(state["memo"] == {} and state["realvol_t"] == 0. for state in states)

    _, states, *_ = mtf._mtf_replay(
        script, paths, 3, intervals, 1., None, 0., {}, UNDERLYINGS, strike_step=2)
    assert [state["realvol_t"] for state in states] == pytest.approx([.2, .2])
    assert [state["memo"]["__REFERENCE_SPOTS"][0] for state in states] == pytest.approx([280., 160.])


def test_forward_dupire_terminal_claim_matches_standard_pricer_pathwise():
    script = parse_script("AT MATURITY:\n  PAY WOF")
    underlyings = [dict(UNDERLYINGS[0], skew=-.02, curvature=.01)]
    rate = .025
    fixing = .187
    marks = [.068, fixing, .398, 1., 1.1]
    fan = mtf.run_mark_to_future(
        script, underlyings, [[1.]], rate, 1., 100., model="localvol", n_outer=64, n_inner=18,
        mtm_dates=marks, maturity_payment_t=1.1, aligned_grid=True, strike_set_t=fixing)
    price = run_mc(
        script, underlyings, [[1.]], rate, 1., N=64, antithetic=False, model="localvol",
        additional_grid_dates=marks, maturity_payment_t=1.1, value_date_t=.195, strike_set_t=fixing,
        per_path_flows=True, flows_at_payment=True)
    amounts = np.array([flows[0][1] for flows in price["path_flows"]])
    assert fan["results"][3]["pending_pvs"] == pytest.approx(100 * amounts * np.exp(-.1 * rate))
    assert fan["results"][4]["pvs"] == [0.] * 64
