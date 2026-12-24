"""Published fund time series. A revised archive never rewrites another date's P&L."""
from datetime import date
from itertools import groupby
from math import fsum

from sqlalchemy import func
from sqlmodel import Session, select

from ..db.fund_models import Fund, FundPublication, FundRun
from .fund_dashboard_events import fund_dashboard_events
from .fund_marks import json_dict, number


def _version(publication: FundPublication, totals: dict) -> dict:
    return {
        "run_id": publication.run_id,
        "publication_id": publication.id,
        "version": publication.version,
        "published_at": publication.published_at,
        "nav": number(totals.get("nav")),
        "pnl": number(totals.get("pnl")),
        "pnl_from": totals.get("pnl_from"),
    }


def fund_dashboard(session: Session, fund: Fund, start: date, end: date) -> dict:
    """Project immutable publication results across dates and retain access to all versions."""
    publications = session.exec(select(
        FundPublication, func.json_extract(FundRun.result_json, "$.totals"),
        func.json_extract(FundRun.result_json, "$.coverage"),
    ).join(FundRun, FundRun.id == FundPublication.run_id).where(
        FundPublication.fund_id == fund.id, FundPublication.as_of_date.between(start, end),
    ).order_by(FundPublication.as_of_date, FundPublication.version.desc())).all()
    before_period = session.exec(select(FundPublication).where(
        FundPublication.fund_id == fund.id, FundPublication.as_of_date < start,
    ).order_by(FundPublication.as_of_date.desc(), FundPublication.version.desc())).first()

    series = []
    latest = []
    previous = before_period
    stale_days = 0
    expected_pnl_days = 0
    coherent_pnl = []
    for day, revisions in groupby(publications, key=lambda row: row[0].as_of_date):
        rows = list(revisions)
        published, raw_totals, raw_coverage = rows[0]
        totals = json_dict(raw_totals)
        versions = [_version(published, totals)]
        versions.extend(_version(revision, json_dict(old_totals)) for revision, old_totals, _ in rows[1:])
        basis = totals.get("pnl_previous_run_id")
        basis_matches = None if basis is None else (
            previous is not None and basis == previous.run_id and totals.get("pnl_from") == previous.as_of_date.isoformat()
        )
        stale_days += basis_matches is False
        if previous is not None:
            expected_pnl_days += 1
            pnl = versions[0]["pnl"]
            if basis_matches and pnl is not None:
                coherent_pnl.append(pnl)
        series.append({
            **versions[0], "as_of": day,
            "external_nav": number(totals.get("external_nav")),
            "confirmed_cash": number(totals.get("confirmed_cash")),
            "pnl_basis_is_current": basis_matches,
            "coverage": json_dict(raw_coverage),
            "versions_count": len(versions), "versions": versions,
        })
        latest.append(published)
        previous = published

    pnl_start = before_period or (latest[0] if latest else None)
    pnl_complete = bool(coherent_pnl) and expected_pnl_days == len(coherent_pnl)
    return {
        "currency": fund.currency, "from_date": start, "to_date": end,
        "series": series,
        "events": fund_dashboard_events(session, latest, start, end),
        "summary": {
            "publications_count": len(publications), "days_count": len(series),
            "pnl_covered_days": len(coherent_pnl), "stale_pnl_days": stale_days,
            "pnl": fsum(coherent_pnl) if pnl_complete else None,
            "pnl_from": pnl_start.as_of_date if latest and pnl_start else None,
            "pnl_to": latest[-1].as_of_date if latest else None,
        },
    }
