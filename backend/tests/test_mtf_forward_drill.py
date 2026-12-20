"""Reconcile conditional MTF marks and individual forward-start trajectories."""

import numpy as np
import pytest

from backend.app.core.payscript import engine
from backend.app.core.payscript.parser import parse_script
from backend.app.core.payscript.time_grid import durations, step_at


@pytest.mark.parametrize("model", ["constant", "localvol"])
def test_forward_mtf_drill_replays_fixing_and_delayed_maturity_payment(model):
    strike, maturity, settlement = .192, 1., 1.06
    script = parse_script("AT MATURITY:\n  PAY WOF")
    surface = dict(rho=-.4, eta=.1, shape_scale=.04, max_expiry=3.,
                   atm_nodes=[[.25, .24], [1., .2761], [3., .30]])
    asset = dict(name="Action", spot0=120., sigma=.2761, q=.01)
    if model == "localvol":
        asset["vol_surface"] = surface
    marks = [.075, strike, .42, maturity, settlement]
    args = dict(script=script, underlyings=[asset], corr_matrix=[[1.]], r=.025,
                T_max=maturity, main_price=100., model=model, n_outer=24, n_inner=50,
                mtm_dates=marks, maturity_payment_t=settlement, aligned_grid=True,
                strike_set_t=strike)
    fan = engine.run_mark_to_future(**args)

    scenarios = [0, 7, 18]
    steps, dt = engine.mtf_simulation_axis(script, maturity, marks, True, strike_set_t=strike)
    dt = durations(dt, steps)
    raw, _, _ = engine._mtf_outer_state(model, [asset], [[1.]], .025, marks, 24, 42, None, dt)
    strike_step = step_at(dt, strike)
    actual_fixings = raw[strike_step, 0] * asset["spot0"]
    assert np.ptp(actual_fixings[scenarios]) > 1.
    for row in fan["results"]:
        mark = row["t"]
        details = engine.run_mtf_drilldown(**args, t0=mark, scenario_ids=scenarios)
        for scenario in details["scenarios"]:
            index = scenario["id"]
            fixing = scenario["initial_fixing"]
            assert fixing["t"] == pytest.approx(strike)
            assert scenario["mtf"] == pytest.approx(row["pvs"][index], abs=5.1e-5)
            assert scenario["sum_pv"] == pytest.approx(scenario["mtf"], abs=5e-6)
            assert scenario["path"]["wof"][:strike_step] == [None] * strike_step
            assert scenario["path"]["assets"][0][:strike_step] == [None] * strike_step
            assert scenario["path"]["wof"][strike_step] == 1.
            if mark < strike:
                assert fixing["status"] == "pending" and fixing["levels"] is None
                assert scenario["wof_t0"] is None
            else:
                assert fixing["status"] == "fixed"
                assert fixing["levels"] == pytest.approx([actual_fixings[index]])
            expected_payoff = 100. * raw[-1, 0, index] / raw[strike_step, 0, index]
            assert scenario["final"]["total_undiscounted"] == pytest.approx(expected_payoff, abs=1e-6)
            assert scenario["final"]["flows"][0]["t"] == pytest.approx(settlement)
