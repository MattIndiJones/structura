import numpy as np
import pytest

from backend.app.core.payscript import batch_evaluation
from backend.app.core.payscript.evaluation import _eval_paths, _eval_paths_generic
from backend.app.core.payscript.parser import parse_script


PHOENIX = """
PARAM RECALL = 1
SET PAID_INDEX = 0
AT .25, .75, 1.0:
  IF WOF >= .7:
    PAY .02 * (INDEX - PAID_INDEX) "Coupon"
    SET PAID_INDEX = INDEX
  IF WOF >= RECALL AND INDEX >= 2:
    PAY 1 "Recall"
    STOP
AT .25, .75, 1.0:
  PAY .001 * INDEX "Independent calendar"
AT MATURITY:
  IF WOF >= .7:
    PAY .02 * (8 - PAID_INDEX) "Final coupon"
  IF WOF >= .6:
    PAY MAX(1, MIN(1.05, BOF)) "Principal"
  ELSE:
    PAY WOF "Capital loss"
"""


def _inputs(source=PHOENIX, *, assets=2, seed=42):
    script = parse_script(source)
    paths = np.random.default_rng(seed).uniform(.55, 1.10, size=(5, assets, 256))
    for i, barrier in enumerate((.7, 1., .6)):
        values = [np.nextafter(barrier, 0), barrier, np.nextafter(barrier, 2)]
        paths[1 if i == 0 else 2 if i == 1 else 4, :, 3 * i:3 * i + 3] = values
    step_map = {}
    maturity = []
    for event in script.events:
        if event.type == "AT_MATURITY":
            maturity.append(event)
            continue
        for date in event.dates:
            step_map.setdefault(round(date * 4), []).append(event)
    times = {step: [step / 4 + .031 + i * .004 for i in range(len(events))]
             for step, events in step_map.items()}
    # Stochastic-style dated discount factors, indexed on the original path.
    discounts = {t: np.linspace(1.1, .9, 256) * np.exp(.01 * t)
                 for values in times.values() for t in values}
    rank_map = {step: [int(step + 1) if i == 0 else int(step + 4)
                      for i in range(len(events))] for step, events in step_map.items()}
    kwargs = dict(pay_map=times, pay_df=discounts, mat_pay_t=1.5, mat_pay_df=np.linspace(.94, .97, 256),
                  pv_rebase=1.003, rank_map=rank_map)
    return (script, paths, 4, assets, 256, .25, .02, {}, step_map, maturity, {}, False), kwargs


@pytest.mark.parametrize("assets", [1, 2, 3])
@pytest.mark.parametrize("seed", [42, 137])
@pytest.mark.parametrize("in_life", [False, True])
def test_batch_matches_each_path_at_barriers_with_memory_and_exact_payment_dates(assets, seed, in_life):
    args, kwargs = _inputs(assets=assets, seed=seed)
    if in_life:
        kwargs.update(
            memo_init=[{"PAID_INDEX": i % 2, "RECALL": .95 if i % 4 == 0 else 1.}
                       for i in range(256)],
            index_offset=np.arange(256) % 4,
            s_prev_init=np.linspace(.9, 1.1, 256)[None, :].repeat(assets, axis=0),
        )
    expected = _eval_paths_generic(*args, **kwargs)
    execution_mode = []
    actual = _eval_paths(*args, **kwargs, execution_mode_out=execution_mode)
    assert execution_mode == ["numpy_batch"]
    np.testing.assert_array_equal(actual, expected)


def test_batch_uses_windows_per_event_and_keeps_generic_trace_and_contract_state():
    args, kwargs = _inputs()
    _, paths, _, _, _, _, _, _, step_map, *_ = args
    kwargs["lvl_map"] = {step: [paths[:step + 1].mean(axis=0), None] for step in step_map}
    expected = _eval_paths_generic(*args, **kwargs)
    modes = []
    result = _eval_paths(*args, **kwargs, execution_mode_out=modes)
    assert modes == ["numpy_batch"]
    np.testing.assert_array_equal(result, expected)
    traces = ("flows_out", "flow_observations_out", "flow_labels_out", "state_out", "stop_times_out")
    reference_trace = {name: [] for name in traces}
    actual_trace = {name: [] for name in traces}
    _eval_paths_generic(*args, **kwargs, **reference_trace, flows_at_payment=True)
    _eval_paths(*args, **kwargs, **actual_trace, flows_at_payment=True, execution_mode_out=modes)
    assert modes == ["numpy_batch", "generic"]
    assert actual_trace == reference_trace


