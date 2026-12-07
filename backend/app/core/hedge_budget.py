"""Admission budget for a complete historical hedge campaign."""

from math import ceil

from .compute_budget import estimate_mc
from .hedge_book import SCENARIOS
from .hedge_search import study_rules


def estimate_hedge_campaign(request):
    """Count full-tenor-equivalent marks before historical data are loaded."""
    issue_count = len(request.tickers) * len(request.launches)
    if request.mode == "launch":
        repricings = issue_count
    else:
        rules = study_rules(request)
        vegas = [rule for rule in rules if rule.vega_days]
        product_measures = 1 + 2 * bool(request.mode == "solve" or vegas or any(rule.delta_days for rule in rules))
        product_measures += 2 * bool(vegas or request.mode == "solve") + 2 * request.compute_dv01
        book = request.mode == "backtest" and request.book and issue_count > 1
        detail_count = issue_count if request.mode == "backtest" and issue_count <= 4 else 1
        tenor_days = (request.terms.months + 1) * 31
        repricings = 0.
        for launch in request.launches:
            calendar_days = min(tenor_days, (request.end_date - launch).days)
            sessions = max(1, ceil(calendar_days * 5 / 7) + 1)
            observations = 1 if request.terms.is_european_option else ceil(
                request.terms.months / request.terms.observation_months)
            # Residual models run on a shorter diffusion grid as maturity approaches.
            remaining = max(.5, 1 - calendar_days / (2 * tenor_days))
            root_marks = product_measures * sessions
            root_marks += 2 * sum(bool(rule.barrier_gaps) for rule in rules) * sessions
            root_marks += 4 * sum(bool(rule.vega_target) for rule in vegas) * sessions
            if request.vanilla_engine == "mc":
                root_marks += sum(6 * (sessions + ceil(sessions / rule.vega_days)) for rule in vegas)
            if book:
                root_marks += sessions + len(SCENARIOS) * (1 + calendar_days // 28)
            detail_marks = 4 * sessions * request.compute_pnl_explain
            detail_marks += 6 * observations * request.compute_fixing_stress
            repricings += (root_marks * len(request.tickers)
                           + detail_marks * detail_count / len(request.launches)) * remaining

    return estimate_mc(
        operation="campagne de couverture",
        maturity_years=(request.terms.months + 1) / 12,
        underlyings=1,
        paths=request.paths,
        model=request.market.model,
        stochastic_rates=request.market.rate_volatility > 0,
        steps_per_year=request.grid,
        repricings=max(1., repricings),
    )
