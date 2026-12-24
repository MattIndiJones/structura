"""Reproducible fund closes shared by the Funds and Risk entry points."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
import logging
import math

from sqlalchemy import update
from sqlmodel import Session, select

from ..core import market_storage
from ..core.audit import record_audit_event
from ..core.valuation_context import canonical_fingerprint, canonical_json
from ..db.fund_models import (
    Fund, FundCashMovement, FundDealAllocation, FundDecision, FundEquityTrade, FundExternalMark,
    FundPortfolioLink, FundPublication, FundRun,
)
from ..db.models import Deal, DealEvent, OfficialFixingVersion, ValuationRun
from ..db.trading_models import TradingExecution
from ..runtime import business_now, business_today
from .fund_coupons import coupon_applications
from .fund_marks import (
    archive_observed_before, dated, json_dict, local_deal_bars, local_equity_mark, local_fx_mark, number, utc,
)
from .fund_risk import json_dict_list
from .fund_snapshot import INVESTOR_FLOW_KINDS, build_fund_snapshot, fund_cutoff
from .fund_terminal import recover_terminal_settlements


logger = logging.getLogger(__name__)
FUND_MODES = {"close", "valuation", "risk", "cash"}
_RUN_TIMEOUT = timedelta(hours=1)
_CALCULATION_VERSION = "structura-fund-close-v3"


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


def _market_inputs(fund, as_of, cutoff, deals, trades, cash, previous, portfolio_id, deal_bars):
    share_balances = defaultdict(float)
    for row in trades:
        share_balances[row.portfolio_id, row.ticker.upper(), row.currency] += (
            row.quantity if row.side == "BUY" else -row.quantity)
    equities = {(ticker, currency) for (_, ticker, currency), quantity in share_balances.items()
                if abs(quantity) > 0.000001}
    currencies = {row.devise or fund.currency for row in deals} | {row.currency for row in [*trades, *cash]}
    flow_dates = {(row.effective_date, row.currency) for row in cash
                  if previous and previous.as_of_date < row.effective_date < as_of
                  and (row.kind in INVESTOR_FLOW_KINDS or portfolio_id is not None and row.kind == "TRANSFER")}
    starts = {}
    for deal in deals:
        day = min(dated(deal.strike_date) or as_of, as_of) - timedelta(days=7)
        for underlying in json_dict_list(deal.underlyings_json):
            if ticker := underlying.get("ticker"):
                starts[ticker] = min(starts.get(ticker, day), day)
    with market_storage.read_view():
        for ticker, day in sorted(starts.items()):
            deal_bars[ticker] = local_deal_bars(ticker, day.isoformat(), as_of.isoformat(), cutoff)
        return {
            "equities": {f"{ticker}|{currency}": local_equity_mark(ticker, currency, as_of, cutoff)
                         for ticker, currency in sorted(equities)},
            "fx": {currency: local_fx_mark(currency, fund.currency, as_of, cutoff)
                   for currency in sorted(currencies)},
            "flow_fx": {f"{day.isoformat()}|{currency}": local_fx_mark(
                currency, fund.currency, day, fund_cutoff(fund, day)) for day, currency in sorted(flow_dates)},
            "deal_history": {ticker: result[2] for ticker, result in deal_bars.items()},
        }


def _manifest(session: Session, fund: Fund, as_of: date, portfolio_id: int | None, mode: str,
              previous: FundRun | None, cutoff: datetime, deal_bars: dict | None = None) -> dict:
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
    fixing_ids = {row.current_fixing_version_id for row in events
                  if row.event_date <= as_of.isoformat() and row.current_fixing_version_id is not None}
    fixings = _source_rows(session, OfficialFixingVersion, (OfficialFixingVersion.id.in_(fixing_ids),))
    fixing_clocks = [{"id": row.id, "observed_at": utc(row.observed_at).isoformat(),
                      "eligible": utc(row.observed_at) <= cutoff} for row in fixings]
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
        if archive_observed_before(row, payload, cutoff):
            pricing_evidence.append([row.id, row.run_type, row.context_hash])
    policy = policy_at(session, fund.id, as_of) if portfolio_id is None else None
    trades = _source_rows(session, FundEquityTrade, (
        FundEquityTrade.fund_id == fund.id, FundEquityTrade.portfolio_id.in_(pocket_ids),
        FundEquityTrade.trade_date <= as_of,
    ))
    cash = _source_rows(session, FundCashMovement, (
        FundCashMovement.fund_id == fund.id, FundCashMovement.portfolio_id.in_(pocket_ids),
        FundCashMovement.effective_date <= as_of,
    ))
    return {
        "engine": _CALCULATION_VERSION, "mode": mode, "as_of": as_of.isoformat(), "portfolio_id": portfolio_id,
        "previous_run_id": previous.id if previous is not None else None,
        "fund": {"id": fund.id, "name": fund.name, "currency": fund.currency, "timezone": fund.timezone,
                 "cutoff_time": fund.cutoff_time, "cutoff_reached": cutoff == fund_cutoff(fund, as_of)},
        "links": _serial(links), "allocations": _serial(holdings), "deals": deal_projection,
        "equity_trades": _serial(trades), "cash": _serial(cash),
        "coupon_applications": _serial([
            application for application, _ in coupon_applications(session, fund.id, as_of, pocket_ids)
        ]),
        "external_marks": _serial(_source_rows(session, FundExternalMark, (
            FundExternalMark.fund_id == fund.id, FundExternalMark.portfolio_id.in_(pocket_ids),
            FundExternalMark.as_of_date == as_of, FundExternalMark.observed_at <= cutoff.replace(tzinfo=None),
        ))),
        "decisions": _serial(_source_rows(session, FundDecision, (
            FundDecision.fund_id == fund.id, FundDecision.effective_date == as_of,
            (FundDecision.portfolio_id.in_(pocket_ids)) | (FundDecision.portfolio_id.is_(None)),
        ))),
        "events": _serial(events), "fixing_observations": fixing_clocks,
        "settlements": _serial(_source_rows(session, TradingExecution, (TradingExecution.deal_id.in_(deal_ids),))),
        "pricing_evidence": pricing_evidence, "limit_policy": policy.model_dump(mode="json") if policy else None,
        "market_inputs": _market_inputs(fund, as_of, cutoff, deals, trades, cash, previous, portfolio_id,
                                       deal_bars if deal_bars is not None else {}),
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


def _pnl(run: FundRun, snapshot: dict, old: FundRun | None, flow_fx: dict):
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
        proof = flow_fx.get(f"{flow['date']}|{flow['currency']}")
        rate = number(proof.get("rate") if proof else flow["closing_fx"])
        if rate is None:
            snapshot["exceptions"].append({"code": "PNL_FLOW_FX", "message": "Change d’un flux investisseur indisponible.",
                                           "portfolio_id": flow["portfolio_id"], "position_key": None, "blocking": False})
            return
        flow["pnl_fx"] = rate
        if proof:
            flow["pnl_fx_evidence"] = proof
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
    previous = _previous_close(session, FundRun(fund_id=fund_id, portfolio_id=portfolio_id, as_of_date=as_of))
    cutoff = min(fund_cutoff(fund, as_of), utc(business_now()))
    deal_bars = {}
    manifest = _manifest(session, fund, as_of, portfolio_id, mode, previous, cutoff, deal_bars)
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
        market_inputs = manifest["market_inputs"]
        snapshot = build_fund_snapshot(session, fund, actor_id, as_of, portfolio_id, mode, refresh=refresh,
                                       market_cutoff=cutoff, market_inputs=market_inputs, deal_bars=deal_bars)
        snapshot["decisions"] = manifest["decisions"]
        _pnl(run, snapshot, previous, market_inputs["flow_fx"])
        snapshot["limits"] = evaluate_limits(policy_at(session, fund.id, as_of), snapshot) if portfolio_id is None else []
        # A concurrent movement or new archive must be picked up by a fresh
        # attempt, never published as if it were the original scope's result.
        refreshed_previous = _previous_close(session, run)
        completed_cutoff = min(fund_cutoff(fund, as_of), utc(business_now()))
        completed_manifest = _manifest(session, fund, as_of, portfolio_id, mode, refreshed_previous, completed_cutoff)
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
    current_previous = _previous_close(session, run)
    current_manifest = _manifest(session, fund, run.as_of_date, None, "close", current_previous,
                                 fund_cutoff(fund, run.as_of_date))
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
