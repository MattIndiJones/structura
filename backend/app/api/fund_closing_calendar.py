"""Compact closing calendar and exact-version picker for a fund scope."""
from calendar import monthrange
from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import and_, func, literal
from sqlalchemy.orm import aliased
from sqlmodel import select

from .fund_access import Current, Database, read_fund
from ..core.calendar_budget import check_dates
from ..core.calendars import add_business_days
from ..db.fund_models import FundPortfolioLink, FundPublication, FundRun


router = APIRouter(prefix="/api/funds", tags=["funds"])

_RECENT_LIMIT = 40
_MONTH_LIMIT = 200
_AGENDA_CALENDAR = "XPAR"
_AGENDA_SESSIONS = 20


def _scope(fund_id, portfolio_id, run=FundRun):
    portfolio = run.portfolio_id.is_(None) if portfolio_id is None else run.portfolio_id == portfolio_id
    return (run.fund_id == fund_id, portfolio, run.status == "COMPLETE",
            run.mode == "close", run.result_json.is_not(None))


def _publication_join():
    return and_(FundPublication.run_id == FundRun.id, FundPublication.fund_id == FundRun.fund_id,
                FundPublication.as_of_date == FundRun.as_of_date, FundRun.portfolio_id.is_(None))


def _records(scope):
    return select(
        FundRun.id.label("run_id"), FundRun.as_of_date.label("as_of"), FundRun.portfolio_id,
        FundRun.mode, FundRun.created_at, FundRun.completed_at, FundPublication.id.label("publication_id"),
        FundPublication.version, FundPublication.published_at,
    ).outerjoin(FundPublication, _publication_join()).where(*scope)


def _run(row):
    return {"run_id": row.run_id, "as_of": row.as_of, "portfolio_id": row.portfolio_id, "mode": row.mode,
            "status": "PUBLISHED" if row.publication_id is not None else "COMPLETE",
            "publication_id": row.publication_id, "version": row.version, "created_at": row.created_at,
            "completed_at": row.completed_at, "published_at": row.published_at}


def _days(session, fund_id, portfolio_id, scope, first, last):
    publication_id = literal(None)
    if portfolio_id is None:
        published_run = aliased(FundRun)
        publication_id = select(FundPublication.id).join(published_run, and_(
            published_run.id == FundPublication.run_id, published_run.fund_id == FundPublication.fund_id,
            published_run.as_of_date == FundPublication.as_of_date,
        )).where(
            *_scope(fund_id, None, published_run), FundPublication.as_of_date == FundRun.as_of_date,
        ).order_by(FundPublication.version.desc(), FundPublication.id.desc()).limit(1).correlate(FundRun).scalar_subquery()
    rows = session.exec(select(
        FundRun.as_of_date, func.count(FundRun.id), func.count(FundPublication.id), func.max(FundRun.id),
        publication_id,
    ).outerjoin(FundPublication, _publication_join()).where(*scope).group_by(FundRun.as_of_date)).all()
    by_day = {day: (computed, published, latest_run, latest_publication)
              for day, computed, published, latest_run, latest_publication in rows}
    days = []
    for day_number in range(1, last.day + 1):
        day = first.replace(day=day_number)
        completed, published, latest_run, latest_publication = by_day.get(day, (0, 0, None, None))
        days.append({"date": day, "computed": completed > 0, "published": published > 0,
                     "completed_count": completed, "published_count": published, "latest_run_id": latest_run,
                     "latest_publication_id": latest_publication if published else None})
    return days


@router.get("/{fund_id}/closing-calendar")
def get_closing_calendar(
    fund_id: int,
    month: Annotated[str, Query(min_length=7, max_length=7, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")],
    current: Current,
    session: Database,
    portfolio_id: Annotated[int | None, Query(gt=0)] = None,
):
    fund = read_fund(session, fund_id, current)
    if portfolio_id is not None and session.exec(select(FundPortfolioLink.id).where(
        FundPortfolioLink.fund_id == fund.id, FundPortfolioLink.portfolio_id == portfolio_id,
    ).limit(1)).first() is None:
        raise HTTPException(404, "Portefeuille introuvable dans l’historique de ce fonds.")
    try:
        first = date.fromisoformat(f"{month}-01")
    except ValueError as exc:
        raise HTTPException(422, "Choisissez un mois valide au format AAAA-MM.") from exc
    last = first.replace(day=monthrange(first.year, first.month)[1])
    scope = _scope(fund.id, portfolio_id)
    monthly_scope = (*scope, FundRun.as_of_date.between(first, last))
    newest = (FundRun.as_of_date.desc(), FundRun.id.desc())
    recent = session.exec(_records(scope).order_by(*newest).limit(_RECENT_LIMIT)).all()
    # Reserve room for each date before taking additional attempts on a heavily recalculated day.
    daily_rank = func.row_number().over(partition_by=FundRun.as_of_date, order_by=FundRun.id.desc()).label("daily_rank")
    selected = session.exec(_records(monthly_scope).add_columns(daily_rank).order_by(
        daily_rank, *newest,
    ).limit(_MONTH_LIMIT + 1)).all()
    month_runs = sorted(selected[:_MONTH_LIMIT], key=lambda row: (row.as_of, row.run_id), reverse=True)
    return {"month": month, "portfolio_id": portfolio_id, "days": _days(session, fund.id, portfolio_id, monthly_scope, first, last),
            "recent": [_run(row) for row in recent], "month_runs": [_run(row) for row in month_runs],
            "month_runs_truncated": len(selected) > _MONTH_LIMIT}


@router.get("/{fund_id}/observation-sessions")
def get_observation_sessions(fund_id: int, as_of: date, current: Current, session: Database):
    read_fund(session, fund_id, current)
    try:
        check_dates(as_of)
        sessions = []
        day = as_of
        for _ in range(_AGENDA_SESSIONS):
            day = add_business_days(day, 1, _AGENDA_CALENDAR)
            sessions.append(day)
    except ValueError as exc:
        raise HTTPException(422, "Calendrier des observations indisponible pour cette date.") from exc
    return {"calendar": _AGENDA_CALENDAR, "sessions": sessions}
