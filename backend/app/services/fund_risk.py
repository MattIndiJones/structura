"""Portfolio risk on the same captured quantities and marks as the fund NAV."""
from __future__ import annotations

from collections import defaultdict
import math
import re

from ..core.compute.pricers.var_scenario import price_var_scenario_job, residual_script_from_payload
from ..core.payoff_terms import classify_param_barrier
from ..core.payscript.greeks import compute_greeks
from ..core.payscript.parser import parse_script
from ..core.valuation_context import valuation_context_from_dict
from .fund_marks import mark_context, number


_GREEK = re.compile(r"(delta|gamma|vega)_(\d+)")
_RISK_UNITS = {
    "delta": ("+1 % spot", 0.01),
    "gamma": ("Convexité à 1 % spot", 0.5 * 0.01**2),
    "vega": ("+1 point de volatilité", 0.01),
}
SCENARIOS = (
    {"key": "equity_down", "label": "Actions −10 %, volatilité +5 points", "spot": -0.10, "vol": 0.05},
    {"key": "equity_up", "label": "Actions +10 %, volatilité −2 points", "spot": 0.10, "vol": -0.02},
    {"key": "fx_down", "label": "Devises étrangères −5 %", "fx": -0.05},
)


def _contributor(position: dict, value: float) -> dict:
    return {**{k: position[k] for k in ("position_key", "portfolio_id", "deal_id", "reference")},
            "value": value}


