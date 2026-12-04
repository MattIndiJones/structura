"""Screen hedge rules with chronological, cross-underlying validation."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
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


def historical_regime(tape, strike):
    """Use trailing adjusted closes strictly before the simulated strike."""
    days, prices = tape.get("regime_days", []), tape.get("regime_spots", [])
    stop = bisect_left(days, strike)
    if stop < 121:
        return "unknown", None
    sample = np.asarray(prices[max(0, stop - 313):stop])
    returns = np.diff(np.log(sample))
    levels = np.sqrt(np.mean(np.lib.stride_tricks.sliding_window_view(returns, 60)**2, axis=1) * 252)
    low, high = np.quantile(levels[:-1], [1/3, 2/3])
    current = float(levels[-1])
    return ("low" if current < low else "high" if current > high else "mid"), current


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
    if search.require_no_refusals and score["rejected"]:
        breaches.append("rejected")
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


def solve_study(cases, request, rules):
    search = request.search
    held = {ticker.upper() for ticker in search.holdout_tickers}
    realized = [case for case in cases if case["closed"]]
    development = [case for case in realized if case["ticker"] not in held]
    if len(development) < search.train_min:
        return {"status": "insufficient", "objective": search.objective, "closed": len(realized), "training": len(development),
                "rules": [rule.model_dump(mode="json") for rule in rules], "frontier": [], "validation": []}
    ranking = _rank(development, rules, search)
    decisions = []
    tested = []
    for case in sorted(realized, key=lambda item: (item["issue"]["strike_date"], item["ticker"])):
        # Train only on issues for which all cash flows and hedge exits were known
        # before the held-out issue was struck. Held-out tickers never enter training.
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
        same = [dict(pick, global_rule=pick["global"] if pick["regime_rule"] else None) for pick in picks]
        return {
            "global": _comparison(subset, picks, "global", search),
            "regime": _comparison(subset, picks, "regime_rule", search),
            "global_on_regime_sample": _comparison(subset, same, "global_rule", search),
        }

    groups = []
    for ticker, regime in sorted({(case["ticker"], case["regime"]) for case in tested}):
        scores = comparisons(lambda case, _: case["ticker"] == ticker and case["regime"] == regime)
        groups.append({"ticker": ticker, "regime": regime, **scores})
    return {
        "status": "evaluated" if tested else "insufficient", "objective": search.objective,
        "closed": len(realized), "training": len(development), "frontier": ranking,
        "rules": [rule.model_dump(mode="json") for rule in rules], "validation": decisions, "groups": groups,
        "chronological": comparisons(lambda _, pick: not pick["holdout"]),
        "held_out": comparisons(lambda _, pick: pick["holdout"]),
    }
