"""Read factor exposures and attribution from the latest published revision of each date."""

from datetime import date
import json

from sqlalchemy import text
from sqlmodel import Session

from ..db.fund_models import Fund
from .fund_marks import number


_PUBLISHED_SNAPSHOTS = """
    WITH ranked_publications AS (
        SELECT id, fund_id, run_id, as_of_date, version,
               row_number() OVER (PARTITION BY as_of_date ORDER BY version DESC) AS sequence
        FROM fund_publications
        WHERE fund_id = :fund_id AND as_of_date BETWEEN :start AND :end
    ), snapshots AS (
        SELECT p.id AS publication_id, p.run_id, p.as_of_date AS as_of, p.version,
               CASE WHEN json_valid(r.result_json) THEN r.result_json END AS result
        FROM ranked_publications p JOIN fund_runs r ON r.id = p.run_id AND r.fund_id = p.fund_id
        WHERE p.sequence = 1
    )
"""
_DAY = """
    s.as_of, s.run_id, s.publication_id, s.version,
    json_extract(s.result, '$.coverage.risk') AS risk_covered,
    json_extract(s.result, '$.coverage.risk_eligible') AS risk_eligible
"""
_CATALOG = text(_PUBLISHED_SNAPSHOTS + f"""
    SELECT {_DAY}, (
        SELECT json_group_array(json_object(
            'factor', json_extract(f.value, '$.factor'),
            'measure', json_extract(f.value, '$.measure'),
            'unit', json_extract(f.value, '$.unit'),
            'label', json_extract(f.value, '$.label')
        ))
        FROM json_each(s.result, '$.risk_by_factor') f WHERE f.type = 'object'
    ) AS factors
    FROM snapshots s ORDER BY s.as_of
""")
_SERIES = text(_PUBLISHED_SNAPSHOTS + f"""
    SELECT {_DAY}, json_extract(b.value, '$.label') AS label,
           json_extract(b.value, '$.status') AS status,
           json_extract(b.value, '$.net') AS net, json_extract(b.value, '$.gross') AS gross,
           json_array_length(b.value, '$.contributors') AS covered,
           json_array_length(b.value, '$.missing') AS missing_count,
           b.value IS NOT NULL AS bucket_exists,
           json_type(s.result, '$.risk_by_factor') = 'array' AS has_risk,
           EXISTS (
               SELECT 1 FROM json_each(s.result, '$.risk_by_factor') f
               WHERE f.type = 'object' AND json_extract(f.value, '$.factor') = :factor
           ) AS factor_present,
           CASE WHEN s.as_of = :detail_date THEN json_extract(b.value, '$.contributors') END AS contributors,
           CASE WHEN s.as_of = :detail_date THEN json_extract(b.value, '$.missing') END AS missing,
           CASE WHEN s.as_of = :detail_date THEN json_extract(s.result, '$.portfolios') END AS portfolios,
           CASE WHEN s.as_of = :detail_date THEN (
               SELECT json_group_array(json_object(
                   'portfolio_id', json_extract(p.value, '$.portfolio_id'),
                   'deal_id', json_extract(p.value, '$.deal_id'),
                   'position_key', json_extract(p.value, '$.position_key'),
                   'reference', json_extract(p.value, '$.reference')
               )) FROM json_each(s.result, '$.positions') p WHERE p.type = 'object'
           ) END AS positions
    FROM snapshots s
    LEFT JOIN json_each(s.result, '$.risk_by_factor') b ON b.type = 'object'
        AND json_extract(b.value, '$.factor') = :factor
        AND json_extract(b.value, '$.measure') = :measure
        AND json_extract(b.value, '$.unit') = :unit
    ORDER BY s.as_of
""")


def _period(fund: Fund, start: date, end: date) -> dict:
    return {"currency": fund.currency, "from_date": start.isoformat(), "to_date": end.isoformat()}


def _query_period(fund: Fund, start: date, end: date) -> dict:
    return {"fund_id": fund.id, "start": start.isoformat(), "end": end.isoformat()}


def _day(row) -> dict:
    return {"as_of": row["as_of"], "run_id": row["run_id"], "publication_id": row["publication_id"],
            "version": row["version"], "coverage": {"covered": row["risk_covered"], "eligible": row["risk_eligible"]}}


