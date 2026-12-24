"""Reproducible fund closes shared by the Funds and Risk entry points."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
import math

from sqlalchemy import update
from sqlmodel import Session, select

from ..core.amc_prices import fx_quote_to
from ..core.audit import record_audit_event
from ..core.valuation_context import canonical_fingerprint, canonical_json
from ..db.fund_models import (
    Fund, FundCashMovement, FundDealAllocation, FundDecision, FundEquityTrade, FundExternalMark,
    FundPortfolioLink, FundPublication, FundRun,
)
from ..db.models import Deal, DealEvent, ValuationRun
from ..db.trading_models import TradingExecution
from ..runtime import business_now, business_today
from .fund_coupons import coupon_applications
from .fund_marks import json_dict, number, utc
from .fund_snapshot import build_fund_snapshot, fund_cutoff
from .fund_terminal import recover_terminal_settlements


logger = logging.getLogger(__name__)
FUND_MODES = {"close", "valuation", "risk", "cash"}
_RUN_TIMEOUT = timedelta(hours=1)
_CALCULATION_VERSION = "structura-fund-close-v2"


def _lock(session: Session):
    connection = session.connection()
    if connection.dialect.name == "sqlite":
        driver = connection.connection.driver_connection
        if not driver.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")


def _source_rows(session, model, clauses):
    return session.exec(select(model).where(*clauses).order_by(model.id)).all()


def _serial(rows):
    return [row.model_dump(mode="json") for row in rows]


def _manifest(session: Session, fund: Fund, as_of: date, portfolio_id: int | None, mode: str) -> dict:
    from .fund_limits import policy_at

    links = _source_rows(session, FundPortfolioLink, (
        FundPortfolioLink.fund_id == fund.id, FundPortfolioLink.effective_date <= as_of,
    ))
    links = [link for link in links if (link.ended_on is None or as_of < link.ended_on)
             and (portfolio_id is None or link.portfolio_id == portfolio_id)]
    if portfolio_id is not None and not links:
        raise ValueError("Le portefeuille ne fait pas partie du fonds à cet arrêté.")
    pocket_ids = {row.portfolio_id for row in links}
    holdings = _source_rows(session, FundDealAllocation, (
        FundDealAllocation.fund_id == fund.id, FundDealAllocation.portfolio_id.in_(pocket_ids),
        FundDealAllocation.effective_date <= as_of,
    ))
    deal_ids = {row.deal_id for row in holdings}
    deals = _source_rows(session, Deal, (Deal.id.in_(deal_ids),))
    events = _source_rows(session, DealEvent, (DealEvent.deal_id.in_(deal_ids),))
    recovered = recover_terminal_settlements(session, deals, events)
    # Capture only economics, lifecycle facts and the contract version.
    # Valuation-cache pointers written by the run are outputs.
    deal_projection = [{name: getattr(row, name) for name in (
        "id", "status", "contract_version", "trade_date", "value_date", "nominal", "price_traded",
        "devise", "sens", "settlement_date", "payment_date", "settlement_amount", "realized_payout",
        "resolution_outcome",
    )} for row in deals]
    for row in deal_projection:
        settlement = recovered.get(row["id"])
        if settlement:
            row.update(settlement_amount=settlement.fraction, settlement_date=settlement.due_date.isoformat(),
                       settlement_evidence={"proposal_id": settlement.proposal_id, "event_id": settlement.event_id,
                                            "official_input_hash": settlement.input_hash})
    pricing_evidence = []
    for row in _source_rows(session, ValuationRun, (ValuationRun.deal_id.in_(deal_ids),)):
        payload = json_dict(row.result_json)
        if (payload.get("valuation_date") or str(json_dict(row.context_json).get("cutoff") or "")[:10]) != as_of.isoformat():
            continue
        if json_dict(row.diagnostics_json).get("purpose") == "fund_close":
            continue
        pricing_evidence.append([row.id, row.run_type, row.context_hash])
    policy = policy_at(session, fund.id, as_of) if portfolio_id is None else None
    return {
        "engine": _CALCULATION_VERSION, "mode": mode, "as_of": as_of.isoformat(), "portfolio_id": portfolio_id,
        "fund": {"id": fund.id, "name": fund.name, "currency": fund.currency, "timezone": fund.timezone,
                 "cutoff_time": fund.cutoff_time, "cutoff_reached": utc(business_now()) >= fund_cutoff(fund, as_of)},
        "links": _serial(links), "allocations": _serial(holdings), "deals": deal_projection,
        "equity_trades": _serial(_source_rows(session, FundEquityTrade, (
            FundEquityTrade.fund_id == fund.id, FundEquityTrade.portfolio_id.in_(pocket_ids),
            FundEquityTrade.trade_date <= as_of,
        ))),
        "cash": _serial(_source_rows(session, FundCashMovement, (
            FundCashMovement.fund_id == fund.id, FundCashMovement.portfolio_id.in_(pocket_ids),
            FundCashMovement.effective_date <= as_of,
        ))),
        "coupon_applications": _serial([
            application for application, _ in coupon_applications(session, fund.id, as_of, pocket_ids)
        ]),
        "external_marks": _serial(_source_rows(session, FundExternalMark, (
            FundExternalMark.fund_id == fund.id, FundExternalMark.portfolio_id.in_(pocket_ids),
            FundExternalMark.as_of_date == as_of,
        ))),
        "decisions": _serial(_source_rows(session, FundDecision, (
            FundDecision.fund_id == fund.id, FundDecision.effective_date == as_of,
            (FundDecision.portfolio_id.in_(pocket_ids)) | (FundDecision.portfolio_id.is_(None)),
        ))),
        "events": _serial(events),
        "settlements": _serial(_source_rows(session, TradingExecution, (TradingExecution.deal_id.in_(deal_ids),))),
        "pricing_evidence": pricing_evidence, "limit_policy": policy.model_dump(mode="json") if policy else None,
    }


def _previous_close(session: Session, run: FundRun) -> FundRun | None:
    if run.portfolio_id is not None:
        return session.exec(select(FundRun).where(
            FundRun.fund_id == run.fund_id, FundRun.portfolio_id == run.portfolio_id,
            FundRun.as_of_date < run.as_of_date, FundRun.status == "COMPLETE", FundRun.mode == "close",
        ).order_by(FundRun.as_of_date.desc(), FundRun.id.desc())).first()
    previous = session.exec(select(FundPublication).where(
        FundPublication.fund_id == run.fund_id, FundPublication.as_of_date < run.as_of_date,
    ).order_by(FundPublication.as_of_date.desc(), FundPublication.version.desc())).first()
    return session.get(FundRun, previous.run_id) if previous is not None else None


def _pnl(session: Session, fund: Fund, run: FundRun, snapshot: dict):
    old = _previous_close(session, run)
    if old is None:
        return
    old_snapshot = json_dict(old.result_json)
    old_nav = number((old_snapshot.get("totals") or {}).get("nav"))
    totals = snapshot["totals"]
    totals["pnl_from"] = old.as_of_date.isoformat()
    totals["pnl_previous_run_id"] = old.id
    if old_nav is None or totals["nav"] is None:
        return
    balances = []
    for flow in snapshot["investor_flows"]:
        day = date.fromisoformat(flow["date"])
        if day <= old.as_of_date:
            continue
        rate = number(flow["closing_fx"]) if day == run.as_of_date else number(
            fx_quote_to(flow["currency"], fund.currency, asof=day).get("rate"))
        if rate is None:
            snapshot["exceptions"].append({"code": "PNL_FLOW_FX", "message": "Change d’un flux investisseur indisponible.",
                                           "portfolio_id": flow["portfolio_id"], "position_key": None, "blocking": False})
            return
        flow["pnl_fx"] = rate
        balances.append(flow["amount"] * rate)
    totals["pnl_external_flows"] = math.fsum(balances)
    totals["pnl"] = totals["nav"] - old_nav - totals["pnl_external_flows"]


def run_fund_process(session: Session, fund: Fund, actor_id: int, as_of: date,
                     portfolio_id: int | None = None, mode: str = "close",
                     *, refresh: bool = False) -> FundRun:
    """Reserve a durable attempt shared by both screens, then capture its result."""
    if mode not in FUND_MODES:
        raise ValueError("Processus de fonds inconnu.")
    if as_of > business_today():
        raise ValueError("La date de l’arrêté ne peut pas être future.")
    _lock(session)
    fund_id = fund.id
    manifest = _manifest(session, fund, as_of, portfolio_id, mode)
    previous = _previous_close(session, FundRun(fund_id=fund_id, portfolio_id=portfolio_id, as_of_date=as_of))
    manifest["previous_run_id"] = previous.id if previous is not None else None
    fingerprint = canonical_fingerprint(manifest)
    scope_key = f"{as_of.isoformat()}:{portfolio_id if portfolio_id is not None else 'fund'}:{mode}"
    existing = session.exec(select(FundRun).where(
        FundRun.fund_id == fund_id, FundRun.scope_key == scope_key, FundRun.context_hash == fingerprint,
    ).order_by(FundRun.attempt.desc())).first()
    now = datetime.utcnow()
    if existing is not None and existing.status == "COMPLETE" and not refresh:
        session.commit()
        return existing
    if existing is not None and existing.status == "RUNNING":
        if now - existing.created_at <= _RUN_TIMEOUT:
            session.commit()
            return existing
        existing.status = "INTERRUPTED"
        existing.error = "Le calcul précédent a été interrompu."
        existing.completed_at = now
        session.add(existing)
    run = FundRun(fund_id=fund_id, portfolio_id=portfolio_id, as_of_date=as_of, scope_key=scope_key,
                  mode=mode, context_hash=fingerprint, attempt=existing.attempt + 1 if existing else 1,
                  status="RUNNING", context_json=canonical_json(manifest), created_by=actor_id, created_at=now)
    session.add(run)
    session.flush()
    run_id = run.id
    record_audit_event(session, action="FUND_RUN_STARTED", object_type="FUND_RUN", object_id=run_id,
                       actor_user_id=actor_id, result="STARTED",
                       after={"fund_id": fund_id, "scope": scope_key, "context_hash": fingerprint})
    session.commit()
    try:
        from .fund_limits import evaluate_limits, policy_at
        snapshot = build_fund_snapshot(session, fund, actor_id, as_of, portfolio_id, mode, refresh=refresh)
        snapshot["decisions"] = manifest["decisions"]
        _pnl(session, fund, run, snapshot)
        snapshot["limits"] = evaluate_limits(policy_at(session, fund.id, as_of), snapshot) if portfolio_id is None else []
        # A concurrent movement or new archive must be picked up by a fresh
        # attempt, never published as if it were the original scope's result.
        completed_manifest = _manifest(session, fund, as_of, portfolio_id, mode)
        refreshed_previous = _previous_close(session, run)
        completed_manifest["previous_run_id"] = refreshed_previous.id if refreshed_previous is not None else None
        if canonical_fingerprint(completed_manifest) != fingerprint:
            raise ValueError("Les données du portefeuille ont changé pendant le calcul. Relancez l’arrêté.")
        outcome = "COMPLETE"
        result_json = canonical_json(snapshot)
        error = None
    except Exception as exc:
        session.rollback()
        if not isinstance(exc, ValueError):
            logger.exception("Fund process %s failed", run_id)
        outcome = "FAILED"
        result_json = None
        error = str(exc) if isinstance(exc, ValueError) else "Le calcul de fonds a échoué."

    changed = session.execute(update(FundRun).where(FundRun.id == run_id, FundRun.status == "RUNNING")
                              .values(status=outcome, completed_at=datetime.utcnow(),
                                      result_json=result_json, error=error))
    if changed.rowcount == 1:
        record_audit_event(session, action="FUND_RUN_FINISHED", object_type="FUND_RUN", object_id=run_id,
                           actor_user_id=actor_id, result=outcome,
                           after={"fund_id": fund_id, "scope": scope_key, "context_hash": fingerprint})
        session.commit()
    else:
        session.rollback()
    return session.get(FundRun, run_id, populate_existing=True)


def publish_fund_run(session: Session, fund: Fund, run: FundRun, actor_id: int) -> FundPublication:
    """Freeze a final fund publication; economics remain those of the run."""
    _lock(session)
    if run.fund_id != fund.id or run.portfolio_id is not None or run.mode != "close" or run.status != "COMPLETE":
        raise ValueError("Seul un calcul de clôture complet au niveau fonds peut être publié.")
    previous = session.exec(select(FundPublication).where(FundPublication.run_id == run.id)).first()
    if previous is not None:
        session.commit()
        return previous
    if utc(business_now()) < fund_cutoff(fund, run.as_of_date):
        raise ValueError("La clôture ne peut être publiée avant l’heure d’arrêté du fonds.")
    payload = json_dict(run.result_json)
    if (number((payload.get("totals") or {}).get("nav")) is None
            or any(item.get("blocking") for item in payload.get("exceptions", ()))):
        raise ValueError("Les écarts bloquants de valorisation ou de trésorerie doivent être traités avant publication.")
    current_manifest = _manifest(session, fund, run.as_of_date, None, "close")
    current_previous = _previous_close(session, run)
    current_manifest["previous_run_id"] = current_previous.id if current_previous is not None else None
    if canonical_fingerprint(current_manifest) != run.context_hash:
        raise ValueError("Les données de l’arrêté ont changé depuis le calcul. Relancez la clôture.")
    last = session.exec(select(FundPublication).where(
        FundPublication.fund_id == fund.id, FundPublication.as_of_date == run.as_of_date,
    ).order_by(FundPublication.version.desc())).first()
    if last is not None and last.run_id > run.id:
        raise ValueError("Une version plus récente est déjà publiée pour cette date.")
    publication = FundPublication(fund_id=fund.id, run_id=run.id, as_of_date=run.as_of_date,
                                  version=last.version + 1 if last else 1, supersedes_id=last.id if last else None,
                                  published_by=actor_id)
    session.add(publication)
    session.flush()
    record_audit_event(session, action="FUND_CLOSE_PUBLISHED", object_type="FUND", object_id=fund.id,
                       actor_user_id=actor_id, result="SUCCESS",
                       after={"publication_id": publication.id, "run_id": run.id, "version": publication.version,
                              "as_of": run.as_of_date.isoformat(), "context_hash": run.context_hash})
    session.commit()
    return publication
