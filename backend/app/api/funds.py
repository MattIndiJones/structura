"""Portfolio holdings, calculations and dated publications of a fund."""
from datetime import date, datetime, timedelta
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Response
from sqlalchemy import or_
from sqlmodel import Session, select

from .fund_access import (
    Current, Database, active_links, check_fund_deals, commit_fund_change,
    fund_in_user_scope, lock_book, portfolio_in_fund_scope, prepare_fund, read_fund,
    require_link, validate_business_date,
)
from .fund_contracts import FundAllocation, FundCreate, FundDecisionRequest, FundPortfolios, RiskPolicyRequest, RunRequest
from .fund_movements import cash_row, existing_record, router as movements_router
from ..core.access import require_capability
from ..db.fund_models import (
    Fund, FundCashMovement, FundDealAllocation, FundEquityTrade, FundExternalMark,
    FundPortfolioLink, FundPublication, FundRiskPolicy, FundRun,
)
from ..db.models import Deal, DealPortfolioMembership, Portfolio
from ..runtime import business_today, consultation_mode
from ..services.business_access import can_read_deal, deal_entity_id
from ..services.fund_limits import policy_at

router = APIRouter(prefix="/api/funds", tags=["funds"])
router.include_router(movements_router)


def portfolio_row(session: Session, link: FundPortfolioLink) -> dict:
    portfolio = session.get(Portfolio, link.portfolio_id)
    return {"id": link.portfolio_id, "name": portfolio.name,
            "effective_date": link.effective_date.isoformat(),
            "ended_on": link.ended_on.isoformat() if link.ended_on else None}


def fund_row(session: Session, fund: Fund, as_of: date) -> dict:
    links = active_links(session, fund.id, as_of)
    return {**fund.model_dump(mode="json"),
            "portfolios": [portfolio_row(session, link) for link in links]}


def deal_row(deal: Deal) -> dict:
    return {key: getattr(deal, key) for key in
            ("id", "reference", "product_type", "nominal", "devise", "trade_date", "price_traded", "sens")}


def run_row(run: FundRun, *, include_result: bool = True) -> dict:
    as_of = run.as_of_date.isoformat()
    values = run.model_dump(mode="json", exclude={"context_json", "result_json"})
    values["as_of"] = as_of
    if include_result:
        values["context"] = json.loads(run.context_json)
        values["result"] = json.loads(run.result_json) if run.result_json else None
    return values


def publication_row(publication: FundPublication) -> dict:
    as_of = publication.as_of_date.isoformat()
    return {**publication.model_dump(mode="json"), "as_of": as_of}


def ensure_can_close_link(session: Session, link: FundPortfolioLink) -> None:
    # Keep a used pocket in the fund until a closure/transfer of its economic
    # balances can be modelled explicitly. Removing a tag must never drop NAV.
    for model in (FundDealAllocation, FundEquityTrade, FundCashMovement):
        if session.exec(select(model.id).where(
            model.fund_id == link.fund_id, model.portfolio_id == link.portfolio_id,
        )).first() is not None:
            raise HTTPException(409, "Ce portefeuille porte un historique économique. Rapprochez sa sortie avant de le détacher.")


def change_links(session: Session, fund: Fund, portfolio_ids: list[int], effective_date: date, actor_id: int) -> None:
    requested = set(portfolio_ids)
    current_links = {link.portfolio_id: link for link in active_links(session, fund.id, effective_date)}
    for portfolio_id, link in current_links.items():
        if portfolio_id in requested:
            continue
        if effective_date <= link.effective_date:
            raise HTTPException(409, "La date de sortie doit suivre la date de rattachement.")
        ensure_can_close_link(session, link)
        link.ended_on = effective_date
        link.ended_at = datetime.utcnow()
        link.ended_by = actor_id
        session.add(link)
    for portfolio_id in sorted(requested - current_links.keys()):
        portfolio = session.get(Portfolio, portfolio_id)
        if portfolio is None or not portfolio_in_fund_scope(portfolio, fund, session):
            raise HTTPException(404, "Portefeuille introuvable pour ce fonds.")
        collision = session.exec(select(FundPortfolioLink.id).where(
            FundPortfolioLink.portfolio_id == portfolio_id,
            or_(FundPortfolioLink.ended_on.is_(None), FundPortfolioLink.ended_on > effective_date),
        )).first()
        if collision is not None:
            raise HTTPException(409, "Ce portefeuille possède déjà un rattachement économique à cette date.")
        session.add(FundPortfolioLink(fund_id=fund.id, portfolio_id=portfolio_id,
                                     effective_date=effective_date, created_by=actor_id))


