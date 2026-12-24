"""Append-only cash, execution and market evidence for a fund portfolio."""
from datetime import datetime, time, timezone
from math import fsum, isclose
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from .fund_access import (
    Current, Database, commit_fund_change, lock_book, prepare_fund, read_fund,
    require_link, validate_business_date,
)
from .fund_contracts import CashEntry, CashTransfer, CouponApplication, EquityExecution, ExternalMark, SettlementEntry
from ..core.access import require_booking_permission, require_capability
from ..core.risk_lifecycle import TERMINAL_EVENT_STATUSES
from ..db.fund_models import FundCashMovement, FundCouponApplication, FundDealAllocation, FundEquityTrade, FundExternalMark
from ..db.models import Deal, DealEvent, position_sign
from ..db.trading_models import TradingExecution
from ..runtime import business_today
from ..services.fund_coupons import AMOUNT_TOLERANCE, coupon_applications, coupon_schedule
from ..services.fund_terminal import recover_terminal_settlements, terminal_event_matches_contract

router = APIRouter()


def existing_record(session: Session, model, fund_id: int, request_key: str, expected: dict):
    row = session.exec(select(model).where(model.fund_id == fund_id, model.request_key == request_key)).first()
    if row is not None and any(getattr(row, field) != value for field, value in expected.items()):
        raise HTTPException(409, "Cette clé de saisie est déjà utilisée pour une autre opération.")
    return row


def cash_fields(body: CashEntry | SettlementEntry, kind: str) -> dict:
    return dict(portfolio_id=body.portfolio_id, currency=body.currency, amount=body.amount,
                kind=kind, effective_date=body.value_date, reference=body.reference)


def cash_row(row: FundCashMovement) -> dict:
    value_date = row.effective_date.isoformat()
    return {**row.model_dump(mode="json"), "value_date": value_date}


@router.get("/{fund_id}/coupons")
def read_coupons(fund_id: int, current: Current, session: Database):
    fund = read_fund(session, fund_id, current)
    day = business_today()
    receipts = session.exec(select(FundCashMovement, Deal.reference).join(
        Deal, Deal.id == FundCashMovement.deal_id,
    ).where(FundCashMovement.fund_id == fund.id, FundCashMovement.kind == "COUPON",
            FundCashMovement.effective_date <= day)
      .order_by(FundCashMovement.effective_date, FundCashMovement.id)).all()
    applied = {}
    for application, _ in coupon_applications(session, fund.id, day):
        applied.setdefault(application.receipt_id, []).append(application.amount)
    unapplied = []
    for receipt, reference in receipts:
        remaining = receipt.amount - fsum(applied.get(receipt.id, ()))
        if abs(remaining) > AMOUNT_TOLERANCE:
            unapplied.append({**cash_row(receipt), "deal_reference": reference, "amount_unapplied": remaining})
    return {"as_of": day.isoformat(), "coupons": coupon_schedule(session, fund.id, day),
            "unapplied_receipts": unapplied}


def validate_coupon_application(session, receipt, due_date, amount):
    coupon = next((row for row in coupon_schedule(session, receipt.fund_id, business_today(), receipt.deal_id)
                   if row["portfolio_id"] == receipt.portfolio_id and row["due_date"] == due_date.isoformat()
                   and row["currency"] == receipt.currency), None)
    if coupon is None:
        raise HTTPException(422, "Aucun coupon justifié à cette échéance pour ce deal.")
    if (abs(amount) <= AMOUNT_TOLERANCE or coupon["amount_remaining"] * amount <= 0 or
            abs(amount) > abs(coupon["amount_remaining"]) + AMOUNT_TOLERANCE):
        raise HTTPException(422, "Le montant ne correspond pas au sens ou au solde du coupon.")
    used = session.exec(select(func.sum(FundCouponApplication.amount)).where(
        FundCouponApplication.receipt_id == receipt.id,
    )).one() if receipt.id is not None else None
    available = receipt.amount - (used or 0)
    if available * amount <= 0 or abs(amount) > abs(available) + AMOUNT_TOLERANCE:
        raise HTTPException(422, "Le montant dépasse le solde de la preuve bancaire ou son sens est incorrect.")
    return coupon


