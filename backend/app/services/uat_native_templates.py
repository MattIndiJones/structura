"""Use the native template Pricers and booking workflow for Admin UAT lots."""

import random
from dataclasses import dataclass
from datetime import date
from types import SimpleNamespace

from fastapi import HTTPException
from sqlmodel import Session, select

from ..core.ccr.service import enforce_otc_documentation, records
from ..core.instance_signing import receipt_signing_secret
from ..core.product.credit_pilot import benchmark_terms, case_cutoff
from ..core.product.models import CDSTerms, CLNTerms, FRNTerms, IRSTerms, Product, TradeIntent
from ..core.product.rates_pilot import pilot_cases, pilot_terms
from ..db.models import Counterparty, Deal, UatGenerationBatch, User
from ..runtime import business_today
from .exotic_product_booking import ExoticBookingRequest
from .native_calculation_archive import (
    CREDIT_CALCULATION_KIND, RATES_CALCULATION_KIND, stage_native_calculation,
)
from .native_credit_calculation import CreditPriceRequest, price_native_credit
from .native_rates_calculation import RatesPriceRequest, price_native_rates
from .native_template_booking import (
    native_booking_capability, stage_template_booking, template_booking_preview,
)
from .product_repository import stage_new_product

NATIVE_UAT_PRODUCTS = {
    "FRN": "FRN Euribor 3M",
    "IRS": "IRS fixe contre Euribor 3M",
    "CDS": "CDS single-name",
    "CLN": "CLN à coupon fixe",
}
NATIVE_UAT_MODE = "NATIVE_BOOKED"
_CREDIT_CASE = "INITIAL-DATED"
_RATES_CASE = "A"
_OTC = {"IRS", "CDS"}


@dataclass(frozen=True)
class NativeUatSpec:
    index: int
    name: str
    terms: FRNTerms | IRSTerms | CDSTerms | CLNTerms
    nominal: float
    trade_date: date
    counterparty_id: int
    counterparty_name: str
    netting_set_id: int | None
    documentation_reference: str

    def sample(self) -> dict:
        return {
            "name": self.name,
            "product_type": self.terms.instrument_type,
            "transaction_format": "OTC" if self.netting_set_id else "NOTE",
            "counterparty": self.counterparty_name,
            "netting_set_id": self.netting_set_id,
            "underlyings": ["Euribor 3M"] if isinstance(self.terms, (FRNTerms, IRSTerms))
            else ["Entité de référence synthétique"],
            "nominal": self.nominal,
            "currency": self.terms.currency,
            "trade_date": self.trade_date.isoformat(),
            "strike_date": self.terms.effective_date.isoformat(),
            "maturity_date": self.terms.maturity_date.isoformat(),
            "fixing_policy": "FOUR_EYES",
        }


def _otc_assignment(session: Session, user: User, family: str, trade: date, counterparties):
    if user.entity_id is not None:
        for counterparty in counterparties:
            config = records(session, user, counterparty.id)
            agreements = {row["id"]: row["data"] for row in config["agreements"]}
            for row in sorted(config["netting-sets"], key=lambda item: item["id"]):
                agreement = agreements.get(row["data"]["master_agreement_id"], {})
                reference = agreement.get("agreement_id")
                if not reference:
                    continue
                legal = SimpleNamespace(
                    transaction_format="OTC", instrument_family=family,
                    ccr_netting_set_id=row["id"], documentation_reference=reference,
                    counterparty_id=counterparty.id, devise="EUR", product_type=family,
                )
                try:
                    enforce_otc_documentation(session, user, legal, trade)
                    enforce_otc_documentation(session, user, legal, business_today())
                except HTTPException as exc:
                    if exc.status_code != 422:
                        raise
                    continue
                return counterparty, row["id"], reference
    raise HTTPException(
        422, f"{family} : aucun netting set EUR avec accord OTC documenté "
             f"et effectif au {trade:%d/%m/%Y} ainsi qu’à la date du jour.")


