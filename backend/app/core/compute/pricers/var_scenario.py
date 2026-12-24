"""Reprices ONE active deal's residual leg under ONE shocked market scenario
— the job kind a VaR/ES study (core/var_engine.py) submits, one job per
(deal × scenario) pair, through the generic compute module.

Same "ship pure data, rebuild the compiled objects fresh in the worker"
discipline as pricers/payscript.py, but for the RESIDUAL (mark-to-future)
leg rather than a fresh full-life price — the residual script and the
replayed state (memory coupons, running extrema, observation index...) are
what api/deals.py:_mtm_core builds today for a single synchronous MtM/shock
call; var_engine.build_deal_scenario_base() extracts the pure-data
equivalent of that same ctx ONCE per deal (replay is cheap, no Monte Carlo —
redoing it per scenario would be wasteful) so N scenarios can share it.

Payload shape (produced by var_engine.apply_scenario_to_deal_base):
    script_text: str            — deal.script_snapshot, unmodified
    constat_values: dict | None — market_snapshot.constats, for expert-mode calendars
    value_date: str             — ISO date, resolve_constats' anchor
    T_elapsed: float            — years since value_date, to shift events for MTF
    state: dict                 — eval_script_on_history's replayed state (pure data)
    norm_spots: list[float]     — today's spot / strike, per underlying (deal's own order)
    engine_uls: list[dict]      — engine-ready underlyings (post recalibration if any)
    corr: list[list[float]]     — baseline correlation (pre-scenario-shock)
    r_frac: float
    T_remaining: float
    model_used: str
    yc: list | None
    sigma_r: float
    a_r: float
    antithetic: bool
    user_params: dict
    barrier_monitoring: str
    n_paths: int
    # scenario shock, already resolved to THIS deal's underlying order:
    spot_mult: list[float] | None    — multiplicative shock per underlying (1.10 = +10%)
    vol_add: list[float] | None      — additive vol shock per underlying, as a fraction (0.05 = +5pts)
    dr: float                        — additive rate shock, as a fraction
    corr_shocked: list[list[float]] | None  — pre-shifted corr matrix (see var_engine._shock_corr_scalar)
"""
from __future__ import annotations
from dataclasses import replace
from datetime import date
from ...valuation_context import run_valuation


def residual_script_from_payload(payload: dict):
    """Rebuild the archived residual script for replay, explain and Greeks."""
    from ...payscript.parser import parse_script, resolve_constats, CompiledScript
    from ...payscript.engine import run_mc, _shift_events_for_mtf

    compiled = parse_script(payload["script_text"])
    if payload.get("frozen_calendar") is not None:
        from ...product.calendar import restore_calendar
        compiled = restore_calendar(compiled, payload["frozen_calendar"])
    elif payload.get("constat_values"):
        # Le worker re-resout le calendrier depuis une charge serialisee : la
        # devise doit donc voyager avec, sinon un CONSTAT portant un decalage
        # de reglement le fait echouer alors que le MtM du meme deal passe.
        # Et l'ancre est le STRIKE, comme partout ailleurs.
        origin_raw = payload.get("strike_date") or payload["value_date"]
        compiled = resolve_constats(
            compiled, payload["constat_values"],
            anchor=date.fromisoformat(origin_raw),
            currency=payload.get("settlement_ccy"),
        )

    T_elapsed = payload["T_elapsed"]
    # Le passé a été rejoué sur l'historique jusqu'à `passe_jusqu_a` : le
    # calendrier se coupe là, comme dans le MtM que ce scénario choque.
    passe = payload.get("passe_jusqu_a")
    contractual_clock = (payload.get("valuation_context") or {}).get("contractual_payoff_time", False)
    residual_events = _shift_events_for_mtf(
        compiled.events, T_elapsed, passe_jusqu_a=passe,
        exact=T_elapsed < 0 and contractual_clock, maturity_t=payload.get("contractual_maturity_t"),
    )
    if not contractual_clock:
        residual_events = [replace(event, contract_times=None) for event in residual_events]
    residual_fix = [round(d - T_elapsed, 6) for d in (compiled.strike_fix_dates or [])
                    if (d > passe + 1e-6 if passe is not None else d > T_elapsed + 1e-9)]
    residual_script = CompiledScript(
        events=residual_events, init_fn=compiled.init_fn, params=compiled.params,
        constats=compiled.constats, has_stop=compiled.has_stop, monitors=compiled.monitors,
        strike_fix_dates=residual_fix or None,
        strike_fix_reduction=compiled.strike_fix_reduction,
        # La part déjà constatée des fenêtres à cheval, rejouée avec l'état.
        releves_realises=payload["state"].get("releves_realises") or None,
    )
    return residual_script


