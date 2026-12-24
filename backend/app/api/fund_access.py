"""Authorization and write boundaries shared by the fund endpoints."""
from datetime import date
from typing import Annotated

from fastapi import Depends, HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .auth import get_current_user
from ..core.access import has_capability, require_capability
from ..core.audit import record_audit_event
from ..db.database import get_session
from ..db.fund_models import Fund, FundDealAllocation, FundPortfolioLink
from ..db.models import Deal, Portfolio, User
from ..runtime import business_today, consultation_mode
from ..services.business_access import can_read_deal

Current = Annotated[User, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_session)]


def prepare_fund(user: User) -> None:
    if not any(has_capability(user, capability) for capability in ("business.prepare", "operations.prepare")):
        raise HTTPException(403, "Votre profil ne permet pas de préparer un fonds.")


def fund_in_user_scope(fund: Fund, user: User) -> bool:
    if fund.entity_id is None:
        return fund.owner_id == user.id
    return fund.entity_id == user.entity_id


def check_fund_deals(session: Session, fund: Fund, user: User) -> None:
    """Fund evidence can contain restricted deals; enforce scope after creation too."""
    deals = session.exec(select(Deal).join(FundDealAllocation, FundDealAllocation.deal_id == Deal.id)
                         .where(FundDealAllocation.fund_id == fund.id)).all()
    if any(not can_read_deal(deal, user, session) for deal in deals):
        raise HTTPException(404, "Fonds introuvable.")


def read_fund(session: Session, fund_id: int, user: User) -> Fund:
    require_capability(user, "business.read")
    fund = session.get(Fund, fund_id)
    if fund is None or not fund_in_user_scope(fund, user):
        raise HTTPException(404, "Fonds introuvable.")
    check_fund_deals(session, fund, user)
    return fund


def portfolio_in_fund_scope(portfolio: Portfolio, fund: Fund, session: Session) -> bool:
    if fund.entity_id is None:
        return portfolio.entity_id is None and portfolio.user_id == fund.owner_id
    if portfolio.entity_id is not None:
        return portfolio.entity_id == fund.entity_id
    owner = session.get(User, portfolio.user_id)
    return owner is not None and owner.entity_id == fund.entity_id


def active_links(session: Session, fund_id: int, as_of: date) -> list[FundPortfolioLink]:
    return list(session.exec(select(FundPortfolioLink).where(
        FundPortfolioLink.fund_id == fund_id,
        FundPortfolioLink.effective_date <= as_of,
        (FundPortfolioLink.ended_on.is_(None)) | (FundPortfolioLink.ended_on > as_of),
    ).order_by(FundPortfolioLink.portfolio_id)).all())


def require_link(session: Session, fund: Fund, portfolio_id: int, as_of: date) -> FundPortfolioLink:
    link = next((row for row in active_links(session, fund.id, as_of) if row.portfolio_id == portfolio_id), None)
    if link is None:
        raise HTTPException(422, "Le portefeuille ne fait pas partie du fonds à cette date.")
    return link


def validate_business_date(value: date) -> None:
    if value > business_today():
        raise HTTPException(422, "La date d'effet est postérieure à la date métier.")


def lock_book(session: Session) -> None:
    if consultation_mode():
        raise HTTPException(403, "Cette installation est en consultation.")
    # Acquire the write lock before reading positions/cash used by a command.
    # In particular, two concurrent sell orders cannot consume the same shares.
    connection = session.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def commit_fund_change(
    session: Session, fund: Fund, user: User, action: str, *, after: dict, reference: str | None = None,
) -> None:
    record_audit_event(session, action=action, object_type="FUND", object_id=fund.id,
                       actor_user_id=user.id, result="SUCCESS", after=after, correlation_id=reference)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "Cette opération entre en conflit avec le registre du fonds.") from exc