class RiskBook:
    def __init__(self):
        self.buckets = {}
        self.stress = {s["key"]: {**s, "contributors": [], "missing": []} for s in SCENARIOS}
        self.eligible = 0
        self.covered = 0
        self.covered_positions = set()

    def factor(self, factor: str, measure: str, unit: str, position: dict, value: float | None,
               *, label: str | None = None):
        bucket = self.buckets.setdefault((factor, measure, unit), {
            "factor": factor, "label": label or factor, "measure": measure, "unit": unit,
            "net": None, "gross": None, "contributors": [], "missing": [],
        })
        if value is None:
            bucket["missing"].append(position["position_key"])
        else:
            bucket["contributors"].append(_contributor(position, value))

    def stress_move(self, key: str, position: dict, value: float | None):
        result = self.stress[key]
        if value is None:
            result["missing"].append({"position_key": position["position_key"],
                                      "reference": position["reference"], "portfolio_id": position["portfolio_id"]})
        else:
            result["contributors"].append(_contributor(position, value))

    def fx(self, position: dict, value: float | None, fund_currency: str, *, embedded_fx=False):
        currency = position["currency"]
        if currency == fund_currency and not embedded_fx:
            self.stress_move("fx_down", position, 0.0)
            return
        factor = "FX_EMBEDDED" if embedded_fx else f"{currency}/{fund_currency}"
        self.factor(factor, "fx_delta", "+1 % change", position,
                    None if value is None or embedded_fx else value * 0.01,
                    label="Change embarqué" if embedded_fx else None)
        self.stress_move("fx_down", position, None if value is None or embedded_fx else -0.05 * value)

    def equity(self, position: dict, fund_currency: str):
        value = position["mtm"]
        self.eligible += 1
        self.covered += value is not None
        if value is not None:
            self.covered_positions.add((position["portfolio_id"], position["position_key"]))
        self.factor(position["instrument"], "delta", "+1 % spot", position,
                    value * 0.01 if value is not None else None, label=position["name"])
        for scenario in SCENARIOS[:2]:
            self.stress_move(scenario["key"], position, value * scenario["spot"] if value is not None else None)
        self.fx(position, value, fund_currency)

    def deal(self, position: dict, marks, mark_run, deal, weight: float | None, fund_currency: str):
        self.eligible += 1
        greeks_run, greeks = marks.matching_run(deal, "GREEKS")
        # Only reuse a sensitivity archived from the identical market, terms
        # and residual inputs as the marked position. Otherwise rerun that
        # same immutable context instead of mixing similar-looking numbers.
        context = mark_context(mark_run)
        if mark_run is None or greeks_run is None or mark_run.context_hash != greeks_run.context_hash:
            try:
                greeks = _calculate_greeks(context, position["underlyings"]) if context and weight is not None else {}
            except (ValueError, KeyError, TypeError, ArithmeticError, RuntimeError):
                greeks = {}
        covered = bool(position["underlyings"]) and weight is not None
        for item in position["underlyings"]:
            ticker = item["ticker"] or f'{position["reference"]}:{item["name"]}'
            leg = greeks.get("per_underlying", {}).get(item["name"], {})
            covered = covered and number(leg.get("delta")) is not None and number(leg.get("vega")) is not None
            for name, (unit, multiplier) in _RISK_UNITS.items():
                val = number(leg.get(name))
                vega_scope = (greeks.get("vega_scope") or {}).get("type")
                if name == "vega":
                    unit += f" · {vega_scope or 'périmètre inconnu'}"
                    if not vega_scope:
                        val = None
                self.factor(ticker, name, unit, position,
                            None if val is None or weight is None else val * multiplier * weight,
                            label=item["ticker"] or item["name"])
        self.covered += covered
        if covered:
            self.covered_positions.add((position["portfolio_id"], position["position_key"]))
        rho = number((greeks.get("scalar") or {}).get("rho"))
        self.factor(f"Taux {position['currency']}", "rho", "+1 pb parallèle", position,
                    None if rho is None or weight is None else rho * weight / 10000)
        self._deal_stress(position, context, mark_run, weight)
        # A foreign asset in a quanto/compo payoff has exposure beyond the
        # FX conversion of its premium. Do not mark this stress as qualified.
        underlyings = json_dict_list(deal.underlyings_json)
        embedded_fx = any(
            (str(u.get("currency") or u.get("ccy") or position["currency"]).upper() != position["currency"]
             or u.get("fx_mode") in {"quanto", "compo"})
            for u in underlyings
        )
        self.fx(position, position["mtm"], fund_currency, embedded_fx=embedded_fx)

    def _deal_stress(self, position, context, mark_run, weight):
        baseline = None
        if context and weight is not None and not context.get("settlement_claim"):
            try:
                val = price_var_scenario_job(context)
                baseline = number(val.get("price"))
                archive = _archived_value(mark_run)
                if baseline is None or archive is None or abs(baseline - archive) > 1e-8:
                    baseline = None
            except (KeyError, TypeError, ValueError, ArithmeticError, RuntimeError):
                baseline = None
        for scenario in SCENARIOS[:2]:
            result = None
            if baseline is not None:
                try:
                    n = len(context["norm_spots"])
                    shocked = price_var_scenario_job({
                        **context, "spot_mult": [1 + scenario["spot"]] * n,
                        "vol_add": [scenario["vol"]] * n,
                    })
                    price = number(shocked.get("price"))
                    if price is not None:
                        result = (price - baseline) * weight
                except (KeyError, TypeError, ValueError, ArithmeticError, RuntimeError):
                    pass
            self.stress_move(scenario["key"], position, result)

    def output(self, nav: float | None):
        factors = []
        for key in sorted(self.buckets):
            bucket = self.buckets[key]
            values = [row["value"] for row in bucket["contributors"]]
            if values:
                bucket.update(net=math.fsum(values), gross=math.fsum(map(abs, values)))
            bucket["status"] = _coverage(bucket["contributors"], bucket["missing"])
            factors.append(bucket)
        for result in self.stress.values():
            values = [row["value"] for row in result["contributors"]]
            net = math.fsum(values) if values else None
            complete = not result["missing"]
            result.update(net=net, status=_coverage(result["contributors"], result["missing"]),
                          pct_nav=net / nav * 100 if complete and net is not None and nav and nav > 0 else None)
        return factors, list(self.stress.values())