@router.post("/{fund_id}/coupon-applications", status_code=201)
def post_coupon_application(fund_id: int, body: CouponApplication, current: Current, session: Database):
    require_capability(current, "trading.settle")
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    receipt = session.get(FundCashMovement, body.receipt_id)
    if (receipt is None or receipt.fund_id != fund.id or receipt.kind != "COUPON"
            or receipt.deal_id is None or receipt.effective_date > business_today()):
        raise HTTPException(404, "Preuve de coupon introuvable dans ce fonds.")
    payload = body.model_dump(exclude={"request_key"})
    key = f"manual:{body.request_key}"
    existing = existing_record(session, FundCouponApplication, fund.id, key, payload)
    if existing is not None:
        return existing.model_dump(mode="json")
    coupon = validate_coupon_application(session, receipt, body.due_date, body.amount)
    row = FundCouponApplication(fund_id=fund.id, created_by=current.id, request_key=key, **payload)
    session.add(row)
    commit_fund_change(session, fund, current, "FUND_COUPON_APPLIED",
                       after={**body.model_dump(mode="json"), "coupon": coupon},
                       reference=receipt.reference)
    session.refresh(row)
    return row.model_dump(mode="json")


@router.post("/{fund_id}/cash", status_code=201)
def post_cash(fund_id: int, body: CashEntry, current: Current, session: Database):
    require_capability(current, "operations.prepare")
    validate_business_date(body.value_date)
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    kind = {"ADJUSTMENT": "OTHER"}.get(body.kind.upper(), body.kind.upper())
    if kind not in {"OPENING", "DEPOSIT", "WITHDRAWAL", "FEE", "OTHER"}:
        raise HTTPException(422, "Type de mouvement de trésorerie inconnu.")
    if (body.amount == 0 or (kind in {"OPENING", "DEPOSIT"} and body.amount < 0)
            or (kind in {"WITHDRAWAL", "FEE"} and body.amount > 0)):
        raise HTTPException(422, "Le montant signé ne correspond pas au mouvement.")
    require_link(session, fund, body.portfolio_id, body.value_date)
    payload = cash_fields(body, kind)
    existing = existing_record(session, FundCashMovement, fund.id, body.request_key, payload)
    if existing is not None:
        return cash_row(existing)
    if kind == "OPENING" and session.exec(select(FundCashMovement.id).where(
        FundCashMovement.fund_id == fund.id, FundCashMovement.portfolio_id == body.portfolio_id,
        FundCashMovement.currency == body.currency, FundCashMovement.kind == "OPENING",
    )).first() is not None:
        raise HTTPException(409, "Un solde d'ouverture existe déjà pour ce portefeuille et cette devise.")
    row = FundCashMovement(fund_id=fund.id, created_by=current.id, request_key=body.request_key, **payload)
    session.add(row)
    commit_fund_change(session, fund, current, "FUND_CASH_RECORDED", after=payload, reference=body.request_key)
    return cash_row(row)


