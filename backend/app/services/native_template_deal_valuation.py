"""Official life-cycle facts and immutable MtM runs for deterministic native Deals."""

from datetime import date, datetime, timezone
from functools import cache
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, Field
from sqlmodel import Session, select

from ..core.audit import record_audit_event
from ..core.product.credit_pilot import CreditCase
from ..core.product.credit_results import CreditContext, CreditResult
from ..core.product.models import FRNTerms, IRSTerms, FrozenModel, FrozenObject, Product
from ..core.product.native_market import NativeValuationContext, prepare_native_context
from ..core.product.rates_market import EuriborFixing, PaymentConfirmation, RatesSource
from ..core.product.rates_payscript import rates_payoff
from ..core.product.rates_pilot import RatesCase, pilot_market
from ..core.product.rates_pricing import RatesPriceResult, price_rates
from ..core.valuation_context import canonical_json, json_transport_fingerprint
from ..db.models import User, ValuationRun
from ..runtime import business_now
from .exotic_product_booking import is_native_template_deal
from .exotic_product_lifecycle import FactRow, _load_native_deal_scope, read_exotic_ledger
from .native_template_credit import price_booked_credit
from .native_template_lifecycle import template_event_states
from .native_valuation_explain import native_explain_engine_fingerprint
from .native_write_policy import native_writes_enabled
from .product_repository import ProductError, lock_command_actor


RUN_TYPE = "NATIVE_TEMPLATE_MTM"
_PARIS = ZoneInfo("Europe/Paris")
_RATES = (FRNTerms, IRSTerms)
_CREDIT_MARKET_CASES = ("INITIAL-DATED", "SURVIVAL-PAR", "SURVIVAL-UPFRONT")


class NativeCreditAssumptions(FrozenModel):
    pricing_recovery_fraction: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    funding_bps: float = Field(default=0, ge=-5_000, le=5_000, allow_inf_nan=False)


class NativeTemplateMtmRequest(FrozenModel):
    expected_contract_version: int = Field(gt=0)
    case: RatesCase | CreditCase
    cutoff: AwareDatetime | None = None
    assumptions: NativeCreditAssumptions = Field(default_factory=NativeCreditAssumptions)


class _FrozenMtm(FrozenModel):
    deal_id: int
    contract_version: int
    product: Product
    booking: FrozenObject
    case: RatesCase | CreditCase
    cutoff: AwareDatetime
    facts: tuple[FactRow, ...]
    assumptions: NativeCreditAssumptions
    engine_fingerprint: str


class _FrozenResult(FrozenModel):
    result: RatesPriceResult | CreditResult
    context: NativeValuationContext | CreditContext
    economic_dirty_pv_eur: float | None


class NativeTemplateMtm(_FrozenResult):
    valuation_run_id: int
    deal_id: int
    product_id: int
    terms_version: int
    product_revision: int
    contract_version: int
    schedule_fingerprint: str
    cutoff: datetime
    valuation_date: date
    created_at: datetime
    case: RatesCase | CreditCase
    facts: tuple[FactRow, ...]
    replay_compatible: bool
    market_quality: str = "synthetic"
    archive_kind: str = "native_template"


class NativeTemplateReplay(FrozenModel):
    matched: bool = True
    valuation: NativeTemplateMtm


@cache
def _engine(family: str):
    return json_transport_fingerprint({
        "core": native_explain_engine_fingerprint(family),
        "lifecycle": Path(__file__).read_text(encoding="utf-8"),
        "credit": Path(__file__).with_name("native_template_credit.py").read_text(encoding="utf-8"),
    })


def _market_source(row: FactRow) -> RatesSource:
    return RatesSource(kind="deal_lifecycle", provider="Registre du Deal", reference=row.source_reference)


