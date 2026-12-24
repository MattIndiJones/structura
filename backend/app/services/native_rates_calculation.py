"""Shared deterministic FRN/IRS pricing before a result is retained."""
from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from sqlmodel import Session

from ..core.product.models import FRNTerms, IRSTerms, Product, TradeIntent, product_terms_schema
from ..core.product.native_market import NativeValuationContext, prepare_native_context
from ..core.product.native_schedule import native_draft_diagnostics, resolve_native_schedule
from ..core.product.rates_pilot import RatesCase, pilot_market, pilot_payment
from ..core.product.rates_pricing import RatesPriceResult, price_rates
from ..db.models import User
from .native_context_repository import load_native_context
from .native_valuation_explain import native_explain_engine_fingerprint
from .product_receipts import signed_rates_receipt
from .product_repository import ProductError, load_product, owned_record


def _check_terms_schema(terms):
    if not isinstance(terms, (FRNTerms, IRSTerms)) and product_terms_schema(terms) != 2:
        raise ValueError("Le Pricer de taux exige des termes de schéma 2.")
    return terms


RatesTerms = Annotated[
    FRNTerms | IRSTerms, Field(discriminator="instrument_type"), BeforeValidator(_check_terms_schema),
]


class RatesPriceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case: RatesCase | None = None
    context_id: int | None = Field(default=None, ge=1)
    terms: RatesTerms | None = None
    intent: TradeIntent | None = None
    product_id: int | None = Field(default=None, ge=1)
    expected_revision: int | None = Field(default=None, ge=1)
    expected_terms_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_target(self):
        if (self.case is None) == (self.context_id is None):
            raise ValueError("Choisissez un arrêté de recette ou un contexte archivé.")
        if self.product_id is None:
            if self.terms is None or self.intent is None or self.context_id is not None or any(
                value is not None for value in (self.expected_revision, self.expected_terms_version)
            ):
                raise ValueError("Un brouillon requiert les termes, le nominal et un arrêté de recette.")
        elif self.terms is not None or self.intent is not None or any(
            value is None for value in (self.expected_revision, self.expected_terms_version)
        ):
            raise ValueError("Un Product conservé requiert sa révision et sa version de termes attendues.")
        return self


class RatesPriceResponse(BaseModel):
    result: RatesPriceResult
    context: NativeValuationContext
    script: dict | None = None
    warnings: tuple[str, ...] = ()
    receipt: dict


def require_rates_product(product: Product):
    if not isinstance(product.terms, (FRNTerms, IRSTerms)):
        raise ProductError("PRODUCT_TERMS_UNSUPPORTED", "La valorisation de taux concerne le FRN et l’IRS.")


def _resolve_product(body: RatesPriceRequest, session: Session, user: User) -> Product:
    if body.product_id is not None:
        owned_record(session, body.product_id, user)
        product = load_product(session, body.product_id, allow_native=True)
        if (product.revision, product.terms_version) != (body.expected_revision, body.expected_terms_version):
            raise ProductError("PRODUCT_REVISION_STALE", "Le dossier a changé. Rechargez le produit.")
        require_rates_product(product)
        if product.execution is not None:
            raise ProductError("NATIVE_DEAL_MTM_REQUIRED", "Valorisez ce Deal depuis son registre officiel.")
    else:
        product = Product(terms=body.terms, intent=body.intent)
    diagnostics = native_draft_diagnostics(product)
    if diagnostics:
        raise ProductError("PRODUCT_DRAFT_INCOMPLETE", " ".join(diagnostics), 422)
    if product.product_id is None:
        product = product.model_copy(update={"native_schedule": resolve_native_schedule(product.terms).schedule})
    return product


def describe_rates_payoff(product: Product):
    if product.terms.payoff_mode == "native":
        return None, False, None
    from ..core.product.rates_payscript import rates_payoff

    payoff, equivalent, metadata = rates_payoff(product)
    return payoff, equivalent, metadata.model_dump(mode="json")


def _synthetic_context(product: Product, case: RatesCase, equivalent: bool) -> NativeValuationContext:
    market, cutoff = pilot_market(case)
    if case == "C" and (payment := pilot_payment(product, equivalent_payoff=equivalent)) is not None:
        market = market.model_copy(update={"payments": (payment,)})
    return prepare_native_context(product, valuation_date=market.market_date, cutoff=cutoff, market=market, allow_draft=True)


def price_native_rates(body: RatesPriceRequest, current: User, session: Session, *,
                       secret_for_receipt: Callable[[], str]) -> RatesPriceResponse:
    product = _resolve_product(body, session, current)
    payoff, equivalent, script = describe_rates_payoff(product)
    context = (load_native_context(session, product.product_id, body.context_id, user=current)
               if body.context_id is not None else _synthetic_context(product, body.case, equivalent))
    if (context.nominal, context.side) != (product.intent.nominal, product.intent.side):
        raise ProductError("RATES_CONTEXT_STALE", "Le contexte porte un autre nominal ou sens. Préparez un nouvel arrêté.")
    result = price_rates(product, context, payoff=payoff, equivalent_payoff=equivalent)
    warnings = ()
    if body.case == "C" and any(flow.state == "due_open" for flow in result.flows):
        warnings = ("Le règlement du témoin C ne couvre pas ce flux. Il reste dû jusqu’à confirmation.",)
    receipt = signed_rates_receipt({
        "user_id": current.id, "product_reference": product.reference,
        "input_revision": product.revision, "context_id": body.context_id, "case": body.case,
        "terms": product.terms.model_dump(mode="json"), "schedule": product.native_schedule.model_dump(mode="json"),
        "context": context.model_dump(mode="json"), "script": script, "warnings": warnings,
        "calculation_identity": {"engine_version": result.engine_version,
                                 "engine_fingerprint": native_explain_engine_fingerprint("rates")},
        "result": result.model_dump(mode="json"),
    }, secret=secret_for_receipt())
    return RatesPriceResponse(result=result, context=context, script=script, warnings=warnings, receipt=receipt)