@router.post("/{fund_id}/transfers", status_code=201)
def post_transfer(fund_id: int, body: CashTransfer, current: Current, session: Database):
    require_capability(current, "operations.prepare")
    validate_business_date(body.value_date)
    if body.from_portfolio_id == body.to_portfolio_id:
        raise HTTPException(422, "Les portefeuilles du transfert doivent être différents.")
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    common = dict(currency=body.currency, effective_date=body.value_date, kind="TRANSFER",
                  reference=body.reference, transfer_key=body.request_key)
    debit = dict(**common, portfolio_id=body.from_portfolio_id, amount=-body.amount)
    credit = dict(**common, portfolio_id=body.to_portfolio_id, amount=body.amount)
    debit_key, credit_key = f"transfer-out:{body.request_key}", f"transfer-in:{body.request_key}"
    existing_debit = existing_record(session, FundCashMovement, fund.id, debit_key, debit)
    existing_credit = existing_record(session, FundCashMovement, fund.id, credit_key, credit)
    if existing_debit is not None and existing_credit is not None:
        return [cash_row(existing_debit), cash_row(existing_credit)]
    if existing_debit is not None or existing_credit is not None:
        raise HTTPException(409, "Il manque une jambe au transfert existant.")
    require_link(session, fund, body.from_portfolio_id, body.value_date)
    require_link(session, fund, body.to_portfolio_id, body.value_date)
    balance = session.exec(select(func.sum(FundCashMovement.amount)).where(
        FundCashMovement.fund_id == fund.id,
        FundCashMovement.portfolio_id == body.from_portfolio_id,
        FundCashMovement.currency == body.currency,
        FundCashMovement.effective_date <= body.value_date,
    )).one() or 0
    if body.amount - balance > 1e-8:
        raise HTTPException(422, "Solde confirmé insuffisant dans la devise du transfert.")
    rows = [FundCashMovement(fund_id=fund.id, created_by=current.id, request_key=key, **leg)
            for key, leg in ((debit_key, debit), (credit_key, credit))]
    session.add_all(rows)
    commit_fund_change(session, fund, current, "FUND_CASH_TRANSFERRED",
                       after={"debit": debit, "credit": credit}, reference=body.request_key)
    return [cash_row(row) for row in rows]


def trade_amount(trade: FundEquityTrade) -> float:
    gross = trade.quantity * trade.unit_price
    return -gross - trade.fees if trade.side == "BUY" else gross - trade.fees


def validate_stock(session: Session, trade: FundEquityTrade) -> None:
    book = list(session.exec(select(FundEquityTrade).where(
        FundEquityTrade.fund_id == trade.fund_id,
        FundEquityTrade.portfolio_id == trade.portfolio_id,
        FundEquityTrade.ticker == trade.ticker,
    ).order_by(FundEquityTrade.trade_date, FundEquityTrade.id)).all())
    if any(row.currency != trade.currency for row in book):
        raise HTTPException(422, "Ce ticker est déjà enregistré dans une autre devise dans ce portefeuille.")
    book.append(trade)
    quantity = 0.0
    for row in sorted(book, key=lambda row: row.trade_date):
        quantity += row.quantity if row.side == "BUY" else -row.quantity
        if quantity < -1e-8:
            raise HTTPException(409, "La vente dépasse la quantité détenue dans ce portefeuille.")
    balances: dict = {}
    for row in book:
        balances[row.settlement_date] = balances.get(row.settlement_date, 0) + (
            row.quantity if row.side == "BUY" else -row.quantity)
    quantity = 0.0
    for day in sorted(balances):
        quantity += balances[day]
        if quantity < -1e-8:
            raise HTTPException(409, "La quantité livrable est insuffisante à la date du règlement.")


@router.post("/{fund_id}/equity-trades", status_code=201)
def book_equity(fund_id: int, body: EquityExecution, current: Current, session: Database):
    require_booking_permission(current)
    validate_business_date(body.trade_date)
    if body.settlement_date < body.trade_date:
        raise HTTPException(422, "Le règlement ne peut pas précéder la négociation.")
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    require_link(session, fund, body.portfolio_id, body.trade_date)
    payload = body.model_dump(exclude={"request_key"})
    payload["ticker"] = body.ticker.upper()
    existing = existing_record(session, FundEquityTrade, fund.id, body.request_key, payload)
    if existing is not None:
        return existing.model_dump(mode="json")
    if session.exec(select(FundEquityTrade.id).where(
        FundEquityTrade.fund_id == fund.id, FundEquityTrade.broker == body.broker,
        FundEquityTrade.external_reference == body.external_reference,
    )).first() is not None:
        raise HTTPException(409, "Cette exécution externe est déjà enregistrée.")
    trade = FundEquityTrade(fund_id=fund.id, request_key=body.request_key, created_by=current.id, **payload)
    validate_stock(session, trade)
    session.add(trade)
    commit_fund_change(session, fund, current, "FUND_EQUITY_BOOKED", after=payload, reference=body.request_key)
    session.refresh(trade)
    return trade.model_dump(mode="json")