def _coverage(contributors: list, missing: list) -> str:
    if not contributors:
        return "UNAVAILABLE" if missing else "NOT_APPLICABLE"
    return "PARTIAL" if missing else "COMPLETE"


def json_dict_list(value: str | None) -> list:
    import json
    try:
        result = json.loads(value or "[]")
    except (ValueError, TypeError):
        return []
    return [item for item in result if isinstance(item, dict)] if isinstance(result, list) else []


def _archived_value(run) -> float | None:
    import json
    try:
        payload = json.loads(run.result_json)
    except (ValueError, TypeError):
        return None
    return number(payload.get("mtm", payload.get("mtm_reference")))


def barrier_details(run, underlyings: list[dict], next_rank: int | None) -> tuple[dict | None, list[dict]]:
    context = mark_context(run)
    if not context or context.get("settlement_claim"):
        return None, []
    ratios = [number(spot) for spot in context.get("norm_spots", ())]
    if len(ratios) != len(underlyings) or any(ratio is None for ratio in ratios):
        ratios = []
    worst = None
    if ratios:
        index = min(range(len(ratios)), key=ratios.__getitem__)
        worst = {**underlyings[index], "ratio": ratios[index]}
    try:
        script = parse_script(context["script_text"])
    except (ValueError, KeyError, TypeError):
        return worst, []
    levels = {parameter.name: parameter.stored_val for parameter in script.params}
    levels.update((context.get("valuation_context") or {}).get("user_params") or {})
    state = context.get("state") or {}
    observables = {
        "WOF": min(ratios) if ratios else None, "BOF": max(ratios) if ratios else None,
        "WOF_MIN": number(state.get("wof_min")), "BOF_MAX": number(state.get("bof_max")),
        "WOF_MAX": number(state.get("wof_max")),
        **{f"S[{index}]": ratio for index, ratio in enumerate(ratios, 1)},
    }
    barriers = []
    for monitor in script.monitors or ():
        raw_level = levels.get(monitor["name"])
        if isinstance(raw_level, list):
            if not raw_level or next_rank is None:
                continue
            raw_level = raw_level[min(next_rank - 1, len(raw_level) - 1)]
        level = number(raw_level)
        if level is None:
            continue
        value = observables.get(monitor["observable"])
        barriers.append({"name": monitor["name"], "observable": monitor["observable"], "level": level,
                         "kind": classify_param_barrier(monitor["name"], level) or "neutral",
                         "value": value, "gap_pts": None if value is None else 100 * (value - level)})
    return worst, barriers


def _calculate_greeks(context: dict, underlyings: list[dict]) -> dict:
    if context.get("settlement_claim") or not underlyings:
        return {}
    market = valuation_context_from_dict(context["valuation_context"])
    residual = residual_script_from_payload(context)
    raw = compute_greeks(
        residual, market.underlyings, market.corr_matrix, market.r, market.T,
        market.N, market.model, market.seed, market.user_params,
        selected=["delta", "gamma", "vega", "rho"], sigma_r=market.sigma_r, a_r=market.a_r,
        yield_curve=market.yield_curve, barrier_monitoring=market.barrier_monitoring,
        antithetic=market.antithetic, state={**context["state"], "spot_base": context["norm_spots"]},
        funding_curve=market.funding_curve, funding_spread=market.funding_spread,
        strike_set_t=market.strike_set_t, maturity_payment_t=market.maturity_payment_t,
        value_date_t=market.value_date_t, local_vol_anchor=market.local_vol_anchor,
        steps_per_year=market.steps_per_year,
    )
    names = [u["name"] for u in underlyings]
    legs = defaultdict(dict)
    for key, value in raw.items():
        if match := _GREEK.fullmatch(key):
            index = int(match[2]) - 1
            legs[names[index]][match[1]] = value
    return {"per_underlying": dict(legs), "scalar": {"rho": raw.get("rho")}, "vega_scope": raw.get("vega_scope")}