def _rates_value(inputs: _FrozenMtm) -> _FrozenResult:
    product = inputs.product
    market, _ = pilot_market(inputs.case)
    events = {row.event_id: row for row in template_event_states(
        product, inputs.booking.to_dict(), inputs.facts, inputs.cutoff,
    )}
    fixings, payments = [], []
    for row in inputs.facts:
        common = dict(version=1, status="validated", source=_market_source(row), available_at=row.available_at,
                      validated_at=row.validated_at)
        if row.fact.kind == "rate_fixing":
            fixings.append(EuriborFixing(fixing_id=str(row.id), observation_date=row.event_date,
                                        currency="EUR", index="EURIBOR", tenor="3M", rate=row.fact.rate_fraction,
                                        **common))
        elif row.fact.kind == "payment_confirmed":
            payments.append(PaymentConfirmation(fact_id=str(row.id), schedule_fingerprint=product.native_schedule.fingerprint,
                                                flow_id=events[row.event_id].flow_id,
                                                effect_date=row.observed_at.astimezone(_PARIS).date(),
                                                amount_eur=row.fact.amount_eur, **common))
    governed = market.model_copy(update={"fixings": tuple(fixings), "payments": tuple(payments)})
    context = prepare_native_context(product, valuation_date=market.market_date, cutoff=inputs.cutoff,
                                     market=governed, use_deal_lifecycle=True, allow_overdue_rates_payments=True)
    payoff, equivalent = rates_payoff(product)[:2] if product.terms.payoff_mode == "scripted" else (None, False)
    result = price_rates(product, context, payoff=payoff, equivalent_payoff=equivalent)
    return _FrozenResult(result=result, context=context, economic_dirty_pv_eur=result.economic_pv_eur)


def _calculate(inputs: _FrozenMtm) -> _FrozenResult:
    if isinstance(inputs.product.terms, _RATES):
        return _rates_value(inputs)
    result, context, economic = price_booked_credit(
        inputs.product, inputs.booking.to_dict(), inputs.case, inputs.cutoff, inputs.facts,
        recovery=inputs.assumptions.pricing_recovery_fraction, funding_bps=inputs.assumptions.funding_bps,
    )
    return _FrozenResult(result=result, context=context, economic_dirty_pv_eur=economic)


def _scope(session: Session, deal_id: int, user: User):
    deal, product, schedule = _load_native_deal_scope(session, deal_id, user)
    if not is_native_template_deal(deal):
        raise ProductError("NATIVE_DEAL_NOT_FOUND", "Deal Template introuvable.", 404)
    return deal, product, schedule


def _present(run, inputs, output: _FrozenResult) -> NativeTemplateMtm:
    family = "rates" if isinstance(inputs.product.terms, _RATES) else "credit"
    return NativeTemplateMtm(
        result=output.result, context=output.context, economic_dirty_pv_eur=output.economic_dirty_pv_eur,
        valuation_run_id=run.id, deal_id=inputs.deal_id, cutoff=inputs.cutoff,
        product_id=inputs.product.product_id, terms_version=inputs.product.terms_version,
        product_revision=inputs.product.revision,
        contract_version=inputs.contract_version, schedule_fingerprint=inputs.product.native_schedule.fingerprint,
        valuation_date=output.context.valuation_date, created_at=run.created_at.replace(tzinfo=timezone.utc),
        case=inputs.case, facts=inputs.facts, replay_compatible=run.engine_fingerprint == _engine(family),
    )


def _read(run):
    try:
        data, result = json.loads(run.context_json), json.loads(run.result_json)
        inputs, output = _FrozenMtm.model_validate(data), _FrozenResult.model_validate(result)
        if (json_transport_fingerprint(data) != run.context_hash
                or json_transport_fingerprint(result) != json.loads(run.diagnostics_json)["result_fingerprint"]
                or (inputs.deal_id, inputs.contract_version, inputs.engine_fingerprint)
                != (run.deal_id, run.contract_version, run.engine_fingerprint)):
            raise ValueError("archive binding")
    except (ValueError, KeyError, TypeError) as exc:
        raise ProductError("NATIVE_MTM_ARCHIVE_INVALID", "L’archive du MtM natif est incohérente.") from exc
    return inputs, output


