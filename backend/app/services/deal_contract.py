"""Shared reference and frozen contract fields for booked deals."""
import json

from sqlmodel import Session

from ..core.references import next_reference
from ..db.models import Deal
from ..runtime import business_today


def next_deal_reference(entity_name: str | None, session: Session) -> str:
    prefix = ((entity_name or "DEAL")[:4].upper().replace(" ", "").ljust(4, "X"))
    return next_reference(session, Deal, f"{prefix}-{business_today().strftime('%Y%m%d')}-")


def contract_snapshot(deal: Deal) -> dict:
    """Contractual fields only; valuation state is deliberately excluded."""
    return {
        "deal_id": deal.id,
        "reference": deal.reference,
        "product_id": deal.product_id,
        "product_terms_version": deal.product_terms_version,
        "contract_version": deal.contract_version,
        "sens": deal.sens,
        "contrepartie": deal.contrepartie,
        "counterparty_id": deal.counterparty_id,
        "legal_identity_exception": json.loads(deal.legal_identity_exception_json) if deal.legal_identity_exception_json else None,
        "ccr_netting_set_id": deal.ccr_netting_set_id,
        "devise": deal.devise,
        "nominal": deal.nominal,
        "fair_value": deal.fair_value,
        "price_traded": deal.price_traded,
        "product_type": deal.product_type,
        "fixing_policy": deal.fixing_policy,
        "trade_date": deal.trade_date,
        "strike_date": deal.strike_date,
        "value_date": deal.value_date,
        "maturity_date": deal.maturity_date,
        "payment_date": deal.payment_date,
        "T": deal.T,
        "underlyings": json.loads(deal.underlyings_json or "[]"),
        "script_snapshot": deal.script_snapshot,
        "market_snapshot": json.loads(deal.market_snapshot_json or "{}"),
        # L'échéancier contractuel figé au booking. Vide — donc `None` ici —
        # sur un deal antérieur à ce champ : l'écran doit le dire plutôt que
        # d'en afficher un reconstruit, qui pourrait différer du term sheet.
        "schedule": json.loads(deal.schedule_json or "{}") or None,
        "status": deal.status,
        "commercial_attribution_initial": (
            json.loads(deal.client_provenance_json)
            if deal.client_provenance_json else None),
        "commercial_attribution_current": (
            json.loads(deal.client_attribution_json)
            if deal.client_attribution_json else None),
        "client_id": deal.client_id,
        "mandate_id": deal.mandate_id,
        "opportunity_id": deal.opportunity_id,
        "primary_affiliation_id": deal.primary_affiliation_id,
        "transaction_format": deal.transaction_format,
        "instrument_family": deal.instrument_family,
        "payoff_family": deal.payoff_family,
        "payoff_description": deal.payoff_description,
        "documentation_reference": deal.documentation_reference,
    }