def settlement_obligation(session: Session, fund_id: int, body: SettlementEntry) -> tuple[float | None, str]:
    if body.equity_trade_id is not None:
        trade = session.get(FundEquityTrade, body.equity_trade_id)
        if trade is None or trade.fund_id != fund_id or trade.portfolio_id != body.portfolio_id:
            raise HTTPException(404, "Exécution au comptant introuvable.")
        if body.kind != "SETTLEMENT" or body.value_date < trade.trade_date:
            raise HTTPException(422, "Type ou date de règlement incompatible avec l'exécution.")
        return trade_amount(trade), trade.currency
    deal = session.get(Deal, body.deal_id)
    allocation = session.exec(select(FundDealAllocation).where(
        FundDealAllocation.deal_id == body.deal_id, FundDealAllocation.fund_id == fund_id,
        FundDealAllocation.portfolio_id == body.portfolio_id,
        FundDealAllocation.effective_date <= body.value_date,
    )).first()
    if deal is None or allocation is None:
        raise HTTPException(404, "Deal affecté au portefeuille introuvable.")
    if body.kind == "COUPON":
        # A coupon proof can come from the bank before the next internal mark.
        # Record it separately from both the opening and final cash transfers.
        return None, deal.devise
    if body.kind == "REDEMPTION":
        terminal = session.exec(select(DealEvent).where(
            DealEvent.deal_id == deal.id, DealEvent.status.in_(TERMINAL_EVENT_STATUSES),
            DealEvent.event_date <= body.value_date.isoformat(),
        )).all()
        if len(terminal) != 1 or not terminal_event_matches_contract(deal, terminal[0]):
            raise HTTPException(422, "La constatation terminale contractuelle reste à confirmer.")
        amount = deal.settlement_amount
        if amount is None:
            evidence = recover_terminal_settlements(session, [deal]).get(deal.id)
            amount = evidence.fraction if evidence else None
        if amount is None:
            raise HTTPException(422, "Le montant contractuel du remboursement reste indéterminé.")
        return position_sign(deal) * deal.nominal * amount, deal.devise
    execution = session.exec(select(TradingExecution).where(TradingExecution.deal_id == deal.id)).first()
    if execution is not None and execution.settlement_status == "SETTLED":
        raise HTTPException(409, "Le règlement initial est déjà confirmé dans Trading.")
    return -position_sign(deal) * deal.nominal * deal.price_traded / 100, deal.devise


@router.post("/{fund_id}/settlements", status_code=201)
def post_settlement(fund_id: int, body: SettlementEntry, current: Current, session: Database):
    require_capability(current, "trading.settle")
    validate_business_date(body.value_date)
    if (body.deal_id is None) == (body.equity_trade_id is None) or body.amount == 0:
        raise HTTPException(422, "Choisissez une exécution ou un deal et indiquez le mouvement signé.")
    if body.coupon_due_date is not None and body.kind != "COUPON":
        raise HTTPException(422, "L’échéance de coupon est réservée aux règlements de coupon.")
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    require_link(session, fund, body.portfolio_id, body.value_date)
    payload = dict(**cash_fields(body, body.kind), deal_id=body.deal_id, equity_trade_id=body.equity_trade_id)
    existing = existing_record(session, FundCashMovement, fund.id, body.request_key, payload)
    if existing is not None:
        if body.kind == "COUPON":
            automatic = session.exec(select(FundCouponApplication).where(
                FundCouponApplication.fund_id == fund.id,
                FundCouponApplication.request_key == f"receipt:{existing.id}",
            )).first()
            if (automatic.due_date if automatic is not None else None) != body.coupon_due_date:
                raise HTTPException(409, "Cette preuve est déjà enregistrée avec une autre affectation.")
        return cash_row(existing)
    expected, currency = settlement_obligation(session, fund.id, body)
    if currency != body.currency:
        raise HTTPException(422, "La devise diffère de celle de l'engagement.")
    entries = session.exec(select(FundCashMovement).where(
        FundCashMovement.fund_id == fund.id, FundCashMovement.portfolio_id == body.portfolio_id,
        FundCashMovement.kind == body.kind, FundCashMovement.deal_id == body.deal_id,
        FundCashMovement.equity_trade_id == body.equity_trade_id,
    )).all()
    if any(row.reference == body.reference for row in entries):
        raise HTTPException(409, "Cette preuve est déjà enregistrée pour ce paiement.")
    if expected is not None:
        remaining = expected - fsum(row.amount for row in entries)
        if remaining * body.amount <= 0 or (
            abs(body.amount) > abs(remaining) and not isclose(body.amount, remaining, rel_tol=0, abs_tol=0.005)
        ):
            raise HTTPException(422, "Le règlement dépasse le solde de l'engagement ou son sens est incorrect.")
    row = FundCashMovement(fund_id=fund.id, created_by=current.id, request_key=body.request_key, **payload)
    coupon = (validate_coupon_application(session, row, body.coupon_due_date, body.amount)
              if body.coupon_due_date is not None else None)
    session.add(row)
    audit = payload
    if body.coupon_due_date is not None:
        session.flush()
        session.add(FundCouponApplication(fund_id=fund.id, receipt_id=row.id, due_date=body.coupon_due_date,
                                          amount=body.amount, request_key=f"receipt:{row.id}", created_by=current.id))
        audit = {**payload, "receipt_id": row.id, "coupon_due_date": body.coupon_due_date, "coupon": coupon}
    commit_fund_change(session, fund, current, "FUND_SETTLEMENT_RECORDED", after=audit, reference=body.request_key)
    return cash_row(row)


