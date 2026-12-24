"""Credit Product pricing, quote evidence and signed calculation retention."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from .auth import get_current_pricer, receipt_signing_secret
from ..core.product.credit_pilot import credit_catalogue
from ..core.product.credit_results import CreditContext
from ..core.product.models import Product
from ..core.valuation_context import json_transport_fingerprint
from ..db.database import get_session
from ..db.models import User
from ..services.native_calculation_archive import (
    CREDIT_CALCULATION_KIND, read_native_calculation, stage_native_calculation,
)
from ..services.native_credit_calculation import (
    CreditPriceRequest, CreditPriceResponse, price_native_credit, require_credit_terms,
)
from ..services.native_template_booking import native_booking_capability
from ..services.native_context_repository import load_native_context
from ..services.native_write_policy import native_writes_enabled
from ..services.product_receipts import verify_credit_receipt
from ..services.product_repository import ProductError, load_product, owned_record, previous_command, stage_command


router = APIRouter(prefix="/api/products", tags=["credit-pricer"])
PricerUser = Annotated[User, Depends(get_current_pricer)]
ProductSession = Annotated[Session, Depends(get_session)]


class CreditArchiveResponse(CreditPriceResponse):
    calculation_id: int


class CreditRetentionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_key: str = Field(min_length=8, max_length=100)
    expected_revision: int = Field(ge=1)
    receipt: dict


class CreditRetentionResponse(BaseModel):
    calculation_id: int
    product: Product


def _fail(exc: Exception, code: str = "CREDIT_INPUT_INVALID"):
    raise HTTPException(status_code=getattr(exc, "status", 422),
                        detail={"code": getattr(exc, "code", code), "message": str(exc)}) from exc


@router.get("/credit/pilots")
def list_credit_pilots(current: PricerUser, session: ProductSession):
    return {"can_retain": native_writes_enabled(current, session), "products": credit_catalogue(),
            "booking": native_booking_capability(session, current)}


@router.post("/credit/price")
def calculate_credit(body: CreditPriceRequest, current: PricerUser, session: ProductSession) -> CreditPriceResponse:
    try:
        return price_native_credit(body, current, session, secret_for_receipt=receipt_signing_secret)
    except (ValueError, ArithmeticError) as exc:
        _fail(exc)


def _require_retention(session: Session, current: User):
    if not native_writes_enabled(current, session):
        raise ProductError("NATIVE_PRODUCT_WRITES_CLOSED", "La conservation du crédit est fermée dans cette installation.", 403)


@router.post("/{product_id}/credit/calculations", status_code=201)
def retain_credit_calculation(product_id: int, body: CreditRetentionRequest,
                              current: PricerUser, session: ProductSession) -> CreditRetentionResponse:
    try:
        _require_retention(session, current)
        owned_record(session, product_id, current, right="prepare")
        payload = {"operation": "retain_credit_calculation", "product_id": product_id,
                   "expected_revision": body.expected_revision, "receipt_fingerprint": json_transport_fingerprint(body.receipt)}
        previous = previous_command(session, current, body.command_key, payload, allow_native=True)
        _require_retention(session, current)
        if previous is not None:
            session.rollback()
            return CreditRetentionResponse(calculation_id=previous.calculations[-1].id, product=previous)
        verified = verify_credit_receipt(body.receipt, secret=receipt_signing_secret())
        product = load_product(session, product_id, allow_native=True)
        require_credit_terms(product)
        if product.revision != body.expected_revision:
            raise ProductError("PRODUCT_REVISION_STALE", "Le dossier a changé. Rechargez le produit.")
        context = CreditContext.model_validate(verified["context"])
        refs = (context.product_id, context.terms_version, context.terms_fingerprint, context.schedule_fingerprint,
                context.nominal, context.side, verified["product_reference"], verified["input_revision"], verified["user_id"])
        schedule = product.native_schedule
        if schedule is None or refs != (product_id, product.terms_version, product.terms_fingerprint, schedule.fingerprint,
                                         product.intent.nominal, product.intent.side, product.reference, product.revision, current.id):
            raise ProductError("CREDIT_RECEIPT_MISMATCH", "Le reçu ne correspond plus au dossier et à sa position.")
        if verified["context_id"] is not None:
            prepared = load_native_context(session, product_id, verified["context_id"], user=current)
            if prepared.fingerprint != context.market.to_dict()["prepared_context_fingerprint"]:
                raise ProductError("CREDIT_RECEIPT_MISMATCH", "Le contexte archivé ne correspond pas au reçu.")
        saved, calculation_id = stage_native_calculation(session, product, current, body.receipt, kind=CREDIT_CALCULATION_KIND,
                                                         reason="Conservation du calcul de crédit.")
        stage_command(session, current, body.command_key, payload, saved)
        session.commit()
        return CreditRetentionResponse(calculation_id=calculation_id, product=saved)
    except ValueError as exc:
        session.rollback()
        _fail(exc, "CREDIT_RECEIPT_INVALID")
    except Exception:
        session.rollback()
        raise


@router.get("/{product_id}/credit/calculations/{calculation_id}")
def reopen_credit_calculation(product_id: int, calculation_id: int, current: PricerUser,
                              session: ProductSession) -> CreditArchiveResponse:
    try:
        receipt = read_native_calculation(session, product_id, calculation_id, current, kind=CREDIT_CALCULATION_KIND)
        return CreditArchiveResponse(calculation_id=calculation_id, result=receipt["result"], context=receipt["context"],
                                     receipt=receipt, warnings=receipt["warnings"])
    except ValueError as exc:
        _fail(exc, "CREDIT_ARCHIVE_INVALID")
