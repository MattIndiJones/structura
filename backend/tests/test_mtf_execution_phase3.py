import numpy as np
import pytest

from backend.app.core.payscript import mark_to_future
from backend.app.core.payscript.mtf_drilldown import run_mtf_drilldown
from backend.app.core.payscript.mtf_execution import (
    LEGACY_INNER_RNG, SCENARIO_INNER_RNG, mtf_outer_per_batch, scenario_normal_draws,
)
from backend.app.core.payscript.parser import parse_script
from backend.app.core.schemas import MtfRequest


def test_scenario_stream_is_independent_of_batch_and_brownian_family():
    base = scenario_normal_draws(42, 3, [0, 7, 9], 64, 15, 2, 0)
    subset = scenario_normal_draws(42, 3, [7, 9], 64, 15, 2, 0)
    assert np.array_equal(base[:, :, 64:], subset)
    different = (scenario_normal_draws(42, 4, [7], 64, 15, 2, 0),
                 scenario_normal_draws(42, 3, [8], 64, 15, 2, 0),
                 scenario_normal_draws(42, 3, [7], 64, 15, 2, 1))
    for other in different:
        assert not np.array_equal(subset[:, :, :64], other)


def test_adaptive_batches_and_detail_reproduce_marks(monkeypatch):
    source = "AT 0.3\n  IF WOF >= 1.01\n    PAY 1.07 \"Rappel\"\n    STOP\nAT MATURITY\n  PAY MAX(WOF - .10, .50)"
    script = parse_script(source)
    script.events[0].payment_dates = [.32]
    marks = [.2, .4, .75, .79]
    args = (script, [{"sigma": .22, "q": .015}], [[1.]], .02, .75, 96.)
    settings = dict(n_outer=40, n_inner=64, mtm_dates=marks,
                    maturity_payment_t=.79, aligned_grid=True, inner_rng=SCENARIO_INNER_RNG)
    reference = mark_to_future.run_mark_to_future(*args, **settings)
    monkeypatch.setattr(mark_to_future, "mtf_outer_per_batch", lambda *args: 7)
    batched = mark_to_future.run_mark_to_future(*args, **settings)
    for first, second in zip(reference["results"], batched["results"], strict=True):
        assert first["pvs"] == second["pvs"]
        assert first["alive"] == second["alive"]
        assert first["realized_flows"] == second["realized_flows"]
    row = batched["results"][1]
    live = next(i for i, status in enumerate(row["alive"]) if status)
    stopped = next(i for i, status in enumerate(row["alive"]) if not status)
    detail = run_mtf_drilldown(*args, .4, [live, stopped], **settings)
    for item in detail["scenarios"]:
        assert abs(item["mtf"] - row["pvs"][item["id"]]) < .000051
        assert item["sum_pv"] == pytest.approx(item["mtf"], abs=.0001)


def test_large_count_is_explicit_and_adapts_batch_without_reducing_inner():
    short_batch = mtf_outer_per_batch(512, 16, 1, "constant", SCENARIO_INNER_RNG)
    long_batch = mtf_outer_per_batch(512, 500, 3, "heston", SCENARIO_INNER_RNG)
    assert 1 <= long_batch < short_batch
    assert mtf_outer_per_batch(512, 500, 3, "heston", LEGACY_INNER_RNG) == 20_000 // 512
    request = dict(script="AT MATURITY\n  PAY 1", underlyings=[{"sigma": .2}], corr_matrix=[[1.]],
                   r=.02, T=5, main_price=100, reference_paths=4000, n_outer=5000, n_dates=19)
    with pytest.raises(ValueError, match="tirages par scénario"):
        MtfRequest(**request)
    approved = MtfRequest(**request, inner_rng=SCENARIO_INNER_RNG)
    assert approved.n_outer == 5000 and approved.n_dates == 19


def test_settled_fan_checks_result_memory_before_building_scenario_rows():
    script = parse_script("AT MATURITY\n  PAY 1")
    with pytest.raises(ValueError, match="budget de mémoire"):
        mark_to_future.run_mark_to_future(
            script, [{"sigma": .2}], [[1.]], .02, 10., 100., n_outer=50000, n_inner=64,
            mtm_dates=np.linspace(.05, 10., 398).tolist(), initial_terminated=True, aligned_grid=True,
            inner_rng=SCENARIO_INNER_RNG,
        )