def price_var_scenario_job(payload: dict) -> dict:
    if payload.get("settlement_claim"):
        from ...valuation_context import deterministic_cashflow_pv
        if "amount" not in payload or "valuation_date" not in payload:
            raise ValueError("Ancienne créance sans entrées de calcul : restitution seule, rejeu indisponible.")
        remaining = (date.fromisoformat(payload["payment_date"]) - date.fromisoformat(payload["valuation_date"])).days / 365.25
        dr = float(payload.get("dr", 0.0))
        return {"price": deterministic_cashflow_pv(
            payload["amount"], remaining, r=payload["r"] + dr,
            yield_curve=[[t, r + dr] for t, r in payload.get("yield_curve", [])],
            funding_curve=payload.get("funding_curve"),
            funding_spread=payload.get("funding_spread", 0.0))}
    from ...payscript.engine import run_mc
    residual_script = residual_script_from_payload(payload)

    norm_spots = payload["norm_spots"]
    spot_shock = payload.get("spot_mult") or [1.0] * len(norm_spots)
    effective_spots = [ns * sm for ns, sm in zip(norm_spots, spot_shock)]

    state = payload["state"]
    corr = payload.get("corr_shocked") or payload["corr"]

    context = payload.get("valuation_context")
    if context:
        result = run_valuation(
            residual_script, context, corr_matrix=corr,
            spot_mult=effective_spots, spot_base=norm_spots,
            vol_add=payload.get("vol_add"), dr=payload.get("dr", 0.0),
            wof0_init=min(effective_spots),
        )
    else:
        # Compatibility for queued batches created before context v1.
        result = run_mc(
            residual_script, payload["engine_uls"], corr,
            payload["r_frac"], payload["T_remaining"],
            payload.get("n_paths", 3000), payload.get("model_used", "constant"),
            seed=payload.get("seed", 42), antithetic=payload.get("antithetic", True),
            user_params=payload.get("user_params") or {},
            spot_mult=effective_spots, spot_base=norm_spots,
            vol_add=payload.get("vol_add"), dr=payload.get("dr", 0.0),
            yield_curve=payload.get("yc") or [], sigma_r=payload.get("sigma_r", 0.0),
            a_r=payload.get("a_r", 0.0),
            funding_curve=payload.get("funding_curve") or [],
            funding_spread=payload.get("funding_spread", 0.0),
            maturity_payment_t=payload.get("residual_payment_t"),
            strike_set_t=payload.get("strike_set_t"),
            barrier_monitoring=payload.get("barrier_monitoring", "weekly"),
            steps_per_year=payload.get("steps_per_year", 52),
            wof_min_init=state["wof_min"], bof_max_init=state["bof_max"], wof_max_init=state.get("wof_max"),
            index_offset=state["index"], memo_init=state["memo"], accum_init=state["accum"],
            s_min_init=state["s_min"], s_max_init=state["s_max"], s_prev_init=state["s_prev"],
            wof0_init=min(effective_spots),
            realvol_state_init=state["realvol_state"], fix_state_init=state["fix_state"],
        )
    from ...valuation_context import unsettled_cashflows_pv
    receivables = unsettled_cashflows_pv({
        **payload, "r_frac": context["r"] if context else payload.get("r_frac", 0.0),
        "yc": (context.get("yield_curve") if context else payload.get("yc")) or [],
        "funding_curve": (context.get("funding_curve") if context else payload.get("funding_curve")) or [],
        "funding_spread": context.get("funding_spread", 0.0) if context else payload.get("funding_spread", 0.0),
    }, dr=payload.get("dr", 0.0))
    return {"price": result["price"] + receivables}