def test_batch_and_reference_agree_on_contract_state_after_every_event(monkeypatch):
    args, kwargs = _inputs()
    _, _, _, _, _, _, _, _, step_map, *_ = args
    states = []

    class ObservedBatch(batch_evaluation._Batch):
        depth = 0

        def execute(self, program, indices):
            self.depth += 1
            super().execute(program, indices)
            self.depth -= 1
            if self.depth == 0 and self.when > 0.:
                states.append((self.active.copy(), self.cash.copy(), self.pv.copy(),
                               self.ranks.copy(), self.memo["PAID_INDEX"].copy()))

    monkeypatch.setattr(batch_evaluation, "_Batch", ObservedBatch)
    _eval_paths(*args, **kwargs)
    prefix = {}
    for step, events in step_map.items():
        for i in range(len(events)):
            prefix[step] = events[:i + 1]
            state = []
            cashflows = []
            stop_times = []
            call_args = (*args[:8], prefix, [], *args[10:])
            pv, cash = _eval_paths_generic(*call_args, **kwargs, state_out=state,
                                           flows_out=cashflows, stop_times_out=stop_times,
                                           flows_at_payment=True)
            active, batch_cash, batch_pv, index, paid_index = states.pop(0)
            np.testing.assert_array_equal(active, [not row["done"] for row in state])
            np.testing.assert_array_equal(batch_cash, cash)
            np.testing.assert_array_equal(batch_pv, pv)
            np.testing.assert_array_equal(index, [row["index"] for row in state])
            np.testing.assert_array_equal(paid_index, [row["memo"]["PAID_INDEX"] for row in state])
    assert len(states) == 1


def test_batch_step_down_parameter_tracks_schedule_rank_and_final_previous_observation():
    source = """
PARAM() RECALL_LEVEL = 1
AT .25, .75, 1.0:
  IF WOF >= RECALL_LEVEL:
    PAY 1 + .09 * INDEX
    STOP
AT 1.0:
  PAY .01 * RECALL_LEVEL
AT MATURITY:
  PAY MAX(WOF, RECALL_LEVEL)
"""
    args, kwargs = _inputs(source)
    args = (*args[:7], {"RECALL_LEVEL": [1., .95, .9, .85, .8]}, *args[8:])
    kwargs["rank_map"][4] = [5, None]
    modes = []
    actual = _eval_paths(*args, **kwargs, execution_mode_out=modes)
    assert modes == ["numpy_batch"]
    np.testing.assert_array_equal(actual, _eval_paths_generic(*args, **kwargs))


@pytest.mark.parametrize("source", [
    "AT MATURITY:\n  PAY REALVOL + S_MIN[1] + S_MAX[1]",
    "AT MATURITY:\n  PAY BASKET(.25, .75)",
    "AT MATURITY:\n  PAY WOF / 2",
    "AT MATURITY:\n  PAY SQRT(WOF)",
    "AT MATURITY:\n  PAY 1000000000 * 1000000000",
])
def test_unqualified_instructions_or_large_integer_arithmetic_use_generic(source):
    args, kwargs = _inputs(source)
    expected = _eval_paths_generic(*args, **kwargs)
    modes = []
    actual = _eval_paths(*args, **kwargs, execution_mode_out=modes)
    assert modes == ["generic"]
    np.testing.assert_array_equal(actual, expected)


def test_invalid_active_spot_index_is_reported_by_generic_interpreter():
    args, kwargs = _inputs("AT MATURITY:\n  PAY S[3]")
    with pytest.raises(ValueError, match="indice hors bornes"):
        _eval_paths(*args, **kwargs)
