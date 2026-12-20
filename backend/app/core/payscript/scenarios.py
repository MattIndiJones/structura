"""
Stress scenario grid — price the product under combined spot x vol shocks.

Unlike simulation.py (which shocks script PARAMs), this shocks MARKET data:
spot (multiplicative, e.g. -10% -> spot_mult=0.90) and vol (additive, e.g.
+5pp -> vol_add=0.05), applied uniformly to every underlying. Both are
already native parameters of engine.run_mc (the same mechanism compute_greeks
uses for bump-and-reprice), so this module is just the grid loop around it —
no new pricing primitive needed, and every model (constant/heston/sabr/
localvol) is supported as-is since vol_add is wired into all four.

Same seed as the main pricing run (common random numbers) keeps the grid
smooth and comparable cell-to-cell: differences between cells reflect the
shock, not Monte Carlo noise.

Every distinct cell is an independent reprice dispatched across processes.
The interactive endpoint can report when each cell starts and finishes."""
from __future__ import annotations
from ..compute.pricing_progress import scenario_progress_sink
from ..compute.scenario_pool import ScenarioPoolError, ScenarioTiming, run_scenario_pool

# Stress cells use a reduced path count by default — the grid only needs to be
# smooth/comparable, not maximally precise, and cost scales as
# len(spot_shocks) * len(vol_shocks) * N.
DEFAULT_SCENARIO_N = 2000

# Bounded rather than "however many cells the grid has": a stress grid tops
# out at 15x15 (schema-enforced) = 225 cells, each spawning a fresh worker
# process only helps up to the machine's actual core count.
DEFAULT_MAX_WORKERS = 4


def compute_scenario_grid(script_text: str, underlyings, corr_matrix, r: float, T: float,
                           model: str, seed: int, user_params: dict,
                           spot_shocks: list[float], vol_shocks: list[float],
                           N: int = DEFAULT_SCENARIO_N,
                           yield_curve=None, sigma_r: float = 0.0, a_r: float = 0.0,
                           barrier_monitoring: str = "weekly",
                           constat_values: dict | None = None,
                           constat_anchor: str | None = None,
                           constat_currency: str | None = None,
                           residual_state: dict | None = None,
                           state_spots: list | None = None,
                           residual_elapsed: float | None = None,
                           residual_passe: float | None = None,
                           residual_releves: dict | None = None,
                           strike_set_t: float | None = None,
                           maturity_payment_t: float | None = None,
                           value_date_t: float = 0.0,
                           max_workers: int = DEFAULT_MAX_WORKERS, steps_per_year: int = 52) -> dict:
    """2D stress grid: price(spot_shock, vol_shock) for every combination, plus
    the unshocked base price for reference (computed independently of whether
    0.0 is actually present in the shock lists).

    The workers receive script text because CompiledScript cannot be pickled.
    Reuse the reference calculation for an unshocked cell in the grid."""

    def _payload(spot_shock: float, vol_shock: float) -> dict:
        return dict(
            script_text=script_text, constat_values=constat_values,
            constat_anchor=constat_anchor, constat_currency=constat_currency,
            underlyings=underlyings, corr=corr_matrix, r=r, T=T,
            n_paths=N, model=model, seed=seed, user_params=user_params, steps_per_year=steps_per_year,
            spot_shock=spot_shock, vol_shock=vol_shock,
            yield_curve=yield_curve or [], sigma_r=sigma_r, a_r=a_r,
            barrier_monitoring=barrier_monitoring,
            residual_state=residual_state, state_spots=state_spots,
            residual_elapsed=residual_elapsed, residual_passe=residual_passe,
            residual_releves=residual_releves,
            strike_set_t=strike_set_t,
            maturity_payment_t=maturity_payment_t,
            value_date_t=value_date_t,
        )

    # Job 0 prices the unshocked state and also provides the (0, 0) cell.
    jobs: list[tuple[int, dict]] = [(0, _payload(0.0, 0.0))]
    cell_job_id = {}
    for vi, dV in enumerate(vol_shocks):
        for si, dS in enumerate(spot_shocks):
            if dS == dV == 0:
                cell_job_id[(vi, si)] = 0
                continue
            job_id = len(jobs)
            jobs.append((job_id, _payload(dS, dV)))
            cell_job_id[(vi, si)] = job_id

    def timing_payload(timing: ScenarioTiming) -> dict:
        _, payload = jobs[timing.job_id]
        return {
            "kind": "reference" if timing.job_id == 0 else "shock",
            "spot_shock": payload["spot_shock"], "vol_shock": payload["vol_shock"],
            "wait_ms": timing.wait_ms, "compute_ms": timing.compute_ms,
        }

    sink = scenario_progress_sink.get()
    progress: dict = {}

    def report(completed: list[ScenarioTiming], active: list[ScenarioTiming]) -> None:
        if sink is None:
            return
        progress.clear()
        progress.update(completed=len(completed), total=len(jobs), active=[timing_payload(t) for t in active])
        if completed:
            progress["latest"] = timing_payload(completed[-1])
        sink(dict(progress))

    report([], [])
    try:
        by_id, timings = run_scenario_pool(jobs, max_workers, report)
    except ScenarioPoolError as exc:
        if sink is not None:
            failed = {"failed": timing_payload(exc.timing)} if exc.timing is not None else {}
            sink({**progress, "active": [], "failure_phase": exc.phase, **failed})
        if exc.timing is None:
            raise
        timing = timing_payload(exc.timing)
        if timing["kind"] == "reference":
            label = "Prix de référence"
        else:
            spot = f"{100 * timing['spot_shock']:+g}".replace(".", ",")
            vol = f"{100 * timing['vol_shock']:+g}".replace(".", ",")
            label = f"Choc Spot {spot} %, Vol {vol} pts"
        wait = f"{timing['wait_ms'] / 1000:.1f}".replace(".", ",")
        compute = f"{timing['compute_ms'] / 1000:.1f}".replace(".", ",")
        raise ScenarioPoolError(f"{label} · attente {wait} s · calcul {compute} s. {exc}", exc.timing,
                                status_code=exc.status_code, phase=exc.phase) from exc

    prices: list[list[float]] = [
        [round(by_id[cell_job_id[(vi, si)]]["price"], 6) for si in range(len(spot_shocks))]
        for vi in range(len(vol_shocks))
    ]

    return {
        "spot_shocks": spot_shocks,
        "vol_shocks": vol_shocks,
        "base_price": round(by_id[0]["price"], 6),
        "prices": prices,
        "scenario_timings": [timing_payload(timing) for timing in sorted(timings, key=lambda timing: timing.job_id)],
    }