@router.get("")
def list_funds(current: Current, session: Database, portfolio_id: int | None = None, as_of: date | None = None):
    require_capability(current, "business.read")
    day = as_of or business_today()
    statement = select(Fund).where(Fund.entity_id == current.entity_id).order_by(Fund.name, Fund.id)
    if portfolio_id is not None:
        statement = statement.join(FundPortfolioLink, FundPortfolioLink.fund_id == Fund.id).where(
            FundPortfolioLink.portfolio_id == portfolio_id, FundPortfolioLink.effective_date <= day,
            or_(FundPortfolioLink.ended_on.is_(None), FundPortfolioLink.ended_on > day),
        )
    rows = []
    for fund in session.exec(statement).all():
        if not fund_in_user_scope(fund, current):
            continue
        try:
            check_fund_deals(session, fund, current)
        except HTTPException as error:
            if error.status_code != 404:
                raise
            continue
        rows.append(fund_row(session, fund, day))
    return rows


@router.post("", status_code=201)
def create_fund(body: FundCreate, current: Current, session: Database):
    prepare_fund(current)
    if current.entity_id is None:
        raise HTTPException(409, "Un fonds doit être rattaché à une organisation.")
    try:
        ZoneInfo(body.timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(422, "Le fuseau horaire n'est pas reconnu.") from exc
    day = body.effective_date or business_today()
    validate_business_date(day)
    lock_book(session)
    if session.exec(select(Fund.id).where(Fund.entity_id == current.entity_id, Fund.name == body.name)).first():
        raise HTTPException(409, "Ce nom de fonds existe déjà dans l'organisation.")
    fund = Fund(entity_id=current.entity_id, owner_id=current.id, name=body.name, currency=body.currency,
                timezone=body.timezone, cutoff_time=body.cutoff_time)
    session.add(fund)
    session.flush()
    change_links(session, fund, body.portfolio_ids, day, current.id)
    commit_fund_change(session, fund, current, "FUND_CREATED",
                       after={**body.model_dump(mode="json"), "effective_date": day.isoformat()})
    return fund_row(session, fund, day)


@router.get("/{fund_id}")
def get_fund(fund_id: int, current: Current, session: Database, as_of: date | None = None):
    from ..db.fund_models import FundDecision

    fund = read_fund(session, fund_id, current)
    day = as_of or business_today()
    allocations = session.exec(select(FundDealAllocation, Deal)
                               .join(Deal, FundDealAllocation.deal_id == Deal.id)
                               .where(FundDealAllocation.fund_id == fund_id,
                                      FundDealAllocation.effective_date <= day)
                               .order_by(FundDealAllocation.effective_date, FundDealAllocation.id)).all()
    eligible = select(Deal).where(
        Deal.uat_batch_id.is_(None), Deal.trade_date <= day.isoformat(),
        ~select(FundDealAllocation.id).where(FundDealAllocation.deal_id == Deal.id).exists(),
    ).order_by(Deal.trade_date.desc(), Deal.id.desc())
    candidates = []
    for deal in session.exec(eligible):
        if not deal.trade_date or deal_entity_id(deal, session) != fund.entity_id or not can_read_deal(deal, current, session):
            continue
        candidates.append(deal_row(deal))
        if len(candidates) == 250:
            break
    trades = session.exec(select(FundEquityTrade).where(
        FundEquityTrade.fund_id == fund_id, FundEquityTrade.trade_date <= day,
    ).order_by(FundEquityTrade.trade_date.desc(), FundEquityTrade.id.desc())).all()
    cash = session.exec(select(FundCashMovement).where(
        FundCashMovement.fund_id == fund_id, FundCashMovement.effective_date <= day,
    ).order_by(FundCashMovement.effective_date.desc(), FundCashMovement.id.desc())).all()
    marks = session.exec(select(FundExternalMark).where(
        FundExternalMark.fund_id == fund_id, FundExternalMark.as_of_date <= day,
    ).order_by(FundExternalMark.as_of_date.desc(), FundExternalMark.id.desc())).all()
    latest = session.exec(select(FundRun).where(
        FundRun.fund_id == fund_id, FundRun.portfolio_id.is_(None),
        FundRun.as_of_date <= day, FundRun.mode == "close", FundRun.status == "COMPLETE",
    ).order_by(FundRun.as_of_date.desc(), FundRun.id.desc())).first()
    published = session.exec(select(FundPublication).where(
        FundPublication.fund_id == fund_id, FundPublication.as_of_date <= day,
    ).order_by(FundPublication.as_of_date.desc(), FundPublication.version.desc())).first()
    policy = policy_at(session, fund_id, day)
    decisions = session.exec(select(FundDecision).where(
        FundDecision.fund_id == fund_id, FundDecision.effective_date <= day,
    ).order_by(FundDecision.effective_date.desc(), FundDecision.id.desc()).limit(100)).all()
    return {**fund_row(session, fund, day), "as_of": day.isoformat(),
            "eligible_deals": candidates,
            "allocations": [{**row.model_dump(mode="json"), "deal": deal_row(deal)} for row, deal in allocations],
            "equity_trades": [row.model_dump(mode="json") for row in trades],
            "cash_movements": [cash_row(row) for row in cash],
            "external_marks": [row.model_dump(mode="json") for row in marks],
            "risk_policy": policy.model_dump(mode="json") if policy is not None else None,
            "decisions": [row.model_dump(mode="json") for row in decisions],
            "latest_snapshot": run_row(latest) if latest is not None else None,
            "latest_publication": publication_row(published) if published is not None else None}


@router.patch("/{fund_id}/portfolios")
def set_fund_portfolios(fund_id: int, body: FundPortfolios, current: Current, session: Database):
    prepare_fund(current)
    validate_business_date(body.effective_date)
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    previous = {link.portfolio_id for link in active_links(session, fund.id, body.effective_date)}
    if previous != set(body.portfolio_ids):
        change_links(session, fund, body.portfolio_ids, body.effective_date, current.id)
        commit_fund_change(session, fund, current, "FUND_PORTFOLIOS_CHANGED",
                           after=body.model_dump(mode="json"), reference=body.request_key)
    return fund_row(session, fund, body.effective_date)


@router.post("/{fund_id}/allocations", status_code=201)
def allocate_deal(fund_id: int, body: FundAllocation, current: Current, session: Database):
    prepare_fund(current)
    validate_business_date(body.effective_date)
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    require_link(session, fund, body.portfolio_id, body.effective_date)
    deal = session.get(Deal, body.deal_id)
    if deal is None or deal.uat_batch_id is not None or deal_entity_id(deal, session) != fund.entity_id or not can_read_deal(
        deal, current, session
    ):
        raise HTTPException(404, "Deal booké introuvable dans le périmètre du fonds.")
    try:
        trade_date = date.fromisoformat(deal.trade_date)
    except ValueError as exc:
        raise HTTPException(422, "Le deal ne possède pas de date de négociation valide.") from exc
    if body.effective_date < trade_date:
        raise HTTPException(422, "L'affectation ne peut pas précéder la négociation.")
    existing = session.exec(select(FundDealAllocation).where(FundDealAllocation.deal_id == deal.id)).first()
    if existing is not None:
        if (existing.fund_id, existing.portfolio_id, existing.effective_date) != (
            fund.id, body.portfolio_id, body.effective_date,
        ):
            raise HTTPException(409, "Le deal possède déjà une affectation économique.")
        return {**existing.model_dump(mode="json"), "deal": deal_row(deal)}
    allocation = FundDealAllocation(fund_id=fund.id, portfolio_id=body.portfolio_id, deal_id=deal.id,
                                    effective_date=body.effective_date, created_by=current.id)
    session.add(allocation)
    # Make the selected deal visible in the existing Risk portfolio. Other
    # view memberships remain valid and carry no economic allocation.
    if session.exec(select(DealPortfolioMembership.id).where(
        DealPortfolioMembership.deal_id == deal.id, DealPortfolioMembership.portfolio_id == body.portfolio_id,
    )).first() is None:
        session.add(DealPortfolioMembership(deal_id=deal.id, portfolio_id=body.portfolio_id,
                                            added_by_user_id=current.id))
    commit_fund_change(session, fund, current, "FUND_DEAL_ALLOCATED",
                       after=body.model_dump(mode="json"), reference=body.request_key)
    session.refresh(allocation)
    return {**allocation.model_dump(mode="json"), "deal": deal_row(deal)}


@router.post("/{fund_id}/risk-policy", status_code=201)
def set_risk_policy(fund_id: int, body: RiskPolicyRequest, current: Current, session: Database):
    require_capability(current, "operations.validate")
    validate_business_date(body.as_of)
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    payload = dict(effective_date=body.as_of, issuer_pct_max=body.issuer_pct_max,
                   scenario_loss_pct_max=body.scenario_loss_pct_max, cash_floor=body.cash_floor)
    existing = existing_record(session, FundRiskPolicy, fund.id, body.request_key, payload)
    if existing is not None:
        return existing.model_dump(mode="json")
    policy = FundRiskPolicy(fund_id=fund.id, created_by=current.id, request_key=body.request_key, **payload)
    session.add(policy)
    commit_fund_change(session, fund, current, "FUND_LIMITS_CHANGED", after=payload, reference=body.request_key)
    session.refresh(policy)
    return policy.model_dump(mode="json")


def read_run(session: Session, fund: Fund, run_id: int) -> FundRun:
    row = session.get(FundRun, run_id)
    if row is None or row.fund_id != fund.id:
        raise HTTPException(404, "Calcul du fonds introuvable.")
    return row


@router.post("/{fund_id}/decisions", status_code=201)
def post_decision(fund_id: int, body: FundDecisionRequest, current: Current, session: Database):
    from ..db.fund_models import FundDecision

    prepare_fund(current)
    validate_business_date(body.as_of)
    lock_book(session)
    fund = read_fund(session, fund_id, current)
    if body.portfolio_id is not None:
        require_link(session, fund, body.portfolio_id, body.as_of)
    if body.run_id is not None:
        run = read_run(session, fund, body.run_id)
        if run.as_of_date != body.as_of or (run.portfolio_id is not None and run.portfolio_id != body.portfolio_id):
            raise HTTPException(422, "Le calcul choisi ne correspond pas au contexte de la décision.")
    payload = dict(effective_date=body.as_of, portfolio_id=body.portfolio_id, run_id=body.run_id,
                   subject=body.subject, state=body.state, note=body.note)
    existing = existing_record(session, FundDecision, fund.id, body.request_key, payload)
    if existing is not None:
        return existing.model_dump(mode="json")
    row = FundDecision(fund_id=fund.id, request_key=body.request_key, created_by=current.id, **payload)
    session.add(row)
    commit_fund_change(session, fund, current, "FUND_DECISION_RECORDED", after=payload, reference=body.request_key)
    session.refresh(row)
    return row.model_dump(mode="json")


@router.get("/{fund_id}/runs")
def list_runs(fund_id: int, current: Current, session: Database, portfolio_id: int | None = None,
              as_of: date | None = None):
    fund = read_fund(session, fund_id, current)
    query = select(FundRun).where(FundRun.fund_id == fund.id)
    if portfolio_id is not None:
        query = query.where(FundRun.portfolio_id == portfolio_id)
    query = query.order_by(FundRun.as_of_date.desc(), FundRun.id.desc())
    query = query.where(FundRun.as_of_date == as_of) if as_of is not None else query.limit(100)
    rows = session.exec(query).all()
    return [run_row(row, include_result=False) for row in rows]


@router.get("/{fund_id}/runs/{run_id}")
def get_run(fund_id: int, run_id: int, current: Current, session: Database):
    return run_row(read_run(session, read_fund(session, fund_id, current), run_id))


@router.post("/{fund_id}/runs", status_code=201)
def start_run(fund_id: int, body: RunRequest, current: Current, session: Database):
    from ..services.fund_calculations import run_fund_process

    prepare_fund(current)
    if consultation_mode():
        raise HTTPException(403, "Cette installation est en consultation.")
    validate_business_date(body.as_of)
    fund = read_fund(session, fund_id, current)
    if body.portfolio_id is not None:
        require_link(session, fund, body.portfolio_id, body.as_of)
    try:
        run = run_fund_process(session, fund, current.id, body.as_of, body.portfolio_id, body.mode,
                               refresh=body.refresh)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return run_row(run)


@router.post("/{fund_id}/runs/{run_id}/publish", status_code=201)
def publish_run(fund_id: int, run_id: int, current: Current, session: Database):
    from ..services.fund_calculations import publish_fund_run

    require_capability(current, "operations.validate")
    if consultation_mode():
        raise HTTPException(403, "Cette installation est en consultation.")
    fund = read_fund(session, fund_id, current)
    run = read_run(session, fund, run_id)
    try:
        publication = publish_fund_run(session, fund, run, current.id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return publication_row(publication)


@router.get("/{fund_id}/publications")
def list_publications(fund_id: int, current: Current, session: Database, as_of: date | None = None,
                      from_date: date | None = None, to_date: date | None = None):
    fund = read_fund(session, fund_id, current)
    query = select(FundPublication).where(FundPublication.fund_id == fund.id).order_by(
        FundPublication.as_of_date.desc(), FundPublication.version.desc(),
    )
    has_period = from_date is not None or to_date is not None
    if as_of is not None and has_period:
        raise HTTPException(422, "Choisissez une date d’arrêté ou une période de publication.")
    if has_period:
        start, end = _dashboard_period(from_date, to_date)
        query = query.where(FundPublication.as_of_date.between(start, end))
    elif as_of is not None:
        query = query.where(FundPublication.as_of_date == as_of)
    else:
        query = query.limit(100)
    rows = session.exec(query).all()
    return [publication_row(row) for row in rows]


def _dashboard_period(from_date: date | None, to_date: date | None) -> tuple[date, date]:
    today = business_today()
    end = to_date or today
    start = from_date or date.fromordinal(max(end.toordinal() - 55, 1))
    if start > end or end > today or end - start > timedelta(days=365):
        raise HTTPException(422, "Choisissez une période passée ou en cours de 366 jours maximum.")
    return start, end


@router.get("/{fund_id}/dashboard")
def get_fund_dashboard(fund_id: int, current: Current, session: Database,
                       from_date: date | None = None, to_date: date | None = None):
    from ..services.fund_dashboard import fund_dashboard

    fund = read_fund(session, fund_id, current)
    start, end = _dashboard_period(from_date, to_date)
    return fund_dashboard(session, fund, start, end)


@router.get("/{fund_id}/dashboard/risk")
def get_fund_risk_history(
    fund_id: int, current: Current, session: Database, from_date: date | None = None, to_date: date | None = None,
    factor: str | None = None, measure: str | None = None, unit: str | None = None, detail_date: date | None = None,
):
    from ..services.fund_risk_history import fund_risk_catalog, fund_risk_series

    fund = read_fund(session, fund_id, current)
    start, end = _dashboard_period(from_date, to_date)
    if factor is None and measure is None and unit is None and detail_date is None:
        return fund_risk_catalog(session, fund, start, end)
    if not factor or not measure or not unit:
        raise HTTPException(422, "Indiquez le facteur, la mesure et l’unité du risque.")
    if detail_date is not None and not start <= detail_date <= end:
        raise HTTPException(422, "La date des contributions doit être comprise dans la période.")
    return fund_risk_series(session, fund, start, end, factor, measure, unit, detail_date)


@router.get("/{fund_id}/publications/{publication_id}")
def get_fund_publication(fund_id: int, publication_id: int, current: Current, session: Database):
    fund = read_fund(session, fund_id, current)
    publication = session.get(FundPublication, publication_id)
    if publication is None or publication.fund_id != fund.id:
        raise HTTPException(404, "Arrêté publié introuvable.")
    run = read_run(session, fund, publication.run_id)
    return {**publication_row(publication), "result": json.loads(run.result_json) if run.result_json else None}


@router.get("/{fund_id}/publications/{publication_id}/report")
def get_publication_report(fund_id: int, publication_id: int, current: Current, session: Database,
                           format: str = "csv"):
    from ..services.fund_reports import render_fund_publication

    fund = read_fund(session, fund_id, current)
    row = session.get(FundPublication, publication_id)
    if row is None or row.fund_id != fund.id:
        raise HTTPException(404, "Arrêté publié introuvable.")
    if format not in {"csv", "pdf"}:
        raise HTTPException(422, "Format de rapport inconnu.")
    run = read_run(session, fund, row.run_id)
    payload, media_type = render_fund_publication(row, run, format)
    filename = f"fonds-{fund.id}-{row.as_of_date}-v{row.version}.{format}"
    return Response(payload, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
