"""Explain stress P&L with monetary sensitivities frozen in the exact close."""

from collections import defaultdict
from math import fsum

from .fund_marks import number


_UNITS = {"delta": "+1 % spot", "gamma": "Convexité à 1 % spot"}
_VEGA_UNIT = "+1 point de volatilité · "
_ARCHIVED_VEGA = {"constant": "total", "sabr": "total", "localvol": "total",
                  "heston": "leg_independante", "lsv": "effective_local_vol"}
_QUALIFIED_UNITS = {**{measure: {unit} for measure, unit in _UNITS.items()},
                    "vega": {_VEGA_UNIT + scope for scope in _ARCHIVED_VEGA.values()}}
_PNL_FIELDS = ("delta_pnl", "gamma_pnl", "vega_pnl")
_MISSING_RISK = "Au moins une sensibilité archivée requise pour le choc est indisponible."
_MISSING_PNL = "Le P&L exact est indisponible pour le rapprochement."


def _known_sum(values):
    values = list(values)
    if any(value is None for value in values):
        return None
    try:
        return number(fsum(values))
    except (OverflowError, ValueError):
        return None


def _qualified_risk(factors):
    contributions = defaultdict(list)
    for factor in factors:
        ticker, measure, unit = factor.get("factor"), factor.get("measure"), factor.get("unit")
        if not isinstance(ticker, str) or factor.get("status") in {"UNAVAILABLE", "NOT_APPLICABLE"}:
            continue
        if not isinstance(unit, str) or not isinstance(measure, str) or unit not in _QUALIFIED_UNITS.get(measure, ()):
            continue
        missing = {key for key in factor.get("missing") or [] if isinstance(key, str)}
        for item in factor.get("contributors") or []:
            position_key = item.get("position_key")
            key = (item.get("portfolio_id"), position_key, ticker.upper(), measure, unit)
            # A ticker may occur on more than one archived leg. The known
            # diagonal terms can be summed only when no leg is marked missing.
            contributions[key].append(None if position_key in missing else number(item.get("value")))
    return {key: _known_sum(values) for key, values in contributions.items()}


def _term(risks, position, ticker, measure, unit, multiplier):
    if multiplier == 0:
        return 0.0
    if not isinstance(ticker, str) or unit is None:
        return None
    sensitivity = risks.get((position["portfolio_id"], position["position_key"], ticker.upper(), measure, unit))
    return number(sensitivity * multiplier) if sensitivity is not None else None


def _stock(row, delta, gamma, vega, scope=None):
    return {"ticker": row.get("ticker"), "name": row.get("name"), "vega_scope": scope,
            "delta_pnl": delta, "gamma_pnl": gamma, "vega_pnl": vega}


def _totals(lines):
    return {field: _known_sum(line[field] for line in lines) for field in _PNL_FIELDS}


def _output(lines, totals, exact_pnl, *, neutral=False, any_impact=False):
    residual = None if exact_pnl is None else _known_sum(
        [exact_pnl] + [None if value is None else -value for value in totals.values()])
    if residual is not None:
        status, reason = ("NOT_APPLICABLE" if neutral else "COMPLETE"), None
    else:
        status = "PARTIAL" if any_impact else "UNAVAILABLE"
        reason = _MISSING_PNL if exact_pnl is None else _MISSING_RISK
    return {**totals, "residual_pnl": residual, "status": status, "reason": reason, "underlyings": lines}


def _position_explain(position, risks):
    exact = position.get("pnl_before_fx", position["pnl"])
    stocks = position["underlyings"]
    if position["status"] == "UNCHANGED" or (position.get("fx_pnl") is not None
            and exact == 0 and not any(stock["spot_pct"] or stock["vol_points"] for stock in stocks)):
        return _output([], _totals([]), exact, neutral=True)
    if position["kind"] == "EQUITY":
        # A cash equity moves linearly with its price in the archived FX.
        # The exact bump equals its Delta contribution, with no Gamma or Vega.
        ticker = position.get("instrument")
        stock = next((item for item in stocks if item.get("ticker") == ticker),
                     {"ticker": ticker, "name": position.get("name")})
        lines = [_stock(stock, exact, 0.0, 0.0, "NONE")]
        return _output(lines, _totals(lines), exact)

    scope = _ARCHIVED_VEGA.get(position.get("model"))
    vega_unit = _VEGA_UNIT + scope if scope else None
    lines, applicable_values = [], []
    for stock in stocks:
        ticker, spot, vol = stock["ticker"], stock["spot_pct"], stock["vol_points"]
        if not spot and not vol:
            continue
        delta = _term(risks, position, ticker, "delta", _UNITS["delta"], spot)
        gamma = _term(risks, position, ticker, "gamma", _UNITS["gamma"], spot ** 2)
        vega = _term(risks, position, ticker, "vega", vega_unit, vol)
        if spot:
            applicable_values.extend((delta, gamma))
        if vol:
            applicable_values.append(vega)
        lines.append(_stock(stock, delta, gamma, vega, stock.get("vol_scope") if vol else None))
    # A row without usable exposure data cannot certify a zero effect when
    # the exact scenario result itself could not be calculated.
    totals = _totals(lines) if applicable_values or exact is not None else dict.fromkeys(_PNL_FIELDS)
    return _output(lines, totals, exact, any_impact=any(value is not None for value in applicable_values))


def _combine_stock(rows):
    first = rows[0]
    scopes = {row["vega_scope"] for row in rows} - {None, "NONE"}
    scope = "MIXED" if len(scopes) > 1 else next(iter(scopes), None)
    if scope is None and any(row["vega_scope"] == "NONE" for row in rows):
        scope = "NONE"
    return {"ticker": first["ticker"], "name": first["name"], "vega_scope": scope, **_totals(rows)}


def explain_stress(positions, risk_factors, exact_pnl):
    """Attach position explanations and return the same roll-up for the fund."""
    risks = _qualified_risk(risk_factors)
    by_stock = defaultdict(list)
    for row in positions:
        detail = row["explain"] = _position_explain(row, risks)
        for stock in detail["underlyings"]:
            by_stock[stock["ticker"]].append(stock)
    lines = [_combine_stock(by_stock[key]) for key in sorted(by_stock, key=lambda ticker: ticker or "")]
    explains = [row["explain"] for row in positions]
    return _output(lines, _totals(explains), exact_pnl,
                   neutral=all(row["status"] == "NOT_APPLICABLE" for row in explains),
                   any_impact=any(row["status"] in {"COMPLETE", "PARTIAL"} for row in explains))
