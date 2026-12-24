"""Memory admission and unchanged reference economics for the Legacy MtF."""
from dataclasses import replace

import pytest
from fastapi import HTTPException

from backend.app.api.pricing import _check_mtf_budget, mtf_endpoint
from backend.app.core.compute.pricers import mtf
from backend.app.core.compute_budget import WORKER_MEMORY_LIMIT_BYTES
from backend.app.core.payscript.mtf_execution import estimate_legacy_reference
from backend.app.core.payscript.parser import parse_script
from backend.app.core.schemas import MtfRequest
from backend.app.core.valuation_context import ValuationContext, run_valuation


SOURCE = """AT 0.35, 0.68:
  IF WOF >= 1:
    PAY 1 + 0.07 * INDEX "Rappel"
    STOP
AT MATURITY:
  PAY WOF - MAX(0, 0.7 - WOF_MIN) "Remboursement"
"""


def _context(paths=719, maturity=1., frequency=52, antithetic=True):
    assets = [dict(name="A", sigma=.24, q=.02, spot0=100.),
              dict(name="B", sigma=.20, q=.03, spot0=230.)]
    return ValuationContext(
        assets, [[1., .42], [.42, 1.]], .02, maturity, paths, 'constant',
        seed=59, steps_per_year=frequency, script_text=SOURCE, antithetic=antithetic,
        maturity_payment_t=maturity + .02, yield_curve=[[.25, .02], [2., .03]])


@pytest.mark.parametrize("antithetic", [False, True])
def test_slicing_keeps_prices_confidence_cashflows_and_rng_order(antithetic):
    script = parse_script(SOURCE)
    window = replace(script.events[0], reduction="AVG",
                     window_dates=[[.1, .2, .35], [.42, .59, .68]],
                     payment_dates=[.37, .70])
    script = replace(script, events=[window, *script.events[1:]], strike_fix_dates=[0., .04, .08],
                     strike_fix_reduction="AVG")
    ctx = _context(antithetic=antithetic)
    options = dict(additional_grid_dates=[.23, .79], per_path_flows=True, flows_at_payment=True,
                   acquired_cashflows=[dict(observation_t=-.02, payment_t=.03, amount=.08, lbl="Coupon dû")])
    reference = run_valuation(script, ctx, **options)
    for batch_paths in [23, 190]:
        bounded = run_valuation(script, ctx, mtf_reference_batch_paths=batch_paths, **options)
        assert {k: v for k, v in bounded.items() if k != "elapsed_ms"} == {
            k: v for k, v in reference.items() if k != "elapsed_ms"
        }


def test_admission_accounts_for_dense_diffusion_even_when_payoffs_are_sliced(monkeypatch):
    context = _context(paths=200_000, maturity=5., frequency=208)
    script = parse_script(SOURCE)
    estimate, batch_paths = estimate_legacy_reference(script, context, [.25, 1., 3.])
    assert 0 < batch_paths < context.N
    assert estimate.estimated_peak_bytes > WORKER_MEMORY_LIMIT_BYTES

    def must_not_price(*args, **kwargs):
        pytest.fail("The reference must be refused before simulating paths.")

    monkeypatch.setattr(mtf, "run_valuation", must_not_price)
    dates = [.25, 1., 3.]
    with pytest.raises(HTTPException, match="Budget cumulé") as rejected:
        mtf_endpoint(MtfRequest(
            script=SOURCE, underlyings=context.underlyings, corr_matrix=context.corr_matrix,
            r=context.r, T=context.T, model=context.model, main_price=100, N=context.N,
            steps_per_year=context.steps_per_year, reference_paths=context.N,
            n_outer=20, n_inner=64, n_dates=3, mtm_dates=dates,
            engine_mode='legacy_full_grid_mc'))
    assert rejected.value.status_code == 422

    payload = dict(context=context.to_dict(), script=mtf.freeze_mtf_script(script, SOURCE),
                   settings=dict(mtm_dates=dates, n_outer=20, n_inner=64, n_dates=len(dates),
                                 initial_flows=[], initial_terminated=False))
    with pytest.raises(ValueError, match="mémoire estimée"):
        mtf.price_mtf_job(payload)


def test_comparison_reserves_both_admitted_reference_peaks():
    ctx = _context(paths=100_000, maturity=5.)
    ctx = replace(ctx, underlyings=ctx.underlyings[:1], corr_matrix=[[1.]])
    dates = [quarter / 4 for quarter in range(1, 21)]
    estimate, batch_paths = estimate_legacy_reference(parse_script(SOURCE), ctx, dates)
    assert 0 < batch_paths < ctx.N
    _check_mtf_budget([estimate.to_dict()])
    with pytest.raises(ValueError, match="Budget cumulé"):
        _check_mtf_budget([estimate.to_dict(), estimate.to_dict()])
