"""Screen hedge rules with chronological, cross-underlying validation."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from datetime import date
from math import ceil
from statistics import mean

import numpy as np

from .hedge_study import HedgeRule
from .valuation_context import canonical_fingerprint


BASELINE = "Référence · Delta quotidien"


def study_rules(request):
    if request.mode == "launch":
        return []
    if request.mode != "solve":
        return request.rules
    names = {rule.name for rule in request.rules}
    if BASELINE in names:
        raise ValueError(f"Nom de règle réservé : {BASELINE}.")
    rules = [HedgeRule(name=BASELINE), *request.rules]
    configurations = {canonical_fingerprint(rule.model_dump(exclude={"name"})) for rule in rules}
    source = next((rule for rule in request.rules if rule.vega_days and rule.delta_days), None)
    if source is None:
        option_rule = next((rule for rule in request.rules if rule.vega_days), None)
        source = (option_rule.model_copy(update={"delta_days": 1})
                  if option_rule else HedgeRule(name="Vega", vega_days=5, vega_band_bp=1))
    for candidate in (
        HedgeRule(name="Delta / 2 séances / 5 pb", delta_days=2, delta_band_bp=5),
        HedgeRule(name="Delta / 5 séances / 10 pb", delta_days=5, delta_band_bp=10),
        source.model_copy(update={"name": "Delta + vega / 5 séances", "vega_days": 5}),
        source.model_copy(update={"name": "Delta + vega / 10 séances", "vega_days": 10}),
    ):
        configuration = canonical_fingerprint(candidate.model_dump(exclude={"name"}))
        if configuration not in configurations and candidate.name not in names:
            rules.append(candidate)
            configurations.add(configuration)
    return rules


def historical_regime_observation(tape, strike):
    """Use valid adjusted returns and the latest expected close before strike."""
    days, prices = tape.get("regime_days", []), tape.get("regime_spots", [])
    stop = bisect_left(days, strike)
    asof = days[stop - 1] if stop else None
    if stop < 121 or len(days) != len(prices):
        return "unknown", None, asof
    # Older snapshots and incomplete frozen calendars cannot attest a distant strike.
    if (date.fromisoformat(strike) - date.fromisoformat(asof)).days > 7:
        return "unknown", None, asof
    sessions = tape.get("regime_sessions", [])
    expected_stop = bisect_left(sessions, strike)
    if sessions and (not expected_stop or sessions[expected_stop - 1] != asof):
        return "unknown", None, asof

    start = max(0, stop - 313)
    sample = np.asarray(prices[start:stop])
    if np.any(~np.isfinite(sample)) or np.any(sample <= 0):
        return "unknown", None, asof
    returns = np.diff(np.log(sample))
    known_breaks = set(tape.get("regime_return_breaks", []))
    session_indices = {day: index for index, day in enumerate(sessions)}
    keep = np.ones(returns.size, dtype=bool)
    preceding = zip(days[start:stop - 1], days[start + 1:stop])
    for index, (left, right) in enumerate(preceding):
        if sessions and session_indices.get(right, -2) != session_indices.get(left, -2) + 1:
            # Unknown data gaps invalidate estimates using the affected return.
            returns[index] = np.nan
        elif right in known_breaks:
            keep[index] = False
    returns = returns[keep]
    if returns.size < 120:
        return "unknown", None, asof
    levels = np.sqrt(np.mean(np.lib.stride_tricks.sliding_window_view(returns, 60)**2, axis=1) * 252)
    previous = levels[:-1][np.isfinite(levels[:-1])]
    if not np.isfinite(levels[-1]) or previous.size < 60:
        return "unknown", None, asof
    low, high = np.quantile(previous, [1/3, 2/3])
    current = float(levels[-1])
    return ("low" if current < low else "high" if current > high else "mid"), current, asof


def historical_regime(tape, strike):
    regime, level, _ = historical_regime_observation(tape, strike)
    return regime, level


def solver_snapshot(books, nominal, cutoff, asof, volatility_usage):
    """Risk, P&L and execution metrics observable by a shared lifecycle horizon."""
    basis = 10000 / nominal
    return {
        "end": cutoff.isoformat(), "asof": asof.isoformat(), "volatility_usage": dict(volatility_usage),
        "strategies": [{
            "name": book.rule.name, "pnl_bp": (book.prev_equity - book.initial_margin) * basis,
            "drawdown_bp": book.max_drawdown * basis, "day_loss_bp": -book.worst_day * basis,
            "max_delta_bp": book.max_delta * basis, "max_vega_bp": book.max_vega * basis,
            "cost_bp": book.fees * basis, "spot_orders": book.spot_orders, "option_orders": book.option_orders,
            "option_reviews": book.option_reviews, "skipped_signals": book.skipped_signals,
            "rejected": book.rejected, "capped_orders": book.limit_days,
        } for book in books],
    }


def _tail_mean(values, fraction):
    weight = len(values) * fraction
    count = int(weight)
    ranked = sorted(values)
    return (sum(ranked[:count]) + (weight - count) * ranked[count]) / weight


def _risk_value(row, objective):
    return -row["drawdown_bp"] if objective == "drawdown" else row["pnl_bp"]


def _score(rows, search):
    pnl = [row["pnl_bp"] for row in rows]
    score = {
        "pnl_bp": mean(pnl), "tail_loss_bp": -_tail_mean(pnl, search.tail_fraction),
        "risk_bp": -_tail_mean([_risk_value(row, search.objective) for row in rows], search.tail_fraction),
        "cost_bp": mean(row["cost_bp"] for row in rows),
        "orders": sum(row["spot_orders"] + row["option_orders"] for row in rows),
        "option_orders": sum(row["option_orders"] for row in rows),
        "option_reviews": sum(row.get("option_reviews", 0) for row in rows),
        "skipped_signals": sum(row.get("skipped_signals", 0) for row in rows),
        "rejected": sum(row["rejected"] for row in rows),
        "capped": sum(row.get("capped_orders", 0) for row in rows),
        "n": len(rows),
    }
    limits = {
        "drawdown_bp": search.max_drawdown_bp, "day_loss_bp": search.max_day_loss_bp,
        "max_delta_bp": search.max_delta_bp, "max_vega_bp": search.max_vega_bp,
    }
    for metric in limits:
        values = [row[metric] for row in rows if metric in row]
        score[metric] = max(values) if len(values) == len(rows) else None
    breaches = [metric for metric, limit in limits.items()
                if limit and (score[metric] is None or score[metric] > limit)]
    if score["cost_bp"] > search.budget_bp:
        breaches.append("cost_bp")
    if (search.require_no_refusals or search.require_executable_options) and score["rejected"]:
        breaches.append("rejected")
    if search.require_executable_options and score["skipped_signals"]:
        breaches.append("skipped_signals")
    return {**score, "breaches": breaches, "admissible": not breaches}


def _rank(cases, rules, search):
    rows_by_rule = defaultdict(list)
    for case in cases:
        for row in case["strategies"]:
            rows_by_rule[row["name"]].append(row)
    ranking = []
    for rule in rules:
        row = _score(rows_by_rule[rule.name], search)
        row["name"] = rule.name
        ranking.append(row)
    ranking.sort(key=lambda row: (not row["admissible"], row["risk_bp"], row["cost_bp"], row["name"]))
    best_loss = float("inf")
    for row in sorted(ranking, key=lambda row: (row["cost_bp"], row["risk_bp"])):
        row["frontier"] = row["admissible"] and row["risk_bp"] < best_loss
        if row["frontier"]:
            best_loss = row["risk_bp"]
    return ranking


def _selected(ranking, name):
    return next(row for row in ranking if row["name"] == name)


def _interval(cases, observations, search):
    # Keep concurrent issues and simultaneous cross-asset market moves
    # together. A long overlapping campaign can have only one such block.
    blocks, previous_end = [], ""
    for case, (candidate, baseline) in sorted(zip(cases, observations), key=lambda pair: pair[0]["issue"]["strike_date"]):
        if case["issue"]["strike_date"] > previous_end:
            blocks.append([])
        previous_end = max(previous_end, case["end"])
        blocks[-1].append((_risk_value(candidate, search.objective), _risk_value(baseline, search.objective)))
    fraction = search.tail_fraction
    if len(blocks) < 3 or ceil(len(cases) * fraction) < 2:
        return None, len(blocks)
    rng = np.random.default_rng(9521)
    improvements = []
    for sample in rng.integers(len(blocks), size=(600, len(blocks))):
        values = [pair for index in sample for pair in blocks[index]]
        improvements.append(_tail_mean([pair[0] for pair in values], fraction) -
                            _tail_mean([pair[1] for pair in values], fraction))
    return [float(v) for v in np.quantile(improvements, [.025, .975])], len(blocks)


def _comparison(cases, decisions, field, search):
    observations = []
    baselines = []
    selected_cases = []
    for case, decision in zip(cases, decisions):
        name = decision.get(field)
        if not name:
            continue
        observations.append(_selected(case["strategies"], name))
        baselines.append(_selected(case["strategies"], BASELINE))
        selected_cases.append(case)
    if not observations:
        return None
    result = _score(observations, search)
    base = _score(baselines, search)
    result["tail_gain_bp"] = base["tail_loss_bp"] - result["tail_loss_bp"]
    result["risk_gain_bp"] = base["risk_bp"] - result["risk_bp"]
    result["pnl_gain_bp"] = result["pnl_bp"] - base["pnl_bp"]
    result["reference"] = base
    interval, blocks = _interval(selected_cases, list(zip(observations, baselines)), search)
    result["risk_gain_interval"] = interval
    if search.objective == "terminal":
        result["tail_gain_interval"] = interval
    result["blocks"] = blocks
    result["eligible"] = len(cases)
    result["conclusive"] = (
        interval is not None and interval[0] > 0 and result["admissible"] and len(selected_cases) == len(cases)
    )
    return result


def _fixed_horizon_sample(cases, request, held):
    eligible = [{**case, "end": horizon["end"], "strategies": horizon["strategies"]}
                for case in cases if (horizon := case.get("solver_horizon"))]
    requested = len(request.tickers) * len(request.launches)
    first_strike = min((case["issue"]["strike_date"] for case in eligible), default=None)
    last_strike = max((case["issue"]["strike_date"] for case in eligible), default=None)
    first_cutoff = min((case["end"] for case in eligible), default=None)
    last_cutoff = max((case["end"] for case in eligible), default=None)
    sample = {
        "requested": requested, "replayed": len(cases), "eligible": len(eligible),
        "closed": sum(case["closed"] for case in cases), "open": sum(not case["closed"] for case in cases),
        "eligible_closed": sum(case["closed"] for case in eligible),
        "eligible_open": sum(not case["closed"] for case in eligible),
        "censored": len(cases) - len(eligible), "excluded": requested - len(cases),
        "horizon_data_unavailable": sum("solver_horizon_error" in case for case in cases),
        "terminal_unavailable": sum("terminal_error" in case for case in cases),
        "development": sum(case["ticker"] not in held for case in eligible),
        "holdout": sum(case["ticker"] in held for case in eligible),
        "first_strike": first_strike, "last_strike": last_strike,
        "first_cutoff": first_cutoff, "last_cutoff": last_cutoff,
        "tested": 0,
    }
    return eligible, {
        "metric_scope": "fixed_horizon", "horizon_days": request.search.validation_horizon_days, "sample": sample,
    }


def _add_terminal_metrics(ranking, development, request):
    """Report realized P&L at settlement on its own sample, outside training."""
    realized = defaultdict(list)
    basis = 10000 / request.terms.nominal
    for case in development:
        for strategy in case["strategies"]:
            realized[strategy["name"]].append(strategy["pnl_bp"] - strategy["bridge"]["margin"] * basis)
    for row in ranking:
        terminal = realized[row["name"]]
        row.update(terminal_n=len(terminal), terminal_pnl_bp=mean(terminal) if terminal else None,
                   terminal_tail_loss_bp=-_tail_mean(terminal, request.search.tail_fraction) if terminal else None)


def solve_study(cases, request, rules):
    search = request.search
    held = {ticker.upper() for ticker in search.holdout_tickers}
    realized = [case for case in cases if case["closed"] and "terminal_error" not in case]
    fixed_horizon = search.validation_horizon_days is not None
    qualified, scope = _fixed_horizon_sample(cases, request, held) if fixed_horizon else (realized, {})
    development = [case for case in qualified if case["ticker"] not in held]
    if len(development) < search.train_min:
        return {"status": "insufficient", "objective": search.objective, "closed": len(realized), "training": len(development),
                "rules": [rule.model_dump(mode="json") for rule in rules], "frontier": [], "validation": [], **scope}
    ranking = _rank(development, rules, search)
    if fixed_horizon:
        _add_terminal_metrics(ranking, [case for case in realized if case["ticker"] not in held], request)
    decisions = []
    tested = []
    for case in sorted(qualified, key=lambda item: (item["issue"]["strike_date"], item["ticker"])):
        # Train on outcomes known strictly before strike. At a fixed horizon,
        # even an issue redeemed early must clear the shared time condition.
        eligible = [other for other in development if other["end"] < case["issue"]["strike_date"]]
        if len(eligible) < search.train_min:
            continue
        global_best = next((row for row in _rank(eligible, rules, search) if row["admissible"]), None)
        regime_cases = [other for other in eligible if other["regime"] == case["regime"]]
        regime_best = None
        if case["regime"] != "unknown" and len(regime_cases) >= search.train_min:
            regime_best = next((row for row in _rank(regime_cases, rules, search) if row["admissible"]), None)
        tested.append(case)
        decisions.append({
            "id": case["id"], "ticker": case["ticker"], "regime": case["regime"], "holdout": case["ticker"] in held,
            "training": len(eligible), "regime_training": len(regime_cases),
            "global": global_best["name"] if global_best else None,
            "regime_rule": regime_best["name"] if regime_best else None,
        })

    def comparisons(filter_case):
        matched = [(case, decision) for case, decision in zip(tested, decisions) if filter_case(case, decision)]
        if not matched:
            return {"global": None, "regime": None, "global_on_regime_sample": None}
        subset, picks = map(list, zip(*matched))
        regime_sample = [(case, pick) for case, pick in matched if pick["regime_rule"]]
        global_on_regime_sample = None
        if regime_sample:
            same_cases, same_picks = zip(*regime_sample)
            global_on_regime_sample = _comparison(same_cases, same_picks, "global", search)
        return {
            "global": _comparison(subset, picks, "global", search),
            "regime": _comparison(subset, picks, "regime_rule", search),
            "global_on_regime_sample": global_on_regime_sample,
        }

    groups = []
    for ticker, regime in sorted({(case["ticker"], case["regime"]) for case in tested}):
        scores = comparisons(lambda case, _: case["ticker"] == ticker and case["regime"] == regime)
        groups.append({"ticker": ticker, "regime": regime, **scores})
    if fixed_horizon:
        scope["sample"]["tested"] = len(tested)
    return {
        "status": "evaluated" if tested else "insufficient", "objective": search.objective,
        "closed": len(realized), "training": len(development), "frontier": ranking,
        "rules": [rule.model_dump(mode="json") for rule in rules], "validation": decisions, "groups": groups,
        "chronological": comparisons(lambda _, pick: not pick["holdout"]),
        "held_out": comparisons(lambda _, pick: pick["holdout"]),
        **scope,
    }