def fund_risk_catalog(session: Session, fund: Fund, start: date, end: date) -> dict:
    days = []
    factors = {}
    for row in session.execute(_CATALOG, _query_period(fund, start, end)).mappings():
        days.append(_day(row))
        for descriptor in json.loads(row["factors"]):
            key = tuple(descriptor[field] for field in ("factor", "measure", "unit"))
            if not all(isinstance(value, str) and value for value in key):
                continue
            previous = factors.get(key)
            descriptor["days_count"] = (previous["days_count"] if previous else 0) + 1
            descriptor["label"] = descriptor["label"] or descriptor["factor"]
            factors[key] = descriptor
    return {**_period(fund, start, end), "days": days, "factors": [factors[key] for key in sorted(factors)]}


def _point(as_of: str, row, known: bool) -> dict:
    if row is None:
        return {"as_of": as_of, "run_id": None, "publication_id": None, "version": None,
                "status": "NO_PUBLICATION", "net": None, "gross": None, "covered": None, "missing_count": None,
                "coverage": {"covered": None, "eligible": None}}
    source = _day(row)
    if row["bucket_exists"]:
        net, gross = number(row["net"]), number(row["gross"])
        covered, missing = row["covered"], row["missing_count"]
        if row["status"] == "NOT_APPLICABLE" and covered == missing == 0:
            status, net, gross = "NO_EXPOSURE", 0.0, 0.0
        elif net is None or gross is None or not covered:
            status, net, gross = "UNAVAILABLE", None, None
        else:
            status = "COMPLETE" if row["status"] == "COMPLETE" and missing == 0 else "PARTIAL"
    elif (known and row["has_risk"] and not row["factor_present"]
          and row["risk_eligible"] is not None and row["risk_covered"] == row["risk_eligible"]):
        # A complete risk snapshot with no row for this factor is evidence of
        # exposure absence. Another measure/unit of the same factor cannot prove it.
        status, net, gross, covered, missing = "NO_EXPOSURE", 0.0, 0.0, 0, 0
    else:
        status, net, gross, covered, missing = "NO_EVIDENCE", None, None, None, None
    return {**source, "status": status, "net": net, "gross": gross, "covered": covered, "missing_count": missing}


def _attribution(row) -> dict:
    portfolios = {portfolio["id"]: portfolio.get("name") for portfolio in json.loads(row["portfolios"] or "[]")}
    contributors = json.loads(row["contributors"] or "[]")
    for contributor in contributors:
        contributor["portfolio_name"] = portfolios.get(contributor.get("portfolio_id"))

    covered_positions = {(line.get("portfolio_id"), line.get("position_key")) for line in contributors}
    uncovered = {}
    for position in json.loads(row["positions"] or "[]"):
        key = position["position_key"]
        if (position["portfolio_id"], key) not in covered_positions:
            uncovered.setdefault(key, []).append(position)
    missing = []
    for key in json.loads(row["missing"] or "[]"):
        candidates = uncovered.get(key, [])
        # Historical missing rows hold a position key only. The same equity
        # key can be present in several pockets, so leave ambiguous scope blank.
        item = candidates[0].copy() if len(candidates) == 1 else {
            "position_key": key, "portfolio_id": None, "deal_id": None, "reference": None,
        }
        item["portfolio_name"] = portfolios.get(item["portfolio_id"])
        missing.append(item)
    return {"contributors": contributors, "missing": missing}


def fund_risk_series(
    session: Session, fund: Fund, start: date, end: date, factor: str, measure: str, unit: str,
    detail_date: date | None = None,
) -> dict:
    detail_key = detail_date.isoformat() if detail_date else None
    descriptor = {"factor": factor, "measure": measure, "unit": unit}
    rows = {row["as_of"]: row for row in session.execute(_SERIES, {
        **_query_period(fund, start, end), **descriptor, "detail_date": detail_key,
    }).mappings()}
    known = any(row["bucket_exists"] for row in rows.values())
    label = next((row["label"] for row in reversed(rows.values()) if row["label"]), factor)
    series = []
    detail = None
    for ordinal in range(start.toordinal(), end.toordinal() + 1):
        key = date.fromordinal(ordinal).isoformat()
        row = rows.get(key)
        point = _point(key, row, known)
        series.append(point)
        if key == detail_key:
            attribution = _attribution(row) if row is not None else {"contributors": [], "missing": []}
            detail = {**point, **attribution}
    return {**_period(fund, start, end), "factor": {**descriptor, "label": label}, "series": series, "detail": detail}
