"""Phase 0/1 safety controls for RFQ -> booking -> lifecycle.

These tests deliberately exercise domain functions directly.  The invariant
must hold without relying on a Vue form or HTTP client behaviour.
"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import SQLModel, Session, create_engine, select

from backend.app.api import deals as deals_api, rfq as rfq_api
from backend.app.api.deals import auto_fixings
from backend.app.core.rfq_controls import booking_gate_failures, pricing_input_hash
from backend.app.core.product.inputs import terms_from_input
from backend.app.core.workflow import (
    DataCategory, FixingPolicy, FixingStatus, LifecycleStatus,
)
from backend.app.db.models import (
    Alert, AuditEvent, Deal, DealEvent, LifecycleProposal, OfficialFixingVersion,
    RfqQuote, RfqRequest, TradeAmendmentRequest,
)
from backend.app.db import database as database_api
from backend.app.services.product_repository import stage_internal_product
from backend.tests.deals_patch import patch_deals
from backend.tests.integrity_fixtures import ensure_users


USER = SimpleNamespace(id=1, entity_id=7, role="user")
OPS_MAKER = SimpleNamespace(id=2, entity_id=7, role="ops_maker")
CHECKER = SimpleNamespace(id=3, entity_id=7, role="checker")
OTHER_CHECKER = SimpleNamespace(id=4, entity_id=8, role="checker")


def _session() -> Session:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    # The actors the fixtures book for exist, as they do in production.
    ensure_users(session, USER, OPS_MAKER, CHECKER, OTHER_CHECKER)
    session.commit()
    return session


def _params() -> dict:
    today = date.today().isoformat()
    return {
        "underlyings": [{"name": "UL1", "ticker": "TK1", "ccy": "EUR"}],
        "user_params": {}, "constats": {}, "notional": 1_000_000.0,
        "currency": "EUR", "strike_date": today, "value_date": today,
        "payment_date": (date.today() + timedelta(days=370)).isoformat(),
        "T": 1.0, "model": "constant", "r": 0.03,
    }


def _executable_pair() -> tuple[RfqRequest, RfqQuote]:
    params = _params()
    script = "AT MATURITY\n  PAY 1"
    rfq = RfqRequest(
        id=1, reference="RFQ-SAFE-001", user_id=1, kind="to_trade",
        script_snapshot=script, params_json=json.dumps(params), status="retenue",
        selected_quote_id=1, model_price=99.0, model_price_at=datetime.utcnow(),
        model_input_hash=pricing_input_hash(script, params),
    )
    quote = RfqQuote(
        id=1, rfq_id=1, provider="Bank", price=99.1, status="recu",
        firmness="FIRM", quoted_at=datetime.utcnow(),
        valid_until=datetime.utcnow() + timedelta(minutes=30),
    )
    return rfq, quote


def _failure_codes(rfq, quote, expected="Bank", requested="Bank") -> set[str]:
    return {failure.code for failure in booking_gate_failures(
        rfq, quote, expected_counterparty=expected,
        requested_counterparty=requested, now=datetime.utcnow())}


@pytest.mark.parametrize("mutation, expected", [
    (lambda r, q: setattr(r, "kind", "indicatif"), "RFQ_NOT_EXECUTABLE"),
    (lambda r, q: setattr(r, "status", "quote"), "RFQ_STATUS_INVALID"),
    (lambda r, q: setattr(q, "price", None), "QUOTE_PRICE_MISSING"),
    (lambda r, q: setattr(q, "status", "decline"), "QUOTE_STATUS_INVALID"),
    (lambda r, q: setattr(q, "valid_until", None), "QUOTE_VALIDITY_UNKNOWN"),
    (lambda r, q: setattr(q, "valid_until", datetime.utcnow() - timedelta(seconds=1)), "QUOTE_EXPIRED"),
    (lambda r, q: setattr(r, "model_price", None), "MODEL_PRICE_MISSING"),
    (lambda r, q: setattr(r, "model_price_at", None), "MODEL_PRICE_TIMESTAMP_MISSING"),
    (lambda r, q: setattr(r, "model_price_at", datetime.utcnow() - timedelta(hours=2)), "MODEL_PRICE_STALE"),
    (lambda r, q: setattr(r, "model_input_hash", None), "MODEL_INPUT_HASH_MISSING"),
    (lambda r, q: setattr(r, "model_input_hash", "changed"), "MODEL_INPUTS_CHANGED"),
])
def test_booking_gate_rejects_independent_failures(mutation, expected):
    rfq, quote = _executable_pair()
    mutation(rfq, quote)
    assert expected in _failure_codes(rfq, quote)


# ── Fermeté : « à qualifier » n'est pas « indicatif » (29/08/2026) ────
#
# Décider de booker EST l'affirmation que le prix engage la contrepartie. Le
# portillon exigeait en plus une case cochée, ce qui n'ajoutait rien et
# bloquait systématiquement les last looks : l'enfant naît UNKNOWN, exprès,
# parce qu'un re-prix ne peut pas hériter de la fermeté du prix qu'il remplace.
#
# Aucune étiquette ne bloque plus, INDICATIVE compris : c'est la piste d'audit
# qui porte l'information, pas un portillon.

def test_un_last_look_frais_passe_le_portillon():
    # Le cas réel : on retient le last look, dont la fermeté n'a pas été
    # requalifiée. C'est celui qui refusait de booker.
    rfq, quote = _executable_pair()
    quote.parent_quote_id = 99
    quote.firmness = "UNKNOWN"
    assert _failure_codes(rfq, quote) == set()


@pytest.mark.parametrize("fermete", ["UNKNOWN", "INDICATIVE"])
def test_aucune_etiquette_de_fermete_ne_bloque_le_booking(fermete):
    # Retenir une cotation puis décider de la booker EST l'affirmation qu'elle
    # engage la contrepartie. Le portillon exigeait en plus une étiquette, ce
    # qui bloquait le booking de la solution retenue sur un mot.
    #
    # Ce que le champ devient : le booking qualifie, et la provenance garde ce
    # qu'il valait avant (voir test_rfq.py). L'information n'est pas perdue,
    # elle a juste cessé d'arrêter le desk.
    rfq, quote = _executable_pair()
    quote.firmness = fermete
    assert _failure_codes(rfq, quote) == set()


def test_booking_gate_rejects_no_selected_quote():
    rfq, _ = _executable_pair()
    assert "QUOTE_NOT_SELECTED" in _failure_codes(rfq, None)


def test_booking_gate_rejects_unmapped_provider():
    rfq, quote = _executable_pair()
    assert "PROVIDER_COUNTERPARTY_UNMAPPED" in _failure_codes(
        rfq, quote, expected=None)


def test_booking_gate_rejects_counterparty_mismatch():
    rfq, quote = _executable_pair()
    assert "COUNTERPARTY_MISMATCH" in _failure_codes(
        rfq, quote, expected="Bank", requested="Other")


@pytest.mark.parametrize("field, value, expected", [
    ("notional", 0, "NOTIONAL_INVALID"),
    ("currency", "EU", "CURRENCY_INVALID"),
    ("underlyings", [], "UNDERLYINGS_MISSING"),
    ("strike_date", "", "STRIKE_DATE_INVALID"),
    ("T", 0, "TENOR_INVALID"),
])
def test_booking_gate_rejects_incomplete_terms(field, value, expected):
    rfq, quote = _executable_pair()
    params = json.loads(rfq.params_json)
    params[field] = value
    rfq.params_json = json.dumps(params)
    rfq.model_input_hash = pricing_input_hash(rfq.script_snapshot, params)
    assert expected in _failure_codes(rfq, quote)


def test_booking_gate_accepts_complete_firm_fresh_request():
    rfq, quote = _executable_pair()
    assert _failure_codes(rfq, quote) == set()


def test_expired_selected_quote_is_visible_in_business_status():
    rfq, quote = _executable_pair()
    quote.valid_until = datetime.utcnow() - timedelta(seconds=1)
    assert rfq_api._rfq_row(rfq, [quote])["business_status"] == "EXPIRED"


def _deal(session: Session) -> Deal:
    today = date.today()
    from backend.app.core.fixing_finality import session_calendar
    cal = session_calendar("XPAR", today.year)
    maturity_day = today - timedelta(days=1)
    while not cal.is_session(maturity_day.isoformat()):
        maturity_day -= timedelta(days=1)
    strike_day = maturity_day - timedelta(days=1)
    while not cal.is_session(strike_day.isoformat()):
        strike_day -= timedelta(days=1)
    strike = strike_day.isoformat()
    maturity = maturity_day.isoformat()
    tenor = (maturity_day-strike_day).days / 365.25
    product = stage_internal_product(
        session,
        user=USER,
        name="Produit lifecycle test",
        terms=terms_from_input({
            "script": "AT MATURITY\n  PAY 1",
            "underlyings": [{"name": "UL1", "ticker": "TK1", "ccy": "EUR"}],
            "user_params": {}, "constats": {}, "T": tenor,
            "strike_date": strike, "value_date": strike,
            "maturity_date": maturity, "settlement_ccy": "EUR",
        }),
        reason="Fixture Product canonique pour le lifecycle.",
    )
    deal = Deal(
        reference="DEAL-SAFE-001", entity_id=7, user_id=1,
        product_id=product.product_id,
        product_terms_version=product.terms_version,
        script_snapshot="AT MATURITY\n  PAY 1",
        sens="vente", contrepartie="Bank", devise="EUR", nominal=1_000_000,
        fair_value=99.0, price_traded=99.1, trade_date=today.isoformat(),
        strike_date=strike, value_date=strike,
        maturity_date=maturity, T=tenor,
        underlyings_json=json.dumps([{"name": "UL1", "ticker": "TK1", "ccy": "EUR"}]),
        market_snapshot_json=json.dumps({"r": 3.0, "user_params": {}, "constats": {}}),
        fixing_policy=FixingPolicy.FOUR_EYES.value,
        status="actif",
    )
    session.add(deal)
    session.flush()
    for idx, (event_date, t_years, label) in enumerate([
        (deal.strike_date, 0.0, "Strike"), (deal.maturity_date, deal.T, "Maturité")]):
        session.add(DealEvent(
            deal_id=deal.id, event_index=idx, event_date=event_date,
            t_years=t_years, label=label, status="futur",
            spots_json="{}", indicative_spots_json="{}",
            fixing_status=FixingStatus.EXPECTED, data_category=DataCategory.UNKNOWN,
        ))
    session.commit()
    session.refresh(deal)
    return deal


def _events(session: Session, deal: Deal) -> list[DealEvent]:
    return session.exec(select(DealEvent).where(DealEvent.deal_id == deal.id)
                        .order_by(DealEvent.event_index)).all()


def _fixing_submission(
    event: DealEvent,
    spots: dict,
    *,
    supersedes_version: int | None = None,
) -> deals_api.EventUpdate:
    evidence_payload = (
        f"Preuve officielle événement {event.id}, version "
        f"{(supersedes_version or 0) + 1}"
    ).encode("utf-8")
    observed_at = datetime.now(timezone.utc)
    market_timezone='UTC'
    # At Paris midnight UTC is still yesterday. Declare the actual local
    # observation and its zone, rather than invent tomorrow's noon in UTC.
    if event.event_date==date.today().isoformat() and event.event_date!=observed_at.date().isoformat():
        observed_at=observed_at.astimezone(ZoneInfo('Europe/Paris'))
        market_timezone='Europe/Paris'
    elif event.event_date != observed_at.date().isoformat():
        observed_at = datetime.fromisoformat(f"{event.event_date}T12:00:00+00:00")
    return deals_api.EventUpdate(
        spots=spots,
        provider="YAHOO_FINANCE",
        source_type="MESSAGE",
        external_reference=f"MSG-{event.id}-{supersedes_version or 1}",
        observed_at=observed_at.isoformat(),
        venue="Official close",
        calendar="TARGET",
        timezone=market_timezone,
        evidence_sha256=hashlib.sha256(evidence_payload).hexdigest(),
        evidence_filename=f"fixing-{event.id}.txt",
        evidence_content_type="text/plain",
        evidence_payload_b64=base64.b64encode(evidence_payload).decode("ascii"),
        reason="Capture officielle documentée",
        supersedes_version=supersedes_version,
    )


def test_manual_fixing_is_received_but_not_automatically_validated():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    row = deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}), OPS_MAKER, session)
    assert row["fixing_status"] == "RECEIVED"
    assert row["data_category"] == "FIXING_CANDIDATE"
    assert row["fixing_entered_by"] == OPS_MAKER.id
    assert row["status"] == "futur"


def test_partial_manual_fixing_is_explicit():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    row = deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {}), OPS_MAKER, session)
    assert row["fixing_status"] == "PARTIAL"


def test_incomplete_fixing_validation_is_rejected_and_audited():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {}), OPS_MAKER, session)
    with pytest.raises(HTTPException) as exc:
        deals_api.validate_fixing(
            deal.id, event.id, deals_api.FixingValidationRequest(reason="contrôle ops"),
            CHECKER, session)
    assert exc.value.status_code == 422
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "FIXING_VALIDATION_REJECTED")).first()


def test_complete_official_fixing_can_be_validated():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}), OPS_MAKER, session)
    row = deals_api.validate_fixing(
        deal.id, event.id, deals_api.FixingValidationRequest(reason="source officielle"),
        CHECKER, session)
    assert row["fixing_status"] == "VALIDATED"
    assert row["data_category"] == "FIXING_OFFICIAL"


def test_fixing_validation_requires_an_intact_archived_evidence_payload():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
        OPS_MAKER, session)
    version = session.exec(select(OfficialFixingVersion)).one()
    version.evidence_payload_b64 = base64.b64encode(
        "preuve altérée".encode("utf-8")).decode("ascii")
    session.add(version); session.commit()
    with pytest.raises(HTTPException) as exc:
        deals_api.validate_fixing(
            deal.id, event.id,
            deals_api.FixingValidationRequest(reason="Contrôle de la pièce source"),
            CHECKER, session)
    assert any(failure["code"] == "FIXING_EVIDENCE_ARCHIVE_MISMATCH"
               for failure in exc.value.detail["failures"])


def test_checker_can_download_the_verified_archived_evidence():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
        OPS_MAKER, session)
    version = session.exec(select(OfficialFixingVersion)).one()
    response = deals_api.download_fixing_evidence(
        deal.id, event.id, version.id, CHECKER, session)
    assert hashlib.sha256(response.body).hexdigest() == version.evidence_sha256
    assert response.headers["cache-control"] == "no-store"


def test_user_role_cannot_capture_an_official_fixing_candidate():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    with pytest.raises(HTTPException) as exc:
        deals_api.update_event(
            deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
            USER, session)
    assert exc.value.status_code == 403
    assert exc.value.detail["failures"][0]["field"] == "user.role"
    assert not session.exec(select(OfficialFixingVersion)).first()


def test_deal_owner_cannot_capture_even_when_role_is_ops_maker():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deal.user_id = OPS_MAKER.id
    session.add(deal); session.commit()
    with pytest.raises(HTTPException) as exc:
        deals_api.update_event(
            deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
            OPS_MAKER, session)
    assert exc.value.status_code == 409
    assert exc.value.detail["failures"][0]["code"] == \
        "DEAL_OWNER_CANNOT_CAPTURE_FIXING"
    assert not session.exec(select(OfficialFixingVersion)).first()


def test_fixing_capture_requires_complete_actionable_provenance():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    with pytest.raises(HTTPException) as exc:
        deals_api.update_event(
            deal.id, event.id, deals_api.EventUpdate(spots={"UL1": 100.0}),
            OPS_MAKER, session)
    fields = {failure["field"] for failure in exc.value.detail["failures"]}
    assert {"provider", "external_reference", "observed_at", "evidence_sha256"} <= fields
    assert all(failure.get("action") for failure in exc.value.detail["failures"])
    assert not session.exec(select(OfficialFixingVersion)).first()


def test_fixing_provider_must_match_the_client_account_source():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    submission = _fixing_submission(event, {"UL1": 100.0})
    submission.provider = "Source libre non homologuée"
    with pytest.raises(HTTPException) as exc:
        deals_api.update_event(deal.id, event.id, submission, OPS_MAKER, session)
    failure = next(row for row in exc.value.detail["failures"]
                   if row["code"] == "FIXING_PROVIDER_NOT_AUTHORIZED")
    assert failure["field"] == "provider"
    assert "compte client" in failure["message"]


def test_fixing_timestamp_offset_must_match_the_market_timezone():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    submission = _fixing_submission(event, {"UL1": 100.0})
    submission.observed_at = f"{event.event_date}T12:00:00+01:00"
    submission.timezone = "UTC"
    with pytest.raises(HTTPException) as exc:
        deals_api.update_event(deal.id, event.id, submission, OPS_MAKER, session)
    failure = next(row for row in exc.value.detail["failures"]
                   if row["code"] == "FIXING_TIMEZONE_OFFSET_MISMATCH")
    assert failure["field"] == "observed_at"
    assert failure["action"]


def test_fixing_maker_cannot_validate_own_submission():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
        OPS_MAKER, session)
    same_person_checker = SimpleNamespace(id=OPS_MAKER.id, entity_id=7, role="checker")
    with pytest.raises(HTTPException) as exc:
        deals_api.validate_fixing(
            deal.id, event.id,
            deals_api.FixingValidationRequest(reason="Auto-validation interdite"),
            same_person_checker, session)
    assert any(failure["code"] == "FOUR_EYES_VIOLATION"
               for failure in exc.value.detail["failures"])
    assert session.get(DealEvent, event.id).fixing_status == "RECEIVED"


def test_fixing_checker_is_scoped_to_the_deal_entity():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
        OPS_MAKER, session)
    with pytest.raises(HTTPException) as exc:
        deals_api.validate_fixing(
            deal.id, event.id,
            deals_api.FixingValidationRequest(reason="Mauvaise entité juridique"),
            OTHER_CHECKER, session)
    assert exc.value.status_code == 404


def test_fixing_correction_creates_a_new_immutable_version():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
        OPS_MAKER, session)
    deals_api.validate_fixing(
        deal.id, event.id,
        deals_api.FixingValidationRequest(reason="Validation version initiale"),
        CHECKER, session)
    corrected = deals_api.update_event(
        deal.id, event.id,
        _fixing_submission(event, {"UL1": 101.0}, supersedes_version=1),
        OPS_MAKER, session)
    assert corrected["fixing_version"] == 2
    assert corrected["fixing_status"] == "RECEIVED"
    assert corrected["data_category"] == "FIXING_CANDIDATE"
    versions = session.exec(select(OfficialFixingVersion).where(
        OfficialFixingVersion.deal_event_id == event.id)
        .order_by(OfficialFixingVersion.version)).all()
    assert [row.status for row in versions] == ["CONTESTED", "RECEIVED"]

    deals_api.validate_fixing(
        deal.id, event.id,
        deals_api.FixingValidationRequest(reason="Validation correction officielle"),
        CHECKER, session)
    versions = session.exec(select(OfficialFixingVersion).where(
        OfficialFixingVersion.deal_event_id == event.id)
        .order_by(OfficialFixingVersion.version)).all()
    assert [row.status for row in versions] == ["SUPERSEDED", "VALIDATED"]
    assert json.loads(versions[0].spots_json) == {"UL1": 100.0}
    assert json.loads(versions[1].spots_json) == {"UL1": 101.0}
    deal_row = deals_api.get_deal(deal.id, USER, session)
    history = deal_row["events"][0]["fixing_versions"]
    assert [row["version"] for row in history] == [2, 1]
    assert history[1]["status"] == "SUPERSEDED"


def test_checker_can_reject_an_initial_fixing_candidate():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
        OPS_MAKER, session)
    row = deals_api.reject_fixing(
        deal.id, event.id,
        deals_api.FixingValidationRequest(reason="La pièce ne correspond pas au contrat"),
        CHECKER, session)
    version = session.exec(select(OfficialFixingVersion)).one()
    assert row["fixing_status"] == "REJECTED"
    assert version.status == "REJECTED"
    assert version.rejected_by == CHECKER.id
    assert version.rejection_reason == "La pièce ne correspond pas au contrat"


def test_rejecting_a_correction_restores_the_previous_official_version():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
        OPS_MAKER, session)
    deals_api.validate_fixing(
        deal.id, event.id,
        deals_api.FixingValidationRequest(reason="Validation version initiale"),
        CHECKER, session)
    deals_api.update_event(
        deal.id, event.id,
        _fixing_submission(event, {"UL1": 101.0}, supersedes_version=1),
        OPS_MAKER, session)
    row = deals_api.reject_fixing(
        deal.id, event.id,
        deals_api.FixingValidationRequest(reason="Correction non justifiée par la pièce"),
        CHECKER, session)
    versions = session.exec(select(OfficialFixingVersion).where(
        OfficialFixingVersion.deal_event_id == event.id)
        .order_by(OfficialFixingVersion.version)).all()
    assert [version.status for version in versions] == ["VALIDATED", "REJECTED"]
    assert row["fixing_version"] == 1
    assert row["fixing_status"] == "VALIDATED"
    assert row["data_category"] == "FIXING_OFFICIAL"
    assert row["spots"] == {"UL1": 100.0}


def test_a_second_correction_waits_for_the_checker_decision():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
        OPS_MAKER, session)
    deals_api.validate_fixing(
        deal.id, event.id,
        deals_api.FixingValidationRequest(reason="Validation version initiale"),
        CHECKER, session)
    deals_api.update_event(
        deal.id, event.id,
        _fixing_submission(event, {"UL1": 101.0}, supersedes_version=1),
        OPS_MAKER, session)
    with pytest.raises(HTTPException) as exc:
        deals_api.update_event(
            deal.id, event.id,
            _fixing_submission(event, {"UL1": 102.0}, supersedes_version=2),
            OPS_MAKER, session)
    assert any(failure["code"] == "FIXING_CORRECTION_DECISION_PENDING"
               for failure in exc.value.detail["failures"])
    assert session.exec(select(OfficialFixingVersion)).all().__len__() == 2


def test_fixing_audit_contains_before_after_reason_and_source():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}), OPS_MAKER, session)
    deals_api.validate_fixing(
        deal.id, event.id, deals_api.FixingValidationRequest(reason="source officielle"),
        CHECKER, session)
    audit = session.exec(select(AuditEvent).where(
        AuditEvent.action == "FIXING_VALIDATED")).one()
    assert json.loads(audit.before_json)["fixing_status"] == "RECEIVED"
    assert json.loads(audit.after_json)["fixing_status"] == "VALIDATED"
    assert audit.reason == "source officielle"
    assert audit.data_source == "FIXING_OFFICIAL"


def test_audit_failure_prevents_fixing_persistence(monkeypatch):
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    patch_deals(monkeypatch, "record_audit_event", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("audit unavailable")))
    with pytest.raises(RuntimeError, match="audit unavailable"):
        deals_api.update_event(
            deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
            OPS_MAKER, session)
    session.rollback()
    persisted = session.get(DealEvent, event.id)
    assert persisted.spots_json == "{}"
    assert persisted.fixing_status == "EXPECTED"


def test_validated_fixing_cannot_be_overwritten_and_creates_alert():
    session = _session(); deal = _deal(session); event = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}), OPS_MAKER, session)
    deals_api.validate_fixing(
        deal.id, event.id, deals_api.FixingValidationRequest(reason="source officielle"),
        CHECKER, session)
    with pytest.raises(HTTPException) as exc:
        deals_api.update_event(
            deal.id, event.id, _fixing_submission(event, {"UL1": 101.0}),
            OPS_MAKER, session)
    assert exc.value.status_code == 409
    assert session.get(DealEvent, event.id).spots_json == json.dumps({"UL1": 100.0}, sort_keys=True)
    assert session.exec(select(Alert).where(Alert.kind == "fixing_overwrite_rejected")).first()


def test_legacy_four_eyes_refresh_switches_to_automatic_fixings(monkeypatch):
    session = _session(); deal = _deal(session); maturity = _events(session, deal)[-1]
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: _yahoo_closes(deal))
    patch_deals(monkeypatch, "_evaluate_lifecycle", lambda *args: {
        "outcome": "final", "event_id": maturity.id,
        "event_date": maturity.event_date, "realized_payout": 1.0,
    })

    result = deals_api.refresh_deal_core(deal, session, actor_user_id=1)

    session.refresh(deal)
    assert deal.fixing_policy == FixingPolicy.AUTO_YAHOO.value
    assert result["policy"] == FixingPolicy.AUTO_YAHOO.value
    assert result["officialized"] == 2
    assert all(event.fixing_status == FixingStatus.APPLIED.value
               for event in _events(session, deal))
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "FIXING_POLICY_AUTOMATED")).one()


def test_repeated_automatic_monitoring_applies_terminal_result_once(monkeypatch):
    session = _session(); deal = _deal(session); maturity = _events(session, deal)[-1]
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: _yahoo_closes(deal))
    patch_deals(monkeypatch, "_evaluate_lifecycle", lambda *args: {
        "outcome": "final", "event_id": maturity.id,
        "event_date": maturity.event_date, "realized_payout": 1.0,
    })
    first = deals_api.refresh_deal_core(deal, session)
    session.refresh(deal)
    deals_api.refresh_deal_core(deal, session)
    proposals = session.exec(select(LifecycleProposal).where(
        LifecycleProposal.deal_id == deal.id)).all()
    assert first["proposal"]["status"] == LifecycleStatus.APPLIED.value
    assert len(proposals) == 1
    assert len(session.exec(select(AuditEvent).where(
        AuditEvent.action == "RESOLUTION_AUTO_APPLIED")).all()) == 1


def test_refresh_error_is_visible_audited_and_alerted(monkeypatch):
    session = _session(); deal = _deal(session)
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: {"error": "provider down"})
    with pytest.raises(ValueError, match="provider down"):
        deals_api.refresh_deal_core(deal, session)
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "LIFECYCLE_REFRESH_ERROR")).first()
    assert session.exec(select(Alert).where(Alert.kind == "lifecycle_error")).first()


def test_startup_migration_retires_four_eyes_and_stales_pending_proposal(
        tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'automatic-fixings.db'}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        ensure_users(session, USER, OPS_MAKER, CHECKER, OTHER_CHECKER)
        deal = _deal(session)
        proposal = _proposal(session, deal)
        deal_id, proposal_id = deal.id, proposal.id

    monkeypatch.setattr(database_api, "engine", engine)
    database_api._retire_four_eyes_fixing_policy()
    database_api._retire_four_eyes_fixing_policy()

    with Session(engine) as session:
        assert session.get(Deal, deal_id).fixing_policy == FixingPolicy.AUTO_YAHOO.value
        migrated_proposal = session.get(LifecycleProposal, proposal_id)
        assert migrated_proposal.status == LifecycleStatus.STALE.value
        assert "fixings automatiques" in migrated_proposal.error_message
        audits = session.exec(select(AuditEvent).where(
            AuditEvent.action == "FIXING_POLICY_AUTOMATED")).all()
        assert len(audits) == 1


def test_new_deal_schema_refuses_four_eyes_policy():
    params = _params()
    with pytest.raises(ValueError):
        deals_api.DealCreate(
            contrepartie="Bank", nominal=1_000_000, fair_value=99,
            price_traded=99, trade_date=params["strike_date"],
            strike_date=params["strike_date"], value_date=params["value_date"],
            maturity_date=params["payment_date"], T=params["T"],
            underlyings=params["underlyings"], observation_times=[1.0],
            script_snapshot="AT MATURITY\n  PAY 1",
            fixing_policy=FixingPolicy.FOUR_EYES.value,
        )


def _enable_auto_yahoo(session: Session, deal: Deal) -> Deal:
    deal.fixing_policy = FixingPolicy.AUTO_YAHOO.value
    session.add(deal); session.commit(); session.refresh(deal)
    return deal


def _yahoo_closes(deal: Deal, *, maturity_close: float | None = 100.0) -> dict:
    series = {deal.strike_date: 100.0}
    if maturity_close is not None:
        series[deal.maturity_date] = maturity_close
    return {
        "provider": "YAHOO_FINANCE",
        "price_type": "UNADJUSTED_CLOSE",
        "fetched_at": datetime.utcnow().isoformat(),
        "series": {"TK1": series},
        "splits": {"TK1": {}},
        "sources": {"TK1": {"exchange": "PAR", "timezone": "Europe/Paris",
                              "fetched_at": datetime.now(timezone.utc).isoformat()}},
        "missing": [],
    }


def test_auto_yahoo_officializes_fixings_and_applies_terminal_lifecycle(monkeypatch):
    session = _session(); deal = _enable_auto_yahoo(session, _deal(session))
    maturity = _events(session, deal)[-1]
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: _yahoo_closes(deal))
    patch_deals(monkeypatch, "_evaluate_lifecycle", lambda *args: {
        "outcome": "final", "event_id": maturity.id,
        "event_date": maturity.event_date, "realized_payout": 1.0,
    })

    result = deals_api.refresh_deal_core(deal, session, actor_user_id=USER.id)

    refreshed = session.get(Deal, deal.id)
    events = _events(session, deal)
    versions = session.exec(select(OfficialFixingVersion).where(
        OfficialFixingVersion.deal_id == deal.id)).all()
    assert result["policy"] == "AUTO_YAHOO"
    assert result["officialized"] == 2
    assert result["proposal"]["status"] == "APPLIED"
    assert refreshed.status == "échu"
    assert refreshed.realized_payout == 1.0
    assert refreshed.settlement_amount == 1.0
    assert all(event.fixing_status == "APPLIED" for event in events)
    assert all(version.provider == "YAHOO_FINANCE" for version in versions)
    assert all(version.capture_actor_type == "PROCESS" for version in versions)
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "RESOLUTION_AUTO_APPLIED")).first()


def test_auto_yahoo_waits_for_same_day_close_without_manual_exception(monkeypatch):
    session = _session(); deal = _enable_auto_yahoo(session, _deal(session))
    maturity = _events(session, deal)[-1]
    maturity.event_date = date.today().isoformat()
    session.add(maturity); session.commit()
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: _yahoo_closes(deal, maturity_close=None))
    patch_deals(monkeypatch, "_evaluate_lifecycle", lambda *args: {"outcome": "en_cours"})

    result = deals_api.refresh_deal_core(deal, session)

    strike, maturity = _events(session, deal)
    assert strike.fixing_status == "VALIDATED"
    assert maturity.fixing_status == "EXPECTED"
    assert result["exceptions"][0]["waiting_for_close"] is True
    assert result["exceptions"][0]["failures"][0]["code"] == "YAHOO_CLOSE_NOT_PUBLISHED"
    assert not session.exec(select(Alert).where(
        Alert.kind == "auto_fixing_exception")).first()


def test_auto_yahoo_revision_never_overwrites_an_official_fixing(monkeypatch):
    session = _session(); deal = _enable_auto_yahoo(session, _deal(session))
    _, maturity = _events(session, deal)
    maturity.event_date = (date.today() + timedelta(days=30)).isoformat()
    deal.maturity_date = maturity.event_date
    session.add(maturity); session.add(deal); session.commit()
    patch_deals(monkeypatch, "_evaluate_lifecycle", lambda *args: {"outcome": "en_cours"})
    first_data = _yahoo_closes(deal, maturity_close=None)
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: first_data)
    deals_api.refresh_deal_core(deal, session)
    strike = _events(session, deal)[0]
    assert json.loads(strike.spots_json) == {"UL1": 100.0}

    revised_data = _yahoo_closes(deal, maturity_close=None)
    revised_data["series"]["TK1"][deal.strike_date] = 101.0
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: revised_data)
    result = deals_api.refresh_deal_core(deal, session)

    strike = _events(session, deal)[0]
    versions = session.exec(select(OfficialFixingVersion).where(
        OfficialFixingVersion.deal_event_id == strike.id)
        .order_by(OfficialFixingVersion.version)).all()
    assert json.loads(strike.spots_json) == {"UL1": 100.0}
    assert strike.fixing_status == "MANUAL_REVIEW_REQUIRED"
    assert [version.status for version in versions] == [
        "VALIDATED", "MANUAL_REVIEW_REQUIRED"]
    assert result["exceptions"][0]["failures"][0]["code"] == \
        "YAHOO_OFFICIAL_REVISION_DETECTED"


def test_auto_yahoo_never_bypasses_a_pending_human_exception(monkeypatch):
    session = _session(); deal = _enable_auto_yahoo(session, _deal(session))
    strike, maturity = _events(session, deal)
    maturity.event_date = (date.today() + timedelta(days=30)).isoformat()
    deal.maturity_date = maturity.event_date
    session.add(maturity); session.add(deal); session.commit()
    deals_api.update_event(
        deal.id, strike.id, _fixing_submission(strike, {"UL1": 100.0}),
        OPS_MAKER, session)
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: _yahoo_closes(deal, maturity_close=None))
    patch_deals(monkeypatch, "_evaluate_lifecycle", lambda *args: {"outcome": "en_cours"})

    result = deals_api.refresh_deal_core(deal, session)

    strike = _events(session, deal)[0]
    versions = session.exec(select(OfficialFixingVersion).where(
        OfficialFixingVersion.deal_event_id == strike.id)).all()
    assert len(versions) == 1
    assert versions[0].capture_actor_type == "USER"
    assert versions[0].status == "RECEIVED"
    assert strike.fixing_status == "MANUAL_REVIEW_REQUIRED"
    assert result["exceptions"][0]["failures"][0]["code"] == \
        "CONTROLLED_FIXING_PENDING"


def _resolve_auto_exception(
    session: Session,
    deal: Deal,
    event: DealEvent,
    *,
    action: str = "CONFIRM_CURRENT",
    spots: dict | None = None,
    source_reference: str = "UAT source contrôlée",
) -> dict:
    return deals_api.resolve_auto_fixing_exception(
        deal.id,
        event.id,
        deals_api.AutoFixingExceptionResolutionRequest(
            action=action,
            expected_version_id=event.current_fixing_version_id,
            spots=spots,
            source_reference=source_reference,
            reason="Décision utilisateur documentée pour le test",
        ),
        USER,
        session,
    )


def test_auto_exception_owner_can_confirm_pending_human_value():
    session = _session(); deal = _enable_auto_yahoo(session, _deal(session))
    strike, maturity = _events(session, deal)
    maturity.event_date = (date.today() + timedelta(days=30)).isoformat()
    deal.maturity_date = maturity.event_date
    session.add(maturity); session.add(deal); session.commit()
    deals_api.update_event(
        deal.id, strike.id, _fixing_submission(strike, {"UL1": 100.0}),
        OPS_MAKER, session)
    strike = session.get(DealEvent, strike.id)

    result = _resolve_auto_exception(session, deal, strike)

    strike = session.get(DealEvent, strike.id)
    versions = session.exec(select(OfficialFixingVersion).where(
        OfficialFixingVersion.deal_event_id == strike.id)
        .order_by(OfficialFixingVersion.version)).all()
    assert result["remaining_exceptions"] == 0
    assert strike.fixing_status == "VALIDATED"
    assert strike.data_category == "FIXING_OFFICIAL"
    assert strike.validated_by == USER.id
    assert [version.status for version in versions] == ["SUPERSEDED", "VALIDATED"]
    assert versions[-1].capture_actor_type == "USER"
    assert versions[-1].validated_by == USER.id
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "AUTO_FIXING_EXCEPTION_CONFIRM_CURRENT")).first()


@pytest.mark.parametrize("exact_close", [True, False])
def test_auto_exception_owner_can_adopt_yahoo_only_with_contractual_quote(monkeypatch, exact_close):
    session = _session(); deal = _enable_auto_yahoo(session, _deal(session))
    strike, maturity = _events(session, deal)
    maturity.event_date = (date.today() + timedelta(days=30)).isoformat()
    deal.maturity_date = maturity.event_date
    session.add(maturity); session.add(deal); session.commit()
    deals_api.update_event(
        deal.id, strike.id, _fixing_submission(strike, {"UL1": 99.0}),
        OPS_MAKER, session)
    strike = session.get(DealEvent, strike.id)
    reference = _yahoo_closes(deal, maturity_close=None)
    if not exact_close:
        from backend.app.core.fixing_finality import session_calendar

        previous = date.fromisoformat(strike.event_date) - timedelta(days=1)
        while not session_calendar("XPAR", previous.year).is_session(previous.isoformat()):
            previous -= timedelta(days=1)
        reference["series"]["TK1"] = {previous.isoformat(): 98.0}
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: reference)

    if not exact_close:
        original_id = strike.current_fixing_version_id
        with pytest.raises(HTTPException) as rejection:
            _resolve_auto_exception(session, deal, strike, action="USE_YAHOO")
        assert "YAHOO_CLOSE_STALE" in {failure["code"] for failure in rejection.value.detail["failures"]}
        assert strike.current_fixing_version_id == original_id
        return

    _resolve_auto_exception(session, deal, strike, action="USE_YAHOO")

    strike = session.get(DealEvent, strike.id)
    version = session.get(OfficialFixingVersion, strike.current_fixing_version_id)
    assert json.loads(strike.spots_json) == {"UL1": 100.0}
    assert version.provider == "YAHOO_FINANCE"
    assert version.capture_actor_type == "USER"
    assert version.validation_reason.startswith("Décision utilisateur")


@pytest.mark.parametrize("case, error_code", [
    ("exact", None),
    ("carried", "AUTO_TEST_STRIKE_EXACT_CLOSE_REQUIRED"),
    ("nonlocal", "AUTO_TEST_STRIKE_NOT_ELIGIBLE"),
    ("ordinary", "AUTO_TEST_STRIKE_NOT_ELIGIBLE"),
])
def test_admin_workbench_can_revise_only_a_seeded_initial_fixing(monkeypatch, case, error_code):
    session = _session()
    deal = _enable_auto_yahoo(session, _deal(session))
    strike, maturity = _events(session, deal)
    maturity.event_date = (date.today() + timedelta(days=30)).isoformat()
    deal.maturity_date = maturity.event_date
    strike.fixing_status = FixingStatus.MISSING.value
    session.add_all((deal, strike, maturity))
    session.commit()
    source = "Source ordinaire" if case == "ordinary" else "SYNTHETIC_SCENARIO fixture-contractuelle.json"
    _resolve_auto_exception(session, deal, strike, action="REPLACE_MANUAL", spots={"UL1": 99.0},
                            source_reference=source)
    original_id = strike.current_fixing_version_id
    observed = _yahoo_closes(deal, maturity_close=None)
    observed["sources"]["TK1"].update(provider="YAHOO_FINANCE", price_type="UNADJUSTED_CLOSE")
    observed["currencies"] = {"TK1": "EUR"}
    if case == "carried":
        from backend.app.core.fixing_finality import session_calendar
        session_day = date.fromisoformat(strike.event_date) - timedelta(days=1)
        calendar = session_calendar("XPAR", session_day.year)
        while not calendar.is_session(session_day.isoformat()):
            session_day -= timedelta(days=1)
        observed["series"]["TK1"] = {session_day.isoformat(): 98.0}
    monkeypatch.setattr(auto_fixings, "admin_workbench_config", lambda: None if case == "nonlocal" else object())
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: observed)
    owner = SimpleNamespace(id=USER.id, entity_id=USER.entity_id, role="admin")
    request = deals_api.AutoFixingExceptionResolutionRequest(
        action="USE_YAHOO", expected_version_id=original_id, replace_synthetic_strike=True,
        reason="Reconstitution tracée de l’observation contractuelle du fonds test.",
    )

    if error_code:
        with pytest.raises(HTTPException) as rejection:
            deals_api.resolve_auto_fixing_exception(deal.id, strike.id, request, owner, session)
        assert error_code in {failure["code"] for failure in rejection.value.detail["failures"]}
        assert strike.current_fixing_version_id == original_id
        assert json.loads(strike.spots_json) == {"UL1": 99.0}
        return

    deals_api.resolve_auto_fixing_exception(deal.id, strike.id, request, owner, session)
    previous = session.get(OfficialFixingVersion, original_id)
    current = session.get(OfficialFixingVersion, strike.current_fixing_version_id)
    assert previous.status == FixingStatus.SUPERSEDED.value
    assert json.loads(previous.spots_json) == {"UL1": 99.0}
    assert current.supersedes_id == previous.id
    assert json.loads(current.spots_json) == {"UL1": 100.0}
    evidence = json.loads(base64.b64decode(current.evidence_payload_b64))
    assert evidence["fallback_rule"] == "EXACT_CONTRACTUAL_EVENT_DATE"
    assert evidence["inputs"][0]["market_date"] == deal.strike_date
    assert current.entered_by == current.validated_by == USER.id


def test_user_confirmed_exception_is_not_reopened_by_the_yahoo_feed(monkeypatch):
    session = _session(); deal = _enable_auto_yahoo(session, _deal(session))
    strike, maturity = _events(session, deal)
    maturity.event_date = (date.today() + timedelta(days=30)).isoformat()
    deal.maturity_date = maturity.event_date
    session.add(maturity); session.add(deal); session.commit()
    deals_api.update_event(
        deal.id, strike.id, _fixing_submission(strike, {"UL1": 100.0}),
        OPS_MAKER, session)
    strike = session.get(DealEvent, strike.id)
    _resolve_auto_exception(session, deal, strike)
    revised = _yahoo_closes(deal, maturity_close=None)
    revised["series"]["TK1"][deal.strike_date] = 101.0
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *args: revised)
    patch_deals(monkeypatch, "_evaluate_lifecycle", lambda *args: {"outcome": "en_cours"})

    result = deals_api.refresh_deal_core(deal, session, actor_user_id=USER.id)

    strike = session.get(DealEvent, strike.id)
    assert json.loads(strike.spots_json) == {"UL1": 100.0}
    assert json.loads(strike.indicative_spots_json) == {"UL1": 101.0}
    assert strike.fixing_status == "VALIDATED"
    assert result["exceptions"] == []


def test_auto_exception_resolution_is_refused_for_four_eyes_deal():
    session = _session(); deal = _deal(session); strike = _events(session, deal)[0]
    deals_api.update_event(
        deal.id, strike.id, _fixing_submission(strike, {"UL1": 100.0}),
        OPS_MAKER, session)
    strike = session.get(DealEvent, strike.id)

    with pytest.raises(HTTPException) as exc:
        _resolve_auto_exception(session, deal, strike)

    assert exc.value.status_code == 409
    assert exc.value.detail["failures"][0]["code"] == \
        "AUTO_EXCEPTION_POLICY_REQUIRED"


def test_last_user_exception_replays_and_applies_terminal_lifecycle():
    session = _session(); deal = _enable_auto_yahoo(session, _deal(session))
    strike, maturity = _events(session, deal)
    deals_api.update_event(
        deal.id, strike.id, _fixing_submission(strike, {"UL1": 100.0}),
        OPS_MAKER, session)
    deals_api.update_event(
        deal.id, maturity.id, _fixing_submission(maturity, {"UL1": 100.0}),
        OPS_MAKER, session)
    strike = session.get(DealEvent, strike.id)
    maturity = session.get(DealEvent, maturity.id)

    first = _resolve_auto_exception(session, deal, strike)
    second = _resolve_auto_exception(session, deal, maturity)

    refreshed = session.get(Deal, deal.id)
    assert first["remaining_exceptions"] == 1
    assert second["remaining_exceptions"] == 0
    assert second["lifecycle_proposal"]["status"] == "APPLIED"
    assert refreshed.status == "échu"
    assert refreshed.settlement_amount == 1.0
    assert all(event.fixing_status == "APPLIED" for event in _events(session, deal))


def _proposal(session: Session, deal: Deal) -> LifecycleProposal:
    event = _events(session, deal)[-1]
    proposal = LifecycleProposal(
        deal_id=deal.id, event_id=event.id, dedup_key=f"p:{deal.id}",
        status=LifecycleStatus.PROPOSED, proposed_outcome="final",
        result_json=json.dumps({"outcome": "final", "event_id": event.id,
                                "event_date": event.event_date, "realized_payout": 1.0}),
        data_source=DataCategory.INDICATIVE,
    )
    session.add(proposal); session.commit(); session.refresh(proposal)
    return proposal


def test_resolution_validation_requires_all_official_validated_fixings():
    session = _session(); deal = _deal(session); proposal = _proposal(session, deal)
    with pytest.raises(HTTPException) as exc:
        deals_api.validate_lifecycle_proposal(
            deal.id, proposal.id,
            deals_api.LifecycleValidationRequest(
                reason="revue ops", confirmed_outcome="final"), CHECKER, session)
    assert exc.value.status_code == 422


def _validate_all_fixings(session: Session, deal: Deal) -> None:
    for event in _events(session, deal):
        deals_api.update_event(
            deal.id, event.id, _fixing_submission(event, {"UL1": 100.0}),
            OPS_MAKER, session)
        deals_api.validate_fixing(
            deal.id, event.id,
            deals_api.FixingValidationRequest(reason="source officielle"),
            CHECKER, session)


def test_resolution_validation_requires_explicit_outcome_confirmation():
    session = _session(); deal = _deal(session); proposal = _proposal(session, deal)
    _validate_all_fixings(session, deal)
    with pytest.raises(HTTPException) as exc:
        deals_api.validate_lifecycle_proposal(
            deal.id, proposal.id,
            deals_api.LifecycleValidationRequest(reason="revue payoff"), CHECKER, session)
    failures = exc.value.detail["failures"]
    assert any(failure["code"] == "OUTCOME_CONFIRMATION_REQUIRED" for failure in failures)


def test_resolution_authorization_and_application_are_atomic():
    session = _session(); deal = _deal(session); proposal = _proposal(session, deal)
    _validate_all_fixings(session, deal)
    validated = deals_api.validate_lifecycle_proposal(
        deal.id, proposal.id,
        deals_api.LifecycleValidationRequest(
            reason="revue payoff", confirmed_outcome="final"), CHECKER, session)
    session.refresh(deal)
    assert validated["proposal"]["status"] == "APPLIED"
    assert validated["deal"]["status"] == "échu"
    assert deal.status == "échu"
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "RESOLUTION_VALIDATED")).first()
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "RESOLUTION_APPLIED")).first()


def test_resolution_application_is_exactly_once():
    session = _session(); deal = _deal(session); proposal = _proposal(session, deal)
    _validate_all_fixings(session, deal)
    deals_api.validate_lifecycle_proposal(
        deal.id, proposal.id,
        deals_api.LifecycleValidationRequest(
            reason="revue payoff", confirmed_outcome="final"), CHECKER, session)
    with pytest.raises(HTTPException) as exc:
        deals_api.apply_lifecycle_proposal(
            deal.id, proposal.id,
            deals_api.LifecycleValidationRequest(reason="seconde application"),
            CHECKER, session)
    assert exc.value.status_code == 409
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "RESOLUTION_APPLICATION_REJECTED")).first()


def test_resolution_rolls_back_authorization_and_application_if_audit_fails(monkeypatch):
    session = _session(); deal = _deal(session); proposal = _proposal(session, deal)
    _validate_all_fixings(session, deal)
    original_record_audit = deals_api.record_audit_event

    def fail_on_resolution_applied(*args, **kwargs):
        if kwargs.get("action") == "RESOLUTION_APPLIED":
            raise RuntimeError("audit unavailable")
        return original_record_audit(*args, **kwargs)

    patch_deals(monkeypatch, "record_audit_event", fail_on_resolution_applied)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        deals_api.validate_lifecycle_proposal(
            deal.id, proposal.id,
            deals_api.LifecycleValidationRequest(
                reason="autorisation avec audit obligatoire",
                confirmed_outcome="final"),
            CHECKER, session)
    session.rollback()
    assert session.get(Deal, deal.id).status == "actif"
    assert session.get(LifecycleProposal, proposal.id).status == "PROPOSED"
    assert all(event.fixing_status == "VALIDATED" for event in _events(session, deal))


def test_resolution_rejection_rolls_back_the_intermediate_authorization(monkeypatch):
    session = _session(); deal = _deal(session); proposal = _proposal(session, deal)
    _validate_all_fixings(session, deal)
    original_hash = deals_api.official_input_hash
    hash_calls = 0

    def changing_hash(*args, **kwargs):
        nonlocal hash_calls
        hash_calls += 1
        if hash_calls == 1:
            return original_hash(*args, **kwargs)
        return "inputs-modifiés-entre-autorisation-et-application"

    patch_deals(monkeypatch, "official_input_hash", changing_hash)
    with pytest.raises(HTTPException) as exc:
        deals_api.validate_lifecycle_proposal(
            deal.id, proposal.id,
            deals_api.LifecycleValidationRequest(
                reason="autorisation soumise au contrôle de staleness",
                confirmed_outcome="final"),
            CHECKER, session)
    assert exc.value.detail["code"] == "RESOLUTION_APPLICATION_REJECTED"
    assert session.get(Deal, deal.id).status == "actif"
    assert session.get(LifecycleProposal, proposal.id).status == "PROPOSED"
    assert all(event.fixing_status == "VALIDATED" for event in _events(session, deal))
    actions = [audit.action for audit in session.exec(select(AuditEvent)).all()]
    assert "RESOLUTION_VALIDATED" not in actions
    assert actions.count("RESOLUTION_APPLICATION_REJECTED") == 1


@pytest.mark.parametrize("patch", [
    {"nominal": 2_000_000},
    {"devise": "USD"},
    {"contrepartie": "Other Bank"},
    {"price_traded": 101.0},
    {"status": "échu"},
    {"maturity_date": "2035-01-01"},
    {"script_snapshot": "AT MATURITY\n  PAY 0"},
    {"observation_times": [0.5]},
    {"selected_quote_id": 99},
    {"future_contract_field": "changed"},
])
def test_direct_post_booking_change_is_rejected_and_audited(patch):
    session = _session(); deal = _deal(session)
    with pytest.raises(HTTPException) as exc:
        deals_api.update_deal(deal.id, deals_api.DealUpdate(**patch), USER, session)
    assert exc.value.status_code == 409
    assert session.get(Deal, deal.id).nominal == 1_000_000
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "POST_BOOKING_MODIFICATION_REJECTED")).first()


def test_amendment_request_is_persistent_but_does_not_change_deal():
    session = _session(); deal = _deal(session)
    row = deals_api.request_amendment(
        deal.id,
        deals_api.AmendmentRequestCreate(
            field_name="nominal", new_value=2_000_000,
            reason="Correction contractuelle documentée"),
        USER, session)
    assert row["status"] == "PENDING"
    assert session.get(Deal, deal.id).nominal == 1_000_000
    assert session.get(TradeAmendmentRequest, row["id"])


def test_legacy_migration_marks_ambiguous_rows_for_manual_review(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE deals (id INTEGER PRIMARY KEY, reference TEXT, rfq_id INTEGER)"))
        conn.execute(text(
            "CREATE TABLE rfq_requests (id INTEGER PRIMARY KEY, reference TEXT, "
            "selected_quote_id INTEGER)"))
        conn.execute(text(
            "CREATE TABLE rfq_quotes (id INTEGER PRIMARY KEY, rfq_id INTEGER)"))
        conn.execute(text(
            "CREATE TABLE deal_events (id INTEGER PRIMARY KEY, spots_json TEXT)"))
        conn.execute(text("INSERT INTO rfq_requests(id, reference) VALUES (1, 'RFQ-OLD')"))
        conn.execute(text("INSERT INTO rfq_quotes(id, rfq_id) VALUES (1, 1)"))
        conn.execute(text("INSERT INTO deal_events(id, spots_json) VALUES (1, '{\"UL1\": 100}')"))
    monkeypatch.setattr(database_api, "engine", engine)
    # Match init_db(): missing tables are created before existing columns migrate.
    # create_all leaves the historical rows and their old table columns intact.
    SQLModel.metadata.create_all(engine)
    try:
        migrated = []
        for _ in range(2):
            database_api._migrate()
            with engine.connect() as conn:
                quote = conn.execute(text(
                    "SELECT firmness, valid_until FROM rfq_quotes WHERE id=1")).one()
                event = conn.execute(text(
                    "SELECT fixing_status, data_category, indicative_spots_json, "
                    "spots_json FROM deal_events WHERE id=1")).one()
                rfq = conn.execute(text(
                    "SELECT reference, product_id, product_terms_version "
                    "FROM rfq_requests WHERE id=1")).one()
                assert conn.execute(text("SELECT count(*) FROM products")).scalar_one() == 0
            assert quote.firmness == "UNKNOWN" and quote.valid_until is None
            assert event.fixing_status == "MANUAL_REVIEW_REQUIRED"
            assert event.data_category == "UNKNOWN"
            assert event.indicative_spots_json == "{}"
            assert event.spots_json == '{"UL1": 100}'
            assert tuple(rfq) == ("RFQ-OLD", None, None)
            migrated.append((tuple(quote), tuple(event), tuple(rfq)))
        assert migrated[0] == migrated[1]
    finally:
        engine.dispose()


def test_startup_creates_product_tables_before_upgrading_legacy_rows(tmp_path, monkeypatch):
    from sqlalchemy import event
    from sqlalchemy.exc import IntegrityError
    from backend.app.db.models import (
        Entity, User, ProductRecord, ProductTermsVersion,
        ProductRevision, ProductCalculationRun,
    )

    db_path = tmp_path / "legacy-startup.db"
    engine = create_engine(f"sqlite:///{db_path}")

    @event.listens_for(engine, "connect")
    def foreign_keys_on(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    try:
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            entity = Entity(name="Legacy organization")
            session.add(entity)
            session.flush()
            user = User(username="legacy", email="legacy@example.test",
                        password_hash="unused", entity_id=entity.id)
            session.add(user)
            session.flush()
            rfq = RfqRequest(reference="RFQ-LEGACY", user_id=user.id,
                             entity_id=entity.id, status="sans_suite")
            deal = Deal(reference="DEAL-LEGACY", user_id=user.id,
                        entity_id=entity.id, fixing_policy="AUTO_YAHOO")
            session.add_all([rfq, deal])
            session.flush()
            quote = RfqQuote(rfq_id=rfq.id, provider="Historical bank", price=99.1)
            observation = DealEvent(deal_id=deal.id, spots_json='{"UL1": 100}')
            session.add_all([quote, observation])
            session.commit()
            rfq_id, quote_id, event_id, user_id = rfq.id, quote.id, observation.id, user.id

        # Only this isolated fixture is downgraded. No Product history existed.
        for model in (ProductCalculationRun, ProductRevision,
                      ProductTermsVersion, ProductRecord):
            model.__table__.drop(engine)
        with engine.begin() as conn:
            conn.execute(text("DROP INDEX ix_deal_events_fixing_status"))
            for table, columns in (
                ("rfq_quotes", ("firmness", "valid_until")),
                ("deal_events", ("fixing_status", "data_category", "indicative_spots_json")),
            ):
                for column in columns:
                    conn.execute(text(f'ALTER TABLE "{table}" DROP COLUMN "{column}"'))
            assert not conn.execute(text("PRAGMA table_info(products)")).all()

        monkeypatch.setattr(database_api, "engine", engine)
        monkeypatch.setattr(database_api, "_DB_PATH", db_path)
        # Since C02 (20/10/2026) startup refuses an unidentified database: this
        # legacy upgrade runs as an explicitly declared, isolated simulation.
        monkeypatch.delenv("STRUCTURA_INSTALLATION_CONFIG", raising=False)
        monkeypatch.setenv("STRUCTURA_BOOTSTRAP_PROFILE", "simulation")
        monkeypatch.setenv("STRUCTURA_WORKSHOP_CHILD", "1")
        monkeypatch.setenv("STRUCTURA_DATA_DIR", str(db_path.parent.resolve()))
        snapshots = []
        for _ in range(2):
            # Exercise the actual startup, including create_all, migrations and seeds.
            database_api.init_db()
            with engine.connect() as conn:
                assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
                assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
                rfq_row = conn.execute(text(
                    "SELECT reference, product_id, product_terms_version "
                    "FROM rfq_requests WHERE id=:id"), {"id": rfq_id}).one()
                quote_row = conn.execute(text(
                    "SELECT provider, price, firmness, valid_until "
                    "FROM rfq_quotes WHERE id=:id"), {"id": quote_id}).one()
                event_row = conn.execute(text(
                    "SELECT spots_json, fixing_status, data_category, indicative_spots_json "
                    "FROM deal_events WHERE id=:id"), {"id": event_id}).one()
                assert tuple(rfq_row) == ("RFQ-LEGACY", None, None)
                assert tuple(quote_row) == ("Historical bank", 99.1, "UNKNOWN", None)
                assert tuple(event_row) == ('{"UL1": 100}', "MANUAL_REVIEW_REQUIRED", "UNKNOWN", "{}")
                for table in ("products", "product_terms_versions", "product_revisions",
                              "product_calculation_runs", "official_fixing_versions"):
                    assert conn.execute(text(f'SELECT count(*) FROM "{table}"')).scalar_one() == 0
                snapshots.append((tuple(rfq_row), tuple(quote_row), tuple(event_row)))

            # Canonical-link guards remain active after both upgrades.
            with engine.begin() as conn:
                with pytest.raises(IntegrityError, match="Product canonique|Version Product"):
                    conn.execute(text(
                        "INSERT INTO rfq_requests(reference, user_id) VALUES ('INVALID', :user)"),
                        {"user": user_id})
                with pytest.raises(IntegrityError, match="Version Product"):
                    conn.execute(text(
                        "UPDATE rfq_requests SET product_id=999, product_terms_version=1 WHERE id=:id"),
                        {"id": rfq_id})
        assert snapshots[0] == snapshots[1]
    finally:
        engine.dispose()


# ── Cohérence maturité / règlement (29/08/2026) ───────────────────────
#
# Un AO réel a été créé avec une maturité en 2029 et un remboursement en 2026.
# Rien ne l'a signalé : le contrôle existant ne comparait le règlement qu'à la
# DATE DE VALEUR, et 2026-09-03 est bien après 2026-08-31.
#
# Trois ans d'écart, invisibles à la création, puis un AO impossible à booker
# ET impossible à corriger — ses termes contractuels étant gelés dès la
# première cotation reçue. Le booking, lui, portait déjà le contrôle
# (deals.py) : c'est l'asymétrie entre les deux qui a fabriqué l'impasse.

from backend.app.core.rfq_controls import maturity_iso


def _params_dates(**ecrase):
    p = _params()
    p.update({
        "strike_date": "2026-08-31", "value_date": "2026-08-31",
        "payment_date": "2029-09-03", "T": 3.0007,
        "constats": {"OBSERVATIONS": {
            "start_date": "2026-08-31", "end_date": "2029-08-31",
            "frequency": "1Y", "convention": "following",
        }},
    })
    p.update(ecrase)
    return p


def test_la_maturite_se_lit_dans_le_calendrier_quand_il_existe():
    assert maturity_iso(_params_dates()) == "2029-08-31"


def test_la_maturite_se_deduit_de_T_sans_calendrier():
    # Un script qui dit `AT 3:` sans CONSTAT : la maturité se compte depuis le
    # STRIKE, parce que c'est là que la diffusion démarre.
    p = _params_dates(constats={})
    assert maturity_iso(p).startswith("2029-08-31")


def test_un_reglement_avant_la_maturite_est_signale():
    rfq, quote = _executable_pair()
    rfq.params_json = json.dumps(_params_dates(payment_date="2026-09-03"))
    assert "PAYMENT_BEFORE_MATURITY" in _failure_codes(rfq, quote)


def test_un_reglement_apres_la_maturite_ne_signale_rien():
    # Le contrôle négatif : sans lui, le contrôle pourrait se déclencher
    # toujours et personne ne le verrait — tout AO serait refusé.
    rfq, quote = _executable_pair()
    rfq.params_json = json.dumps(_params_dates(payment_date="2029-09-03"))
    assert "PAYMENT_BEFORE_MATURITY" not in _failure_codes(rfq, quote)


def test_un_reglement_le_jour_meme_de_la_maturite_passe():
    # Le règlement au comptant existe : J+0 n'est pas une incohérence.
    rfq, quote = _executable_pair()
    rfq.params_json = json.dumps(_params_dates(payment_date="2029-08-31"))
    assert "PAYMENT_BEFORE_MATURITY" not in _failure_codes(rfq, quote)