def build_native_specs(session: Session, target: User, families: list[str], *,
                       count: int, seed: int, nominal_min: float, nominal_max: float) -> list[NativeUatSpec]:
    capability = native_booking_capability(session, target)
    if not capability["supported"]:
        raise HTTPException(422, " ".join(capability["diagnostics"]))
    counterparties = list(session.exec(
        select(Counterparty).where(Counterparty.active == True).order_by(Counterparty.id)
    ).all())
    if not counterparties:
        raise HTTPException(422, "Aucune contrepartie active n'est disponible.")

    families = list(dict.fromkeys(families))
    rates = {terms.instrument_type: terms for terms in pilot_terms()}
    rates_trade = next(case["valuation_date"] for case in pilot_cases() if case["id"] == _RATES_CASE)
    rng = random.Random(seed)
    specs = []
    assignments = {}
    for index in range(1, count + 1):
        family = families[(index - 1) % len(families)]
        if family in rates:
            terms, trade = rates[family], rates_trade
        else:
            terms, trade = benchmark_terms(family, _CREDIT_CASE), case_cutoff(_CREDIT_CASE).date()
        if family in _OTC:
            if family not in assignments:
                assignments[family] = _otc_assignment(session, target, family, trade, counterparties)
            counterparty, netting_set_id, documentation = assignments[family]
        else:
            counterparty = counterparties[(index - 1) % len(counterparties)]
            netting_set_id, documentation = None, "Note fictive — recette UAT"
        specs.append(NativeUatSpec(
            index, f"UAT {index:03d} — {NATIVE_UAT_PRODUCTS[family]}", terms,
            rng.uniform(nominal_min, nominal_max), trade,
            counterparty.id, counterparty.name, netting_set_id, documentation,
        ))
    return specs


def _price(spec: NativeUatSpec, target: User, session: Session, product: Product):
    if product.product_id is None:
        fields = {"terms": product.terms, "intent": product.intent}
    else:
        fields = {"product_id": product.product_id, "expected_revision": product.revision,
                  "expected_terms_version": product.terms_version}
    if isinstance(spec.terms, (FRNTerms, IRSTerms)):
        request = RatesPriceRequest(case=_RATES_CASE, **fields)
        price, kind = price_native_rates, RATES_CALCULATION_KIND
        errors, error_code = (ValueError,), "RATES_INPUT_INVALID"
    else:
        request = CreditPriceRequest(case=_CREDIT_CASE, **fields)
        price, kind = price_native_credit, CREDIT_CALCULATION_KIND
        errors, error_code = (ValueError, ArithmeticError), "CREDIT_INPUT_INVALID"
    try:
        return price(request, target, session, secret_for_receipt=receipt_signing_secret), kind
    except errors as exc:
        raise HTTPException(status_code=getattr(exc, "status", 422),
                            detail={"code": getattr(exc, "code", error_code), "message": str(exc)}) from exc


def _draft(spec: NativeUatSpec, name: str) -> Product:
    return Product(name=name, terms=spec.terms, data_origin="uat", listed=False,
                   intent=TradeIntent(nominal=spec.nominal, product_type=spec.terms.instrument_type))


def check_native_pricing(specs: list[NativeUatSpec], target: User, session: Session) -> None:
    for spec in specs:
        _price(spec, target, session, _draft(spec, spec.name))


def stage_native_uat_deal(spec: NativeUatSpec, target: User, batch: UatGenerationBatch,
                          session: Session) -> tuple[Product, Deal]:
    product = stage_new_product(
        session, _draft(spec, f"{spec.name} [{batch.batch_key}]"), user=target,
        uat_batch_id=batch.id, action="PRODUCT_CREATED_INTERNAL",
        reason="Création du Product natif de recette avant booking direct.",
    )
    price, kind = _price(spec, target, session, product)
    product, calculation_id = stage_native_calculation(
        session, product, target, price.receipt, kind=kind, reason="Conservation du prix natif UAT.")
    secret = receipt_signing_secret()
    preview = template_booking_preview(session, target, product, calculation_id, secret=secret)
    if not preview.supported:
        raise HTTPException(422, " ".join(preview.diagnostics))
    # CDS execution is the signed upfront cash, distinct from the economic PV.
    # A fictitious zero-upfront trade keeps both measures explicit in Booking.
    execution_price = 0.0 if isinstance(spec.terms, CDSTerms) else preview.fair_value_eur
    return stage_template_booking(
        session, target, product.product_id,
        ExoticBookingRequest(
            calculation_id=calculation_id, expected_revision=product.revision,
            expected_terms_version=product.terms_version,
            command_key=f"uat-native-book-{batch.batch_key}-{spec.index}",
            counterparty_id=spec.counterparty_id, execution_price_eur=execution_price,
            trade_date=preview.trade_date, value_date=preview.value_date,
            ccr_netting_set_id=spec.netting_set_id, documentation_reference=spec.documentation_reference,
        ),
        secret=secret, uat_reference_prefix=f"UAT-DEAL-{batch.batch_key}-{spec.terms.instrument_type}-",
    )
