"""Deterministic residual credit pricing from contractual flows and approved facts."""

from datetime import timedelta
from math import exp, fsum
from zoneinfo import ZoneInfo

from ..core.product.credit_default import CreditDefaultDiscount, prepare_credit_default, price_credit_default
from ..core.product.credit_facts import SyntheticDefaultFact, SyntheticRecoveryFact, SyntheticSettlementFact
from ..core.product.credit_pilot import CALIBRATION_RECOVERY, REFERENCE_ENTITY, SYNTHETIC_OIS
from ..core.product.credit_results import CreditContext, CreditFlow, CreditMeasure, analytic_value, metric, result_for
from ..core.product.models import CDSTerms, CLNTerms
from ..core.product.rates_market import PaymentConfirmation, RatesSource
from .native_template_lifecycle import template_event_states
from .product_repository import ProductError


_PARIS = ZoneInfo("Europe/Paris")


class _OfficialPayment(PaymentConfirmation):
    def eligible_at(self, cutoff):
        return self.eligible_lifecycle_at(cutoff)


def _known_cash(rows, fact_by_event, day, funding_bps, *, default: bool):
    # Coupons already earned are known claims, valued separately from the
    # contingent leg. The executed initial CDS settlement is known at booking.
    discount = SYNTHETIC_OIS + funding_bps / 10_000
    principal_earned = all(row.credit_observation_date <= day for row in rows if row.kind == "cashflow")
    flows = []
    for row in rows:
        eligible = row.kind == "initial_settlement" or (not default and row.kind == "cashflow" and (
            row.credit_observation_date <= day or row.state == "paid"
        )) or (not default and row.kind == "principal" and (principal_earned or row.state == "paid"))
        if not eligible or row.state == "cancelled" or row.expected_amount_eur is None:
            continue
        fact = fact_by_event.get(row.event_id)
        amount = row.paid_amount_eur if fact else row.expected_amount_eur
        pv = 0.0 if fact else amount * exp(-discount * max(0, (row.date - day).days) / 365)
        flows.append(CreditFlow(flow_id=row.flow_id, label=("Règlement initial signé" if row.kind == "initial_settlement"
                                                          else "Flux acquis"), state="paid" if fact else "due" if row.date <= day else "future",
                                payment_date=fact.observed_at.astimezone(_PARIS).date() if fact else row.date,
                                amount_eur=amount, pv_eur=pv))
    return tuple(flows)


def _default_context(product, day, cutoff, facts, funding_bps):
    by_kind = {item.fact.kind: item for item in facts if item.fact.kind.startswith("credit_")}
    notice = by_kind["credit_default"]
    recovery, settlement = (by_kind.get(key) for key in ("credit_recovery", "credit_settlement"))
    default_id = str(notice.id)

    def fields(row):
        # Map approved entries onto the unchanged contract of the deterministic
        # engine. The run separately retains their official identities and proof.
        return dict(default_id=default_id, fact_id=str(row.id), version=1,
                    effect_date=row.fact.effect_date, available_at=row.available_at, validated_at=row.validated_at)

    official = [SyntheticDefaultFact(**fields(notice))]
    if recovery:
        official.append(SyntheticRecoveryFact(**fields(recovery), recovery_fraction=recovery.fact.recovery_fraction))
    if settlement:
        official.append(SyntheticSettlementFact(**fields(settlement), default_version=1, recovery_version=1))
    lag = product.terms.default_settlement_lag_calendar_days if isinstance(product.terms, CLNTerms) else 0
    settlement_date = notice.fact.effect_date + timedelta(days=lag)
    if recovery:
        settlement_date = max(settlement_date, recovery.fact.effect_date)
    if settlement:
        settlement_date = settlement.fact.effect_date

    coupon_ids = {period.flow_id for leg in product.native_schedule.legs for period in leg.periods}
    payments = []
    for row in facts:
        flow_id = row.event_id.removesuffix(":payment")
        if row.fact.kind != "payment_confirmed" or flow_id not in coupon_ids:
            continue
        payments.append(_OfficialPayment(
            fact_id=str(row.id), version=1, schedule_fingerprint=product.native_schedule.fingerprint,
            flow_id=flow_id, effect_date=row.observed_at.astimezone(_PARIS).date(), amount_eur=row.fact.amount_eur,
            status="validated", available_at=row.available_at, validated_at=row.validated_at,
            source=RatesSource(kind="deal_lifecycle", provider="Registre du Deal", reference=row.source_reference),
        ))
    return prepare_credit_default(
        product, valuation_date=day, cutoff=cutoff, default_id=default_id, facts=official,
        settlement_date=settlement_date, reference_entity_id=product.terms.reference_entity_id,
        discount=CreditDefaultDiscount(ois_rate=SYNTHETIC_OIS, cln_funding_bps=funding_bps),
        prior_payments=payments,
    )