def validate_mark_position(session: Session, fund_id: int, body: ExternalMark) -> str:
    kind, separator, identifier = body.position_key.partition(":")
    if separator and kind == "deal" and identifier.isascii() and identifier.isdigit() and body.unit == "percent":
        allocation = session.exec(select(FundDealAllocation).where(
            FundDealAllocation.fund_id == fund_id, FundDealAllocation.portfolio_id == body.portfolio_id,
            FundDealAllocation.deal_id == int(identifier), FundDealAllocation.effective_date <= body.as_of,
        )).first()
        if allocation is not None:
            trade = session.get(Deal, allocation.deal_id)
            if trade.devise == body.currency:
                return f"deal:{allocation.deal_id}"
    if separator and kind == "equity" and body.unit == "per_share" and body.value >= 0:
        ticker = identifier.upper()
        trade = session.exec(select(FundEquityTrade).where(
            FundEquityTrade.fund_id == fund_id, FundEquityTrade.portfolio_id == body.portfolio_id,
            FundEquityTrade.ticker == ticker, FundEquityTrade.currency == body.currency,
            FundEquityTrade.trade_date <= body.as_of,
        )).first()
        if trade is not None:
            return f"equity:{ticker}"
    raise HTTPException(422, "La position, l'unité ou la devise du prix externe est incompatible.")


@router.post("/{fund_id}/marks", status_code=201)
def post_external_mark(fund_id: int, body: ExternalMark, current: Current, session: Database):
    prepare_fund(current)
    validate_business_date(body.as_of)
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    require_link(session, fund, body.portfolio_id, body.as_of)
    zone = ZoneInfo(fund.timezone)
    cutoff = datetime.combine(body.as_of, time.fromisoformat(fund.cutoff_time), tzinfo=zone)
    observed_at = body.observed_at or cutoff
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=zone)
    if observed_at > cutoff:
        raise HTTPException(422, "Le prix a été observé après l'heure de coupure de l'arrêté.")
    payload = dict(portfolio_id=body.portfolio_id, position_key=validate_mark_position(session, fund.id, body),
                   value=body.value, unit=body.unit, currency=body.currency, as_of_date=body.as_of,
                   observed_at=observed_at.astimezone(timezone.utc).replace(tzinfo=None), source=body.source,
                   quote_type=body.quote_type)
    existing = existing_record(session, FundExternalMark, fund.id, body.request_key, payload)
    if existing is not None:
        return existing.model_dump(mode="json")
    row = FundExternalMark(fund_id=fund.id, created_by=current.id, request_key=body.request_key, **payload)
    session.add(row)
    commit_fund_change(session, fund, current, "FUND_EXTERNAL_MARK_RECORDED", after=payload, reference=body.request_key)
    session.refresh(row)
    return row.model_dump(mode="json")
