"""Regression tests for the Admin RFQ / booking UAT generator."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import event as sql_event, text
from sqlmodel import SQLModel, Session, create_engine, select

from backend.app.core.rfq_controls import booking_gate_failures
from backend.app.api import deals as deals_api, products as products_api, rfq as rfq_api
from backend.app.db.models import (
    Alert, AuditEvent, Counterparty, Deal, DealEvent, Entity, LifecycleProposal,
    OfficialFixingVersion, ProductCalculationRun, ProductRecord, ProductRevision,
    RfqProvider, RfqQuote, RfqRequest,
    UatGenerationBatch, User, ValuationRun,
)
from backend.app.services.uat_generation import (
    UatGenerationRequest, configure_uat_workflows, delete_batch,
    generate_batch, preview_generation,
)
from backend.app.services.product_repository import load_product
from backend.app.core import fixing_finality
from backend.tests.product_helpers import attach_product_to_deal
from backend.tests.deals_patch import patch_deals


configure_uat_workflows(deals_api, rfq_api, products_api)
UAT_TEST_DATE = date(2026, 10, 23)


@pytest.fixture(autouse=True)
def published_closes(monkeypatch, request):
    """Inject dated provider bars; keep finality, official replay and pricing real."""
    import backend.app.services.uat_generation as generator

    today = getattr(request, "param", UAT_TEST_DATE)
    clock = datetime(today.year, today.month, today.day, 23, tzinfo=timezone.utc)

    class GenerationDate(date):
        @classmethod
        def today(cls):
            return today

    monkeypatch.setattr(generator, "date", GenerationDate)
    patch_deals(monkeypatch, "business_today", lambda: today)
    monkeypatch.setattr(fixing_finality, "utc_now", lambda: clock)
    responses = []

    def close(ticker, day):
        offset = sum(map(ord, ticker)) % 100
        return round(100 + offset + (day - date(2020, 1, 1)).days * 0.01, 8)

    def feed(tickers, start, end=None):
        sources, series = {}, {}
        end = end or today.isoformat()
        for ticker in tickers:
            exchange, zone = {
                "^STOXX50E": ("ZRH", "Europe/Zurich"),
                "^GSPC": ("SNP", "America/New_York"),
                "^NDX": ("NIM", "America/New_York"),
                "AAPL": ("NMS", "America/New_York"),
                "MSFT": ("NMS", "America/New_York"),
                "MC.PA": ("PAR", "Europe/Paris"),
            }[ticker]
            index_session = fixing_finality.INDEX_SESSIONS.get((ticker, exchange))
            calendar_name = index_session[0] if index_session else fixing_finality.VENUES[exchange]
            sources[ticker] = {
                "exchange": exchange, "timezone": zone, "fetched_at": clock.isoformat(),
            }
            values = {}
            day = date.fromisoformat(start)
            while day <= date.fromisoformat(end):
                calendar = fixing_finality.session_calendar(calendar_name, day.year)
                if calendar.is_session(day.isoformat()):
                    values[day.isoformat()] = close(ticker, day)
                day += timedelta(days=1)
            series[ticker] = values
        payload = {
            "provider": "YAHOO_FINANCE", "price_type": "UNADJUSTED_CLOSE",
            "fetched_at": clock.isoformat(), "sources": sources, "series": series,
            "splits": {ticker: {} for ticker in tickers}, "missing": [],
        }
        responses.append(payload)
        return payload

    patch_deals(monkeypatch, "load_yahoo_reference_closes", feed)
    return {"close": close, "responses": responses, "feed": feed}


def _session_and_users(*, integrity=False) -> tuple[Session, User, User]:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    if integrity:
        @sql_event.listens_for(engine, "connect")
        def foreign_keys_on(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    entity = Entity(name="UAT tests")
    session.add(entity)
    session.flush()
    admin = User(
        username="uat-admin", email="uat-admin@test", password_hash="x",
        role="admin", entity_id=entity.id)
    target = User(
        username="uat-target", email="uat-target@test", password_hash="x",
        role="user", entity_id=entity.id)
    ubs = Counterparty(name="UBS", country="CH", active=True)
    bnp = Counterparty(name="BNP Paribas", country="FR", active=True)
    session.add(admin); session.add(target); session.add(ubs); session.add(bnp)
    session.flush()
    session.add(RfqProvider(label="UBS", counterparty_id=ubs.id, active=True))
    session.add(RfqProvider(
        label="BNP Paribas", counterparty_id=bnp.id, active=True))
    session.commit()
    session.refresh(admin); session.refresh(target)
    return session, admin, target


def _request(target: User, **overrides) -> UatGenerationRequest:
    values = {
        "target_user_id": target.id,
        "mode": "FULL_CHAIN",
        "count": 2,
        "seed": 17,
        "product_types": ["ATHENA", "PHOENIX"],
        "underlying_tickers": ["^STOXX50E", "^GSPC"],
        "max_underlyings": 2,
        "quotes_per_rfq": 2,
    }
    values.update(overrides)
    return UatGenerationRequest(**values)


def test_preview_is_deterministic_and_read_only():
    session, _, target = _session_and_users()
    body = _request(target)
    first = preview_generation(body, session)
    second = preview_generation(body, session)
    assert first == second
    assert first["rfq_count"] == 2
    assert first["deal_count"] == 2
    assert first["product_count"] == 2
    assert not session.exec(select(RfqRequest)).first()
    assert not session.exec(select(Deal)).first()
    assert not session.exec(select(ProductRecord)).first()
    assert not session.exec(select(UatGenerationBatch)).first()


def test_full_chain_uses_uat_references_and_batch_cleanup_is_isolated():
    from backend.app.db.product_migrations import migrate_product_links

    session, admin, target = _session_and_users(integrity=True)
    migrate_product_links(session.connection())
    session.commit()
    ordinary = Deal(
        reference="LIVE-DO-NOT-DELETE", user_id=target.id,
        entity_id=target.entity_id,
        counterparty_id=session.exec(select(Counterparty.id).where(Counterparty.name == "UBS")).one(),
        script_snapshot="AT MATURITY\n  PAY 1", sens="vente",
        contrepartie="UBS", devise="EUR", nominal=100_000,
        fair_value=99.0, price_traded=99.2,
        trade_date=UAT_TEST_DATE.isoformat(), strike_date=UAT_TEST_DATE.isoformat(),
        value_date=UAT_TEST_DATE.isoformat(), maturity_date="2029-10-23", T=3.0,
        underlyings_json=json.dumps([{"name": "Euro Stoxx 50", "ticker": "^STOXX50E", "ccy": "EUR"}]),
        market_snapshot_json="{}")
    attach_product_to_deal(session, ordinary, entity_id=target.entity_id)
    session.add(ordinary)
    session.commit()
    ordinary_id = ordinary.id
    ordinary_product_id = ordinary.product_id
    ordinary_before = ordinary.model_dump()
    product_before = load_product(session, ordinary_product_id)

    batch = generate_batch(_request(target), admin, session)
    rfqs = session.exec(select(RfqRequest).where(
        RfqRequest.uat_batch_id == batch["id"])).all()
    deals = session.exec(select(Deal).where(Deal.uat_batch_id == batch["id"])).all()
    products = session.exec(select(ProductRecord).where(
        ProductRecord.uat_batch_id == batch["id"])).all()
    assert batch["status"] == "COMPLETED"
    assert len(products) == len(rfqs) == len(deals) == 2
    assert all(product.data_origin == "uat" for product in products)
    assert all(product.listed is False for product in products)
    assert all(rfq.product_id for rfq in rfqs)
    assert all(deal.product_id for deal in deals)
    assert all(rfq.reference.startswith("UAT-RFQ-") for rfq in rfqs)
    assert all(deal.reference.startswith("UAT-DEAL-") for deal in deals)
    assert all(deal.rfq_id for deal in deals)
    assert all(rfq.status == "clos" for rfq in rfqs)
    created_audit = session.exec(select(AuditEvent).where(
        AuditEvent.action == "RFQ_CREATED",
        AuditEvent.object_id == rfqs[0].id)).one()
    booked_audit = session.exec(select(AuditEvent).where(
        AuditEvent.action == "BOOKING_ACCEPTED",
        AuditEvent.object_id == deals[0].id)).one()
    assert json.loads(created_audit.after_json)["reference"].startswith("UAT-RFQ-")
    assert json.loads(booked_audit.after_json)["reference"].startswith("UAT-DEAL-")
    assert session.exec(select(AuditEvent).where(
        AuditEvent.action == "UAT_BATCH_GENERATED")).one()

    deleted = delete_batch(batch["id"], admin, session)
    assert deleted == {
        "id": batch["id"], "status": "DELETED",
        "deleted_products": 2,
        "deleted_rfqs": 2, "deleted_deals": 2,
    }
    assert session.exec(select(Deal).where(
        Deal.reference == "LIVE-DO-NOT-DELETE")).one()
    assert not session.exec(select(RfqRequest).where(
        RfqRequest.uat_batch_id == batch["id"])).first()
    assert not session.exec(select(ProductRecord).where(
        ProductRecord.uat_batch_id == batch["id"])).first()
    assert session.get(UatGenerationBatch, batch["id"]).status == "DELETED"
    assert session.get(Deal, ordinary_id).model_dump() == ordinary_before
    assert load_product(session, ordinary_product_id) == product_before
    assert session.exec(text("PRAGMA foreign_keys")).one()[0] == 1
    assert session.exec(text("PRAGMA foreign_key_check")).all() == []


def test_full_chain_retains_product_history_basket_and_provider_competition():
    session, admin, target = _session_and_users()
    batch = generate_batch(_request(
        target,
        count=1,
        product_calculations=3,
        underlying_tickers=["^STOXX50E", "^GSPC", "AAPL"],
        min_underlyings=2,
        max_underlyings=2,
        quotes_per_rfq=2,
        lifecycle_profile="FORWARD_START",
    ), admin, session)

    record = session.exec(select(ProductRecord).where(
        ProductRecord.uat_batch_id == batch["id"])).one()
    rfq = session.exec(select(RfqRequest).where(
        RfqRequest.uat_batch_id == batch["id"])).one()
    deal = session.exec(select(Deal).where(
        Deal.uat_batch_id == batch["id"])).one()
    quotes = session.exec(select(RfqQuote).where(RfqQuote.rfq_id == rfq.id)).all()
    product = load_product(session, record.id)

    assert batch["product_count"] == 1
    assert len(product.calculations) == 3
    calculations = session.exec(select(ProductCalculationRun).where(
        ProductCalculationRun.product_id == record.id)
        .order_by(ProductCalculationRun.id)).all()
    assert len(calculations) == 3
    assert len({calculation.input_hash for calculation in calculations}) == 3
    assert rfq.product_id == deal.product_id == record.id
    assert rfq.product_terms_version == deal.product_terms_version == product.terms_version
    assert len(product.terms.underlyings) == 2
    assert len(json.loads(rfq.params_json)["underlyings"]) == 2
    assert len(json.loads(deal.underlyings_json)) == 2
    assert len({quote.provider for quote in quotes}) == 2
    assert rfq.model_price == pytest.approx(
        json.loads(calculations[0].result_json)["price"] * 100)
    assert deal.fair_value == pytest.approx(
        json.loads(calculations[-1].result_json)["price"] * 100)
    assert product.execution is not None
    assert len(product.rfqs) == 1
    actions = [revision.action for revision in session.exec(
        select(ProductRevision).where(ProductRevision.product_id == record.id)
        .order_by(ProductRevision.revision)).all()]
    assert actions.index("PRODUCT_RFQ_UPDATED") < max(
        index for index, action in enumerate(actions)
        if action == "PRODUCT_CALCULATION_RETAINED")
    assert actions[-1] == "PRODUCT_BOOKED"


@pytest.mark.parametrize(("mode", "listed", "has_rfq", "has_deal"), [
    ("RFQ_ONLY", False, True, False),
    ("FULL_CHAIN", False, True, True),
    ("PRICER_RFQ_CHAIN", False, True, True),
    ("SAVED_PRODUCT_RFQ_CHAIN", True, True, True),
    ("BOOKED_ONLY", False, False, True),
])
def test_each_uat_entry_path_preserves_one_product_identity(
    mode, listed, has_rfq, has_deal,
):
    session, admin, target = _session_and_users()
    batch = generate_batch(_request(
        target,
        mode=mode,
        count=1,
        product_types=["ATHENA"],
        product_calculations=1,
        lifecycle_profile="FORWARD_START",
    ), admin, session)

    product = session.exec(select(ProductRecord).where(
        ProductRecord.uat_batch_id == batch["id"])).one()
    rfqs = session.exec(select(RfqRequest).where(
        RfqRequest.uat_batch_id == batch["id"])).all()
    deals = session.exec(select(Deal).where(
        Deal.uat_batch_id == batch["id"])).all()
    assert product.data_origin == "uat"
    assert product.listed is listed
    assert bool(rfqs) is has_rfq
    assert bool(deals) is has_deal
    assert all(rfq.product_id == product.id for rfq in rfqs)
    assert all(deal.product_id == product.id for deal in deals)

    loaded = load_product(session, product.id)
    assert len(loaded.calculations) == (0 if mode == "RFQ_ONLY" else 1)
    assert bool(loaded.execution) is has_deal
    scenario = batch["result"]["scenarios"][0]
    assert scenario["product_id"] == product.id
    assert scenario["product_listed"] is listed

    actions = [row.action for row in session.exec(
        select(ProductRevision).where(ProductRevision.product_id == product.id)
        .order_by(ProductRevision.revision)).all()]
    if mode == "FULL_CHAIN":
        assert actions.index("PRODUCT_RFQ_CREATED") < actions.index(
            "PRODUCT_CALCULATION_RETAINED")
    elif mode in {"PRICER_RFQ_CHAIN", "SAVED_PRODUCT_RFQ_CHAIN"}:
        assert actions.index("PRODUCT_CALCULATION_RETAINED") < actions.index(
            "PRODUCT_RFQ_CREATED")
    elif mode == "BOOKED_ONLY":
        assert "PRODUCT_RFQ_CREATED" not in actions


def test_post_booking_options_create_mtm_history_and_risk_runs(monkeypatch):
    session, admin, target = _session_and_users()
    patch_deals(monkeypatch, "_refresh_deal_core", lambda *_args, **_kwargs: {
            "officialized": 0, "exceptions": [], "evaluation": {"outcome": "en_cours"},
        },
    )

    def retain_run(deal_id, current, session, n_paths, body, *, run_type):
        run = ValuationRun(
            deal_id=deal_id,
            user_id=current.id,
            run_type=run_type,
            context_hash=f"uat-{run_type.lower()}-{body.valuation_date}",
        )
        session.add(run)
        session.flush()
        return {
            "valuation_run_id": run.id,
            "valuation_date": body.valuation_date.isoformat(),
            "mtm": 0.99,
        }

    patch_deals(monkeypatch, "deal_mtm", lambda deal_id, current, session, n_paths, body: retain_run(
            deal_id, current, session, n_paths, body, run_type="MTM"),
    )
    patch_deals(monkeypatch, "deal_greeks", lambda deal_id, current, session, n_paths, body: retain_run(
            deal_id, current, session, n_paths, body, run_type="GREEKS"),
    )

    batch = generate_batch(_request(
        target,
        mode="BOOKED_ONLY",
        count=1,
        product_types=["ATHENA"],
        lifecycle_profile="ACTIVE_1Y_PENDING",
        mtm_history_count=3,
        compute_greeks=True,
    ), admin, session)

    assert batch["valuation_count"] == 3
    assert batch["risk_count"] == 1
    assert not batch["result"]["calculation_errors"]
    assert len({run["valuation_date"] for run in batch["result"]["valuation_runs"]}) == 3
    assert len(session.exec(select(ValuationRun).where(
        ValuationRun.run_type == "MTM")).all()) == 3
    assert len(session.exec(select(ValuationRun).where(
        ValuationRun.run_type == "GREEKS")).all()) == 1

    deleted = delete_batch(batch["id"], admin, session)
    assert deleted["deleted_products"] == 1
    assert not session.exec(select(ValuationRun)).first()
    assert not session.exec(select(ProductRecord)).first()


def test_us_basket_closes_feed_real_mtm_and_greeks(published_closes, monkeypatch):
    session, admin, target = _session_and_users()

    def history(tickers, start, end):
        series = published_closes["feed"](tickers, start, end)["series"]
        dates = sorted(set.intersection(*(set(rows) for rows in series.values())))
        return {"dates": dates, "prices": {ticker: [rows[day] for day in dates]
                                           for ticker, rows in series.items()}}

    patch_deals(monkeypatch, "load_hist_prices", history)
    monkeypatch.setattr("backend.app.services.uat_generation.UAT_VALUATION_PATHS", 1_000)
    batch = generate_batch(_request(
        target, count=1, product_types=["ATHENA"], lifecycle_profile="ACTIVE_1Y_PENDING",
        underlying_tickers=["^GSPC", "AAPL"], min_underlyings=2, max_underlyings=2,
        mtm_history_count=3, compute_greeks=True,
    ), admin, session)

    result = batch["result"]
    assert result["calculation_errors"] == []
    assert result["scenarios"][0]["fixings_status"] == "SUCCESS"
    assert batch["valuation_count"] == 3
    assert batch["risk_count"] == 1
    strike = session.exec(select(DealEvent).where(DealEvent.t_years == 0)).one()
    assert json.loads(strike.spots_json) == {
        name: published_closes["close"](ticker, date.fromisoformat(strike.event_date))
        for name, ticker in (("S&P 500", "^GSPC"), ("Apple", "AAPL"))
    }


@pytest.mark.parametrize("published_closes", [date(2026, 12, 1)], indirect=True)
def test_complete_mix_books_usd_holiday_maturity_from_december_lot(monkeypatch):
    session, admin, target = _session_and_users()
    monkeypatch.setattr("backend.app.services.uat_generation.UAT_PRICING_PATHS", 2_000)
    body = _request(
        target, count=4, seed=42, lifecycle_profile="COMPLETE_MIX",
        product_types=UatGenerationRequest.model_fields["product_types"].get_default(call_default_factory=True),
        underlying_tickers=["^STOXX50E", "^GSPC", "^NDX", "AAPL", "MSFT", "MC.PA"],
        currencies=["EUR", "USD", "CHF"], maturity_min_years=0.25, max_underlyings=3,
    )
    preview = preview_generation(body, session)
    assert preview["samples"][3]["currency"] == "USD"
    assert preview["samples"][3]["maturity_date"] == "2029-05-29"

    batch = generate_batch(body, admin, session)
    assert batch["status"] == "COMPLETED"
    assert batch["rfq_count"] == batch["deal_count"] == 4
    deal = session.exec(select(Deal).where(Deal.reference.contains("ACTIVE_2Y_OFFICIAL"))).one()
    assert deal.maturity_date == "2029-05-29"
    assert deal.payment_date == "2029-06-01"
    events = session.exec(select(DealEvent).where(DealEvent.deal_id == deal.id)).all()
    assert max(event.event_date for event in events) == deal.maturity_date


def test_native_uat_previews_books_and_cleans_four_templates(monkeypatch):
    from backend.app.db.ccr_models import CCRMasterAgreement, CCRNettingSet
    from backend.app.db.models import BookingCommand, DealContractVersion
    from backend.app.services import exotic_product_booking, native_template_booking

    session, admin, target = _session_and_users(integrity=True)
    monkeypatch.setattr(native_template_booking, "native_writes_enabled", lambda *args: True)
    monkeypatch.setattr(exotic_product_booking, "native_writes_enabled", lambda *args: True)
    body = _request(target, mode="NATIVE_BOOKED", count=4,
                    product_types=["FRN", "IRS", "CDS", "CLN"])
    with pytest.raises(HTTPException, match="netting set EUR"):
        preview_generation(body, session)
    assert not session.exec(select(UatGenerationBatch)).all()

    cpty = session.exec(select(Counterparty).where(Counterparty.name == "UBS")).one()
    agreement = CCRMasterAgreement(
        entity_id=target.entity_id, counterparty_id=cpty.id, updated_by=admin.id,
        payload_json=json.dumps({"agreement_id": "TEST-ISDA", "status": "ACTIVE",
                                 "effective_date": "2020-01-01"}),
    )
    session.add(agreement)
    session.flush()
    netting_set = CCRNettingSet(
        entity_id=target.entity_id, counterparty_id=cpty.id, updated_by=admin.id,
        payload_json=json.dumps({"active": True, "currency": "EUR",
                                 "product_scope": ["IRS", "CDS"], "master_agreement_id": agreement.id}),
    )
    session.add(netting_set)
    session.commit()

    preview = preview_generation(body, session)
    assert preview == preview_generation(body, session)
    assert preview["deal_count"] == preview["calculation_count"] == 4
    assert preview["rfq_count"] == preview["valuation_count_estimate"] == preview["risk_count_estimate"] == 0
    assert not session.exec(select(ProductRecord)).all()

    batch = generate_batch(body, admin, session)
    assert batch["status"] == "COMPLETED"
    assert batch["product_count"] == batch["deal_count"] == 4
    assert batch["rfq_count"] == 0
    for deal in session.exec(select(Deal)).all():
        product = load_product(session, deal.product_id, allow_native=True)
        assert deal.uat_batch_id == batch["id"] and product.data_origin == "uat"
        assert deal.product_terms_version == product.terms_version
        assert deal.reference.startswith(f"UAT-DEAL-{batch['batch_key']}-")
        assert deal.fixing_policy == "FOUR_EYES"
        assert len(product.calculations) == 1
        snapshot = json.loads(deal.market_snapshot_json)
        assert snapshot["calculation_id"] == product.calculations[0].id
        if deal.product_type in {"IRS", "CDS"}:
            assert deal.ccr_netting_set_id == netting_set.id
            assert deal.documentation_reference == "TEST-ISDA"
        else:
            assert deal.transaction_format == "NOTE"
            assert deal.ccr_netting_set_id is None

    deleted = delete_batch(batch["id"], admin, session)
    assert deleted["deleted_products"] == deleted["deleted_deals"] == 4
    assert not session.exec(select(ProductRecord)).all()
    assert not session.exec(select(DealContractVersion)).all()
    assert all(row.deal_id is None for row in session.exec(select(BookingCommand)).all())
    assert session.exec(text("PRAGMA foreign_key_check")).all() == []


def test_rfq_control_mix_builds_expected_non_bookable_cases():
    session, admin, target = _session_and_users()
    batch = generate_batch(_request(
        target, mode="RFQ_ONLY", count=4, quotes_per_rfq=1,
        rfq_profile="CONTROL_MIX"), admin, session)
    rfqs = session.exec(select(RfqRequest).where(
        RfqRequest.uat_batch_id == batch["id"]).order_by(RfqRequest.created_at)).all()
    assert len(rfqs) == 4

    codes_by_index = []
    for rfq in rfqs:
        selected = session.get(RfqQuote, rfq.selected_quote_id) \
            if rfq.selected_quote_id else None
        expected_counterparty = selected.provider if selected else ""
        codes_by_index.append({failure.code for failure in booking_gate_failures(
            rfq, selected,
            expected_counterparty=expected_counterparty or None,
            requested_counterparty=expected_counterparty,
        )})
    assert codes_by_index[0] == set()
    assert "QUOTE_EXPIRED" in codes_by_index[1]
    # Le scénario INDICATIVE reste généré — c'est un état de donnée réel —
    # mais il ne bloque plus le booking : aucune étiquette de fermeté ne le
    # fait depuis le 29/08/2026. Ce qu'il valait est conservé dans la
    # provenance du deal, pas opposé au desk.
    assert codes_by_index[2] == set()
    assert "QUOTE_NOT_SELECTED" in codes_by_index[3]


def test_invalid_ranges_are_rejected_before_batch_creation():
    session, _, target = _session_and_users()
    with pytest.raises(HTTPException) as exc:
        preview_generation(_request(
            target, maturity_min_years=5, maturity_max_years=1), session)
    assert exc.value.status_code == 422
    assert "maturité minimale" in str(exc.value.detail).lower()
    assert not session.exec(select(UatGenerationBatch)).first()


def test_booked_uat_uses_the_same_pricing_snapshot_boundary_as_the_pricer():
    """A UAT deal must reopen with display units and its exact pricing input.

    The generator used to persist engine fractions directly in the display
    snapshot. A 26% volatility therefore reopened as 0.26%, which made an
    autocall almost deterministic at its first observation. The receipt now
    drives booking through the ordinary Pricer boundary.
    """
    session, admin, target = _session_and_users()
    batch = generate_batch(_request(
        target,
        mode="BOOKED_ONLY",
        count=1,
        seed=29,
        product_types=["ATHENA"],
        underlying_tickers=["^STOXX50E"],
        max_underlyings=1,
        lifecycle_profile="FORWARD_START",
    ), admin, session)

    deal = session.exec(select(Deal).where(
        Deal.uat_batch_id == batch["id"])).one()
    snapshot = json.loads(deal.market_snapshot_json)
    priced = snapshot["pricing_input"]

    assert snapshot["snapshot_version"] == 1
    assert snapshot["seed"] == priced["seed"] == 42
    assert snapshot["r"] == pytest.approx(priced["r"] * 100)
    assert snapshot["underlyings"][0]["sigma"] == pytest.approx(
        priced["underlyings"][0]["sigma"] * 100)
    assert snapshot["underlyings"][0]["q"] == pytest.approx(
        priced["underlyings"][0]["q"] * 100)
    assert snapshot["pricing_price_pct"] == pytest.approx(deal.fair_value)
    assert json.loads(deal.schedule_json)["constatations"]


@pytest.mark.parametrize("family", [
    "ATHENA", "PHOENIX", "REVERSE_CONVERTIBLE", "CAPITAL_GUARANTEED",
])
def test_every_offered_product_family_completes_the_full_chain(family):
    from backend.app.core.payscript.catalogue import PRODUCTS

    catalogue_key = {
        "ATHENA": "autocall_athena", "PHOENIX": "phoenix_memoire",
        "REVERSE_CONVERTIBLE": "reverse_convertible",
        "CAPITAL_GUARANTEED": "capital_garanti",
    }[family]
    session, admin, target = _session_and_users()
    batch = generate_batch(_request(
        target, count=1, product_types=[family], seed=3), admin, session)
    assert batch["status"] == "COMPLETED"
    assert batch["rfq_count"] == batch["deal_count"] == 1
    deal = session.exec(select(Deal).where(Deal.uat_batch_id == batch["id"])).one()
    rfq = session.exec(select(RfqRequest).where(RfqRequest.uat_batch_id == batch["id"])).one()
    product = load_product(session, deal.product_id)
    assert product.terms.script == rfq.script_snapshot == deal.script_snapshot == PRODUCTS[catalogue_key]["script"]
    rfq_params = json.loads(rfq.params_json)
    snapshot = json.loads(deal.market_snapshot_json)
    assert product.terms.user_params() == rfq_params["user_params"] == snapshot["pricing_input"]["user_params"]
    assert rfq_params["constats"]["STARTDATE"] == deal.strike_date
    assert all(event.event_date > deal.strike_date for event in session.exec(
        select(DealEvent).where(DealEvent.deal_id == deal.id, DealEvent.t_years > 0)).all())


@pytest.mark.parametrize(("profile", "family"), [
    ("CURRENT_ACTIVE", "ATHENA"),
    ("ACTIVE_1Y_PENDING", "ATHENA"),
    ("ACTIVE_2Y_OFFICIAL", "PHOENIX"),
    ("MATURED_PENDING", "REVERSE_CONVERTIBLE"),
    ("CALLED", "ATHENA"),
    ("MATURED_FINAL", "CAPITAL_GUARANTEED"),
    ("MATURED_KI", "REVERSE_CONVERTIBLE"),
])
def test_every_reached_observation_carries_its_real_close(profile, family, published_closes):
    """One observation, one date, that underlying's actual close on that date.

    The generator used to attach a constant ratio instead — a flat 0.80, or
    1.15 to force a call, 0.35 to force a knock-in — so a deal showed the same
    number at three different dates (430 -> 344, 344, 344) and every profile
    that skipped the machinery had no strike fixing at all, leaving the barrier
    watchlist with no S0 to measure against.

    The deal's outcome is deliberately not asserted: it is whatever the script
    makes of the real closes, which is the point. The profile only sets how far
    back the deal was traded.
    """
    session, admin, target = _session_and_users()
    batch = generate_batch(_request(
        target,
        mode="BOOKED_ONLY",
        count=1,
        seed=29,
        product_types=[family],
        lifecycle_profile=profile,
    ), admin, session)
    assert batch["status"] == "COMPLETED"
    assert batch["result"]["scenarios"][0]["profile"] == profile

    deal = session.exec(select(Deal).where(Deal.uat_batch_id == batch["id"])).one()
    events = session.exec(select(DealEvent).where(
        DealEvent.deal_id == deal.id).order_by(DealEvent.event_index)).all()
    today = UAT_TEST_DATE.isoformat()
    reached = [e for e in events if e.event_date <= today and e.status != "annulé"]
    assert reached, f"{profile} devrait avoir au moins la constatation de strike"

    # The strike must be fixed: without S0 the barrier watchlist computes
    # nothing at all, which is how four active deals out of five ended up
    # showing "en attente du strike" for ever.
    strike = next(e for e in events if e.t_years == 0.0)
    s0 = json.loads(strike.spots_json or "{}")
    assert s0, "pas de S0 : la surveillance des barrières ne peut rien calculer"
    assert set(s0) == {u["name"] for u in json.loads(deal.underlyings_json)}
    assert all(v > 0 for v in s0.values())

    for event in reached:
        spots = json.loads(event.spots_json or "{}")
        assert spots, f"{event.label} atteinte mais sans cours"
        assert all(v > 0 for v in spots.values())
        for underlying in json.loads(deal.underlyings_json):
            history = published_closes["responses"][0]["series"][underlying["ticker"]]
            source_day = max(day for day in history if day <= event.event_date)
            assert spots[underlying["name"]] == published_closes["close"](
                underlying["ticker"], date.fromisoformat(source_day))
        version = session.get(OfficialFixingVersion, event.current_fixing_version_id)
        assert version is not None and json.loads(version.spots_json) == spots
        assert event.data_category == "FIXING_OFFICIAL"

    # No cloned values: a ratio applied to S0 gave the exact same number at
    # every date, which no underlying ever does.
    if len(reached) > 2:
        first = json.loads(reached[1].spots_json)
        assert any(json.loads(e.spots_json) != first for e in reached[2:]), \
            "toutes les observations portent le même cours — ratio synthétique ?"


def test_forward_start_has_nothing_to_fix_yet():
    session, admin, target = _session_and_users()
    batch = generate_batch(_request(
        target, mode="BOOKED_ONLY", count=1, seed=29,
        product_types=["CAPITAL_GUARANTEED"], lifecycle_profile="FORWARD_START",
    ), admin, session)
    deal = session.exec(select(Deal).where(Deal.uat_batch_id == batch["id"])).one()
    events = session.exec(select(DealEvent).where(
        DealEvent.deal_id == deal.id)).all()

    assert date.fromisoformat(deal.strike_date) > UAT_TEST_DATE
    assert all(date.fromisoformat(e.event_date) > UAT_TEST_DATE for e in events)
    assert all(not json.loads(e.spots_json or "{}") for e in events)
    assert batch["result"]["scenarios"][0]["official_fixings"] == 0


@pytest.mark.parametrize("retired_policy", ["FOUR_EYES", "MIX"])
def test_uat_generator_refuses_retired_fixing_policies(retired_policy):
    session, _, target = _session_and_users()
    with pytest.raises(ValueError):
        _request(target, fixing_policy=retired_policy)


def test_complete_mix_covers_all_eight_profiles_and_cleans_terminal_dependencies():
    session, admin, target = _session_and_users(integrity=True)
    body = _request(
        target,
        mode="FULL_CHAIN",
        count=8,
        seed=31,
        product_types=[
            "ATHENA", "PHOENIX", "REVERSE_CONVERTIBLE", "CAPITAL_GUARANTEED",
        ],
        lifecycle_profile="COMPLETE_MIX",
    )
    preview = preview_generation(body, session)
    assert set(preview["profile_counts"]) == {
        "CURRENT_ACTIVE", "FORWARD_START", "ACTIVE_1Y_PENDING",
        "ACTIVE_2Y_OFFICIAL", "MATURED_PENDING", "CALLED",
        "MATURED_FINAL", "MATURED_KI",
    }
    assert all(count == 1 for count in preview["profile_counts"].values())

    batch = generate_batch(body, admin, session)
    assert {row["profile"] for row in batch["result"]["scenarios"]} \
        == set(preview["profile_counts"])
    assert session.exec(select(OfficialFixingVersion)).first()
    assert session.exec(select(LifecycleProposal)).first()
    rfqs = session.exec(select(RfqRequest).where(
        RfqRequest.uat_batch_id == batch["id"])).all()
    assert len(rfqs) == 8
    assert all(rfq.status == "clos" for rfq in rfqs)
    assert any(date.fromisoformat(rfq.ao_date) < UAT_TEST_DATE for rfq in rfqs)

    deal = session.exec(select(Deal).where(Deal.uat_batch_id == batch["id"])).first()
    valuation = ValuationRun(
        deal_id=deal.id, user_id=target.id, context_hash="uat-cleanup-regression")
    session.add(valuation)
    session.flush()
    deal.latest_valuation_run_id = valuation.id
    session.add(deal)
    session.commit()

    delete_batch(batch["id"], admin, session)
    assert not session.exec(select(Deal).where(Deal.uat_batch_id == batch["id"])).first()
    assert not session.exec(select(OfficialFixingVersion)).first()
    assert not session.exec(select(LifecycleProposal)).first()
    assert not session.exec(select(ValuationRun)).first()
    assert not session.exec(select(RfqRequest).where(
        RfqRequest.uat_batch_id == batch["id"])).first()
    assert session.exec(text("PRAGMA foreign_key_check")).all() == []


def test_periodic_historical_profile_rejects_non_periodic_product_selection():
    session, _, target = _session_and_users()
    with pytest.raises(HTTPException) as exc:
        preview_generation(_request(
            target,
            product_types=["REVERSE_CONVERTIBLE", "CAPITAL_GUARANTEED"],
            lifecycle_profile="ACTIVE_2Y_OFFICIAL",
        ), session)
    assert exc.value.status_code == 422
    assert "Athena ou Phoenix" in str(exc.value.detail)


def test_provider_outage_reports_unfilled_fixings_without_inventing_s0(monkeypatch):
    session, admin, target = _session_and_users(integrity=True)
    patch_deals(monkeypatch, "load_yahoo_reference_closes", lambda *_args: {"error": "Provider unavailable"})
    batch = generate_batch(_request(
        target, mode="BOOKED_ONLY", count=1, product_types=["ATHENA"],
        underlying_tickers=["^STOXX50E"], max_underlyings=1,
    ), admin, session)
    scenario = batch["result"]["scenarios"][0]
    assert batch["status"] == "COMPLETED"  # Objects exist, fixing coverage is separate.
    assert scenario["missing_fixings"] == scenario["reached_events"] > 0
    assert scenario["fixings_status"] == "FAILED"
    assert "Provider unavailable" in scenario["fixings_error"]
    assert not session.exec(select(OfficialFixingVersion)).all()
    assert all(row.spots_json == "{}" for row in session.exec(select(DealEvent)).all())
    audit = session.exec(select(AuditEvent).where(
        AuditEvent.action == "UAT_LIFECYCLE_SCENARIO_MATERIALIZED")).one()
    assert audit.result == "ERROR" and audit.data_source != "FIXING_OFFICIAL"


def test_partial_history_keeps_the_official_prefix_and_reports_the_gap(monkeypatch):
    import backend.app.services.uat_generation as generator

    session, admin, target = _session_and_users(integrity=True)
    body = _request(target, mode="BOOKED_ONLY", count=1,
                    product_types=["PHOENIX"], lifecycle_profile="ACTIVE_2Y_OFFICIAL")
    strike = generator._build_specs(body)[0]["params"]["strike_date"]
    feed = deals_api.load_yahoo_reference_closes

    def prefix_only(*args):
        payload = feed(*args)
        payload["series"] = {ticker: {day: price for day, price in rows.items() if day <= strike}
                             for ticker, rows in payload["series"].items()}
        return payload

    patch_deals(monkeypatch, "load_yahoo_reference_closes", prefix_only)
    batch = generate_batch(body, admin, session)
    scenario = batch["result"]["scenarios"][0]
    assert scenario["missing_fixings"] > 0
    assert scenario["fixings_status"] == "PARTIAL"
    assert scenario["available_fixings"] == 1
    assert session.exec(select(OfficialFixingVersion)).first()
    audit = session.exec(select(AuditEvent).where(
        AuditEvent.action == "UAT_LIFECYCLE_SCENARIO_MATERIALIZED")).one()
    assert audit.result == "PARTIAL"


def test_refresh_failure_does_not_commit_a_half_applied_fixing(monkeypatch):
    session, admin, target = _session_and_users(integrity=True)
    validate = deals_api._auto_validate_yahoo_event

    def fail_after_staging(*args, **kwargs):
        validate(*args, **kwargs)
        args[4].flush()
        raise RuntimeError("Injected failure after fixing staging")

    patch_deals(monkeypatch, "_auto_validate_yahoo_event", fail_after_staging)
    batch = generate_batch(_request(
        target, mode="BOOKED_ONLY", count=1, product_types=["ATHENA"],
        underlying_tickers=["^STOXX50E"], max_underlyings=1,
    ), admin, session)
    assert not session.exec(select(OfficialFixingVersion)).all()
    assert all(row.current_fixing_version_id is None
               for row in session.exec(select(DealEvent)).all())
    scenario = batch["result"]["scenarios"][0]
    assert scenario["fixings_status"] == "FAILED"
    assert scenario["missing_fixings"] > 0 and scenario["fixings_error"]
    assert session.exec(select(ProductRecord)).one().uat_batch_id == batch["id"]
    assert session.exec(select(Deal)).one().status == "actif"


def test_usd_observation_keeps_its_frozen_date_on_a_target_holiday(monkeypatch):
    import backend.app.services.uat_generation as generator
    from backend.app.core.calendars import add_business_days

    session, admin, target = _session_and_users(integrity=True)
    build = generator._build_specs

    def specs_with_usd_easter_monday(body):
        specs = build(body)
        spec = specs[0]
        maturity = date(2027, 3, 29)  # US business day, TARGET Easter Monday.
        spec["maturity_date"] = maturity.isoformat()
        spec["payment_date"] = add_business_days(maturity, 3, "USD").isoformat()
        spec["params"]["payment_date"] = spec["payment_date"]
        spec["params"]["T"] = (maturity - date.fromisoformat(
            spec["params"]["strike_date"])).days / 365.25
        spec["params"]["constats"]["MATURITYDATE"]["date"] = maturity.isoformat()
        return specs

    monkeypatch.setattr(generator, "_build_specs", specs_with_usd_easter_monday)
    batch = generate_batch(_request(
        target, mode="BOOKED_ONLY", count=1, product_types=["CAPITAL_GUARANTEED"],
        currencies=["USD"], underlying_tickers=["^GSPC"], max_underlyings=1,
    ), admin, session)
    deal = session.exec(select(Deal).where(Deal.uat_batch_id == batch["id"])).one()
    frozen_dates = {row["date"] for row in json.loads(deal.schedule_json)["constatations"]}
    events = session.exec(select(DealEvent).where(
        DealEvent.deal_id == deal.id, DealEvent.t_years > 0)).all()
    assert frozen_dates == {"2027-03-29"}
    assert {row.event_date for row in events} == frozen_dates


@pytest.mark.parametrize("jour", [
    pytest.param(date(2026, 8, 24), id="lundi"),
    pytest.param(date(2026, 8, 26), id="mercredi"),
    pytest.param(date(2026, 8, 28), id="vendredi"),
    pytest.param(date(2026, 8, 29), id="samedi"),
    pytest.param(date(2026, 8, 30), id="dimanche"),
])
def test_le_lot_de_controle_reste_bookable_quel_que_soit_le_jour(monkeypatch, jour):
    """Régression : la RFQ propre du lot de contrôle vieillissait le week-end.

    `_profile_dates` cale ses dates sur un jour ouvré en RECULANT. Le profil
    CURRENT_ACTIVE pose `trade = today` — délibérément, pour garder une RFQ
    fraîche et bookable dans le lot — puis se fait ramener au vendredi dès qu'on
    génère un samedi. La garde d'ancienneté comparait ce jour ouvré à une date
    CALENDAIRE : la RFQ était donc vieillie, et sortait avec QUOTE_EXPIRED et
    MODEL_PRICE_STALE.

    Le défaut ne se voyait ni le lundi ni le jeudi. Ce test parcourt la semaine
    entière, parce qu'un cas nominal en semaine passerait sans rien prouver.
    """
    import backend.app.services.uat_generation as gen

    class _Date(date):
        @classmethod
        def today(cls):
            return jour
    monkeypatch.setattr(gen, "date", _Date)

    session, admin, target = _session_and_users()
    batch = generate_batch(_request(
        target, mode="RFQ_ONLY", count=4, quotes_per_rfq=1,
        rfq_profile="CONTROL_MIX"), admin, session)
    rfqs = session.exec(select(RfqRequest).where(
        RfqRequest.uat_batch_id == batch["id"]).order_by(RfqRequest.created_at)).all()

    selected = session.get(RfqQuote, rfqs[0].selected_quote_id)
    codes = {f.code for f in booking_gate_failures(
        rfqs[0], selected,
        expected_counterparty=selected.provider,
        requested_counterparty=selected.provider)}
    assert codes == set(), f"généré un {jour:%A} : {sorted(codes)}"