def stage_template_mtm(session: Session, deal_id: int, user: User, body: NativeTemplateMtmRequest) -> NativeTemplateMtm:
    _scope(session, deal_id, user)
    if not native_writes_enabled(user, session):
        raise ProductError("NATIVE_MTM_RECIPE_ONLY", "Le calcul conservé exige un compte habilité de recette.", 403)
    lock_command_actor(session, user)
    deal, product, schedule = _scope(session, deal_id, user)
    if deal.contract_version != body.expected_contract_version:
        raise ProductError("NATIVE_MTM_CONTRACT_STALE", "La version du contrat a changé. Rechargez le Deal.")
    booking = json.loads(deal.market_snapshot_json)
    clock = business_now()
    now = clock.astimezone(timezone.utc) if clock.tzinfo else clock.replace(tzinfo=timezone.utc)
    if isinstance(product.terms, _RATES):
        family = "rates"
        if body.case not in ("A", "B", "C") or body.assumptions != NativeCreditAssumptions():
            raise ProductError("NATIVE_MTM_MARKET_CASE", "Choisissez un arrêté de taux A, B ou C.", 422)
        market, market_cutoff = pilot_market(body.case)
        cutoff = body.cutoff or market_cutoff
        if cutoff.astimezone(_PARIS).date() != market.market_date:
            raise ProductError("NATIVE_MTM_CUTOFF", "L’arrêté doit correspondre au jour des courbes sélectionnées.", 422)
    else:
        family = "credit"
        if body.case not in _CREDIT_MARKET_CASES:
            raise ProductError("NATIVE_MTM_MARKET_CASE", "Choisissez un scénario de courbe de survie.", 422)
        if product.terms.instrument_type == "CDS" and body.assumptions.funding_bps:
            raise ProductError("NATIVE_MTM_CREDIT_FUNDING", "Le funding émetteur s’applique à la CLN.", 422)
        cutoff = body.cutoff or now
    cutoff = cutoff.astimezone(timezone.utc)
    if not datetime.fromisoformat(booking["cutoff"]) <= cutoff <= now:
        raise ProductError("NATIVE_MTM_CUTOFF", "L’arrêté doit être compris entre le booking et l’horloge de recette.", 422)

    ledger = read_exotic_ledger(session, deal_id, user, cutoff=cutoff)
    inputs = _FrozenMtm(
        deal_id=deal.id, contract_version=deal.contract_version, cutoff=cutoff, case=body.case,
        product=Product(product_id=product.product_id, revision=product.revision,
                        terms_version=product.terms_version, terms=product.terms,
                        native_schedule=schedule, intent={"nominal": product.intent.nominal, "side": product.intent.side}),
        booking=booking, facts=ledger.eligible, assumptions=body.assumptions, engine_fingerprint=_engine(family),
    )
    data = inputs.model_dump(mode="json")
    digest = json_transport_fingerprint(data)
    existing = session.exec(select(ValuationRun).where(
        ValuationRun.deal_id == deal.id, ValuationRun.run_type == RUN_TYPE, ValuationRun.context_hash == digest,
    )).first()
    if existing is not None:
        return _present(existing, *_read(existing))

    output = _calculate(inputs)
    result_data = output.model_dump(mode="json")
    result_digest = json_transport_fingerprint(result_data)
    run = ValuationRun(
        deal_id=deal.id, user_id=user.id, run_type=RUN_TYPE, contract_version=deal.contract_version,
        engine_version="native-template-deal-mtm-v1", engine_fingerprint=inputs.engine_fingerprint, n_paths=0,
        context_json=canonical_json(data), context_hash=digest, result_json=canonical_json(result_data),
        market_data_json=canonical_json(output.context.market.model_dump(mode="json")),
        data_versions_json=canonical_json({"fact_ids": [fact.id for fact in inputs.facts]}),
        diagnostics_json=canonical_json({"result_fingerprint": result_digest}),
    )
    session.add(run)
    session.flush()
    record_audit_event(session, action="NATIVE_TEMPLATE_MTM_ARCHIVED", object_type="DEAL", object_id=deal.id,
                       actor_user_id=user.id, result="SUCCESS",
                       after={"run_id": run.id, "context_fingerprint": digest, "result_fingerprint": result_digest})
    return _present(run, inputs, output)


def _load_run(session, deal_id, run_id, user):
    _scope(session, deal_id, user)
    run = session.get(ValuationRun, run_id)
    if run is None or (run.deal_id, run.run_type) != (deal_id, RUN_TYPE):
        raise ProductError("NATIVE_MTM_NOT_FOUND", "MtM natif introuvable.", 404)
    return run


def read_template_mtm(session, deal_id, run_id, user) -> NativeTemplateMtm:
    run = _load_run(session, deal_id, run_id, user)
    return _present(run, *_read(run))


def template_mtm_history(session, deal_id, user) -> tuple[NativeTemplateMtm, ...]:
    _scope(session, deal_id, user)
    records = session.exec(select(ValuationRun).where(ValuationRun.deal_id == deal_id, ValuationRun.run_type == RUN_TYPE)
                           .order_by(ValuationRun.id.desc()).limit(50))
    return tuple(_present(run, *_read(run)) for run in records)


def replay_template_mtm(session, deal_id, run_id, user) -> NativeTemplateReplay:
    run = _load_run(session, deal_id, run_id, user)
    inputs, archived = _read(run)
    value = _present(run, inputs, archived)
    if (not value.replay_compatible or json_transport_fingerprint(_calculate(inputs).model_dump(mode="json"))
            != json_transport_fingerprint(archived.model_dump(mode="json"))):
        raise ProductError("NATIVE_MTM_REPLAY_MISMATCH", "Le contexte ou le résultat diverge du MtM conservé.")
    return NativeTemplateReplay(valuation=value)