def _after_default(product, case, cutoff, facts, cash, market, funding_bps):
    frozen = _default_context(product, cutoff.astimezone(_PARIS).date(), cutoff, facts, funding_bps)
    result = price_credit_default(product, frozen)
    labels = {"protection": "Protection constatée", "accrued_premium": "Prime courue au défaut",
              "recovery_redemption": "Remboursement au recouvrement", "earned_coupon": "Coupon acquis",
              "default_settlement": "Règlement du défaut"}
    claims = result.earned_coupon_flows + ((result.settlement_flow,) if result.settlement_flow else ())
    flows = (*cash, *(CreditFlow(flow_id=item.flow_id, label=labels[item.kind], state=item.state,
                                 payment_date=item.paid_date or item.scheduled_date, amount_eur=item.amount_eur,
                                 pv_eur=item.pv_eur) for item in claims))
    extra_pv = fsum(item.pv_eur for item in cash)
    economic = None if result.economic_pv_eur is None else result.economic_pv_eur + extra_pv
    market.update(default_context=frozen.model_dump(mode="json"), final_recovery_fraction=result.recovery_fraction,
                  default_fact_source="deal_lifecycle")
    if result.settlement_flow is not None:
        market["settlement_flow"] = result.settlement_flow.model_dump(mode="json")
    metrics = (metric("net_due", "Règlement net dû", result.net_due_eur),
               metric("claim_pv", "PV du règlement dû", result.claim_pv_eur),
               metric("dirty_pv", "PV dirty", economic),
               metric("cash_on_value_date", "Cash confirmé à l’arrêté", result.cash_on_value_date_eur),
               metric("final_recovery", "Recouvrement final constaté", result.recovery_fraction, "fraction"))
    valued = result_for(product, case, cutoff, state=result.state, metrics=metrics, flows=flows,
                        measure=CreditMeasure(kind="credit_pv", unit="EUR", value=economic),
                        events=tuple(row.model_dump(mode="json") for row in facts if row.fact.kind.startswith("credit_")))
    return valued.model_copy(update={"mode": "default_case"}), economic


def price_booked_credit(product, booking, case, cutoff, facts, *, recovery, funding_bps):
    # The desk has only the synthetic survival curves for these reference
    # entities. Never relabel that market as an observed credit curve.
    if product.terms.reference_entity_id != REFERENCE_ENTITY:
        raise ProductError("NATIVE_MTM_CREDIT_MARKET", "Aucun marché de crédit compatible avec cette entité de référence.", 422)
    execution = product.terms
    if not isinstance(execution, (CDSTerms, CLNTerms)):
        raise ProductError("NATIVE_MTM_CREDIT_TERMS", "Un CDS ou une CLN native est requis.", 422)
    day = cutoff.astimezone(_PARIS).date()
    default = any(row.fact.kind == "credit_default" for row in facts)
    events = template_event_states(product, booking, facts, cutoff)
    cash = _known_cash(events, {row.event_id: row for row in facts}, day, funding_bps, default=default)
    pricing_recovery = CALIBRATION_RECOVERY if recovery is None else recovery
    market = {"provenance": {"kind": "synthetic", "reference": case},
              "reference_entity_id": execution.reference_entity_id, "ois_rate": SYNTHETIC_OIS,
              "funding_bps": funding_bps, "pricing_recovery_fraction": pricing_recovery}
    if default:
        result, economic = _after_default(product, case, cutoff, facts, cash, market, funding_bps)
    elif any(row.kind == "cashflow" and row.credit_observation_date > day for row in events):
        result, live_market = analytic_value(product, case, cutoff, recovery=pricing_recovery,
                                             funding_bps=funding_bps, booked=True)
        market.update(live_market)
        base = next(item.value for item in result.metrics if item.key == "dirty_pv")
        detached = fsum(item.pv_eur for item in cash)
        economic = base + detached
        metrics = tuple(item if item.key != "dirty_pv" else item.model_copy(update={"value": economic})
                        for item in result.metrics)
        measure = result.measure if result.measure.unit != "EUR" else result.measure.model_copy(update={"value": economic})
        result = result.model_copy(update={"metrics": (*metrics, metric("detached_pv", "PV des flux acquis", detached)),
                                           "flows": (*result.flows, *cash), "measure": measure})
    else:
        economic = fsum(item.pv_eur for item in cash)
        state = "settlement_pending" if any(item.state != "paid" for item in cash) else "settled"
        result = result_for(product, case, cutoff, state=state, flows=cash,
                            metrics=(metric("dirty_pv", "PV dirty", economic),),
                            measure=CreditMeasure(kind="credit_pv", unit="EUR", value=economic))
    return result, CreditContext.seal(product, valuation_date=day, cutoff=cutoff, market=market), economic
