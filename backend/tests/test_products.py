"""The retained Product is explicit, immutable and isolated from market data."""
from __future__ import annotations

import json
from datetime import date, datetime
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from backend.app.api.auth import get_current_user, receipt_signing_secret
from backend.app.core.product.models import FrozenObject
from backend.app.core.schemas import PricingRequest
from backend.app.core.valuation_context import (
    build_pricing_receipt, canonical_fingerprint, pricing_input_payload,
)
from backend.app.db.database import get_session
from backend.app.db.product_migrations import migrate_product_links
from backend.app.db.models import (
    AuditEvent, Counterparty, Deal, DealEvent, Document, OfficialFixingVersion, ProductCalculationRun, ProductRecord,
    ProductTermsVersion, RfqRequest, User,
)
from backend.app.services.product_receipts import signed_receipt


def _pricing_input(**overrides):
    payload = {
        "script": "# Autocall test\nAT MATURITY\n  PAY 1\n",
        "underlyings": [{
            "name": "SX5E", "ticker": "^STOXX50E", "ccy": "EUR",
            "s0": 1.0, "sigma": 0.20, "q": 0.01,
        }],
        "corr_matrix": [[1.0]],
        "r": 0.03, "T": 1.0, "N": 2000, "model": "constant",
        "strike_date": "2026-09-14", "value_date": "2026-09-16",
        "maturity_date": "2027-09-14", "payment_date": "2027-09-16",
        "settlement_ccy": "EUR",
    }
    payload.update(overrides)
    return PricingRequest.model_validate(payload).model_dump(mode="json")


@pytest.fixture
def product_client(monkeypatch, tmp_path):
    import backend.app.db.database as db
    import backend.app.api.documents as documents_api
    from backend.app.main import app

    engine = create_engine(
        "sqlite://", poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(documents_api, "_DOCS_DIR", tmp_path / "documents")
    session = Session(engine)
    alice = User(id=1, username="alice", email="alice@desk.com",
                 password_hash="x", role="user", entity_id=None)
    bob = User(id=2, username="bob", email="bob@desk.com",
               password_hash="x", role="user", entity_id=None)
    session.add_all([alice, bob])
    session.add(Counterparty(id=1, name="Banque Test", active=True))
    session.commit()
    current = {"user": alice}
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_user] = lambda: current["user"]
    client = TestClient(app)
    client.session = session
    client.current = current
    client.users = {"alice": alice, "bob": bob}
    yield client
    app.dependency_overrides.clear()
    session.close()


def _create(client, *, key="create-product-001", receipt=None, pricing_input=None):
    response = client.post("/api/products", json={
        "command_key": key,
        "name": "Autocall Euro Stoxx",
        "pricing_input": pricing_input or _pricing_input(),
        "pricing_receipt": receipt,
    })
    assert response.status_code == 201, response.text
    return response.json()


def _kid_evidence(client, product_id):
    """Synthetic server-issued result for Product attachment tests, not a pricing oracle."""
    from backend.app.api.kid import KidRequest
    from backend.app.core.product.inputs import calculation_context, pricing_input
    from backend.app.services.product_repository import load_product
    from backend.app.services.kid_receipts import issue_kid_receipt
    product = load_product(client.session, product_id)
    request = KidRequest.model_validate(pricing_input(product, calculation_context(_pricing_input())))
    values = dict(sri=4, mrm=4, crm=2, vev=.15, T_rhp=1., horizons=[], costs={})
    return issue_kid_receipt(request, values, client.current['user'], product)


def _browser_json_roundtrip(value):
    """Model JSON.stringify: integral JavaScript numbers are posted as ints."""
    if isinstance(value, dict):
        return {key: _browser_json_roundtrip(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_browser_json_roundtrip(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def test_product_link_migration_installs_all_insert_guards():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with engine.begin() as connection:
        migrate_product_links(connection)
        migrate_product_links(connection)
        names = {row[0] for row in connection.execute(text(
            "SELECT name FROM sqlite_master "
            "WHERE type='trigger' AND name LIKE 'require_%_product_insert'"
        )).all()}
    assert names == {
        "require_deals_product_insert",
        "require_rfq_requests_product_insert",
        "require_indicatives_product_insert",
        "require_documents_product_insert",
        "require_kid_records_product_insert",
        "require_emt_records_product_insert",
    }


def test_conservation_sans_prix_ne_stocke_que_les_termes(product_client):
    product = _create(product_client)
    assert product["revision"] == 1
    assert product["reference"].startswith("PRD-")
    assert product["calculations"] == []

    terms = product_client.session.exec(select(ProductTermsVersion)).one()
    saved = json.loads(terms.terms_json)
    assert saved["underlyings"] == [{"name": "SX5E", "ticker": "^STOXX50E", "ccy": "EUR"}]
    assert "sigma" not in terms.terms_json
    assert "corr_matrix" not in terms.terms_json
    assert "r" not in saved


def test_indicatif_persistant_cree_un_product_interne_et_y_rattache_le_kid(product_client):
    pricing_input = _pricing_input()
    response = product_client.post("/api/indicatives", json={
        "product_name": "Autocall indicatif",
        "pricing_input": pricing_input,
        "script_snapshot": pricing_input["script"],
        "underlyings": pricing_input["underlyings"],
        "devise": "EUR",
        "market_snapshot": {"r": 3.0, "T": 1.0, "model": "constant"},
    })
    assert response.status_code == 201, response.text
    indicative = response.json()
    product = product_client.session.get(ProductRecord, indicative["product_id"])
    assert product is not None and product.listed is False
    assert indicative["product_terms_version"] == 1
    assert product_client.get("/api/products").json() == []

    kid = product_client.post("/api/kid/save", json={
        "indicative_id": indicative["id"],
        "calculation_receipt": _kid_evidence(product_client, indicative['product_id']),
        "product_title": "Autocall indicatif",
        "sri": 4, "mrm": 4, "crm": 2, "vev": 0.15, "T_rhp": 1.0,
        "horizons": [], "costs": {},
    })
    assert kid.status_code == 201, kid.text
    assert kid.json()["product_id"] == indicative["product_id"]
    refreshed = product_client.get(
        f"/api/products/{indicative['product_id']}").json()
    assert refreshed["indicatives"][0]["id"] == indicative["id"]
    assert refreshed["documents"][-1]["kind"] == "KID"


def test_prix_signe_est_conserve_comme_calcul_separe(product_client):
    request = PricingRequest.model_validate(_pricing_input())
    receipt = signed_receipt(
        build_pricing_receipt(request, 0.9825),
        secret=receipt_signing_secret(), result={"price": 0.9825},
    )
    product = _create(product_client, key="create-product-priced", receipt=receipt)
    assert product["revision"] == 2
    assert product["calculations"][0]["price"] == pytest.approx(98.25)

    run = product_client.session.exec(select(ProductCalculationRun)).one()
    assert json.loads(run.input_json)["underlyings"][0]["sigma"] == pytest.approx(0.20)
    detail = product_client.get(
        f"/api/products/{product['product_id']}/calculations/{run.id}")
    assert detail.status_code == 200
    assert detail.json()["result"]["price"] == pytest.approx(0.9825)
    market = detail.json()["market_snapshot"]
    assert market["r"] == pytest.approx(3.0)
    assert market["underlyings"][0]["sigma"] == pytest.approx(20.0)
    assert market["underlyings"][0]["q"] == pytest.approx(1.0)
    assert market["corrMatrix"] == [[1.0]]


def test_recu_du_pricing_http_peut_etre_conserve_tel_quel(product_client):
    pricing_input = _pricing_input(N=1000)
    priced = product_client.post("/api/price", json=pricing_input)
    assert priced.status_code == 200, priced.text
    receipt = priced.json()["pricing_receipt"]
    assert receipt["signature_version"] == 2

    product = _create(
        product_client, key="product-from-http-receipt",
        receipt=receipt, pricing_input=receipt["pricing_input"])
    assert product["calculations"][0]["price"] == pytest.approx(priced.json()["price"] * 100)


def test_recu_pricing_supporte_un_roundtrip_json_navigateur(product_client):
    pricing_input = _pricing_input(N=1000)
    priced = product_client.post("/api/price", json=pricing_input)
    assert priced.status_code == 200, priced.text

    receipt = _browser_json_roundtrip(priced.json()["pricing_receipt"])
    product = _create(
        product_client, key="product-from-browser-receipt",
        receipt=receipt, pricing_input=receipt["pricing_input"])
    assert product["calculations"][0]["price"] == pytest.approx(priced.json()["price"] * 100)


def test_preuve_ancienne_reste_valide_apres_roundtrip_navigateur(product_client):
    request = PricingRequest.model_validate(_pricing_input(N=1000))
    legacy_input = pricing_input_payload(request)
    legacy_receipt = build_pricing_receipt(request, 0.9825)
    legacy_receipt["input_fingerprint"] = canonical_fingerprint(legacy_input)
    legacy_receipt["market_snapshot"]["pricing_input_fingerprint"] = legacy_receipt["input_fingerprint"]
    receipt = signed_receipt(
        legacy_receipt, secret=receipt_signing_secret(), result={"price": 0.9825})
    receipt = _browser_json_roundtrip(receipt)

    product = _create(
        product_client, key="product-from-legacy-browser-receipt",
        receipt=receipt, pricing_input=receipt["pricing_input"])
    assert product["calculations"][0]["price"] == pytest.approx(98.25)


def test_prix_entier_reste_signe_apres_roundtrip_navigateur(product_client):
    request = PricingRequest.model_validate(_pricing_input(N=1000))
    receipt = signed_receipt(
        build_pricing_receipt(request, 1.0),
        secret=receipt_signing_secret(), result={"price": 1.0})
    receipt = _browser_json_roundtrip(receipt)

    product = _create(
        product_client, key="product-from-integral-price",
        receipt=receipt, pricing_input=receipt["pricing_input"])
    assert product["calculations"][0]["price"] == pytest.approx(100.0)


def test_recu_modifie_est_refuse_et_transaction_annulee(product_client):
    request = PricingRequest.model_validate(_pricing_input())
    receipt = signed_receipt(
        build_pricing_receipt(request, 1.0), secret=receipt_signing_secret())
    receipt["price_pct"] = 50
    response = product_client.post("/api/products", json={
        "command_key": "tampered-product",
        "pricing_input": _pricing_input(),
        "pricing_receipt": receipt,
    })
    assert response.status_code == 422
    assert product_client.session.exec(select(ProductRecord)).all() == []


def test_creation_idempotente_et_cle_reutilisee_avec_autre_contenu_refusee(product_client):
    first = _create(product_client, key="idempotent-product")
    second = _create(product_client, key="idempotent-product")
    assert second["product_id"] == first["product_id"]
    assert len(product_client.session.exec(select(ProductRecord)).all()) == 1

    response = product_client.post("/api/products", json={
        "command_key": "idempotent-product",
        "name": "Autre nom",
        "pricing_input": _pricing_input(),
    })
    assert response.status_code == 409


def test_produit_d_un_autre_utilisateur_repond_404(product_client):
    product = _create(product_client)
    product_client.current["user"] = product_client.users["bob"]
    response = product_client.get(f"/api/products/{product['product_id']}")
    assert response.status_code == 404


def test_composition_du_pricing_reinjecte_le_marche_sans_modifier_les_termes(product_client):
    product = _create(product_client)
    market = _pricing_input()
    context = {key: value for key, value in market.items() if key not in {
        "script", "user_params", "constats", "T", "strike_date", "value_date",
        "maturity_date", "payment_date", "anchor", "settlement_ccy", "frozen_schedule",
    }}
    context["underlyings"] = [{
        key: value for key, value in market["underlyings"][0].items()
        if key not in {"name", "ticker", "ccy"}
    }]
    response = product_client.post(
        f"/api/products/{product['product_id']}/pricing-input", json={
            "expected_terms_version": product["terms_version"], "context": context})
    assert response.status_code == 200, response.text
    composed = response.json()
    assert composed["underlyings"][0]["name"] == "SX5E"
    assert composed["underlyings"][0]["sigma"] == pytest.approx(0.20)
    assert composed["frozen_schedule"]["version"] == 1

    context["script"] = "AT MATURITY\n  PAY 0"
    refused = product_client.post(
        f"/api/products/{product['product_id']}/pricing-input", json={
            "expected_terms_version": product["terms_version"], "context": context})
    assert refused.status_code == 422


def test_repricing_date_est_ajoute_sans_modifier_les_termes(product_client):
    product = _create(product_client, key="product-for-repricing")
    repricing = _pricing_input(
        r=0.035,
        underlyings=[{
            "name": "SX5E", "ticker": "^STOXX50E", "ccy": "EUR",
            "s0": 1.02, "sigma": 0.24, "q": 0.012,
        }],
    )
    receipt = signed_receipt(
        build_pricing_receipt(PricingRequest.model_validate(repricing), 0.971),
        secret=receipt_signing_secret(), result={"price": 0.971},
    )
    body = {
        "command_key": "retain-repricing-001",
        "expected_revision": product["revision"],
        "pricing_receipt": receipt,
    }
    response = product_client.post(
        f"/api/products/{product['product_id']}/calculations", json=body)
    assert response.status_code == 200, response.text
    repriced = response.json()
    assert repriced["revision"] == 2
    assert repriced["terms_version"] == 1
    assert repriced["calculations"][-1]["price"] == pytest.approx(97.1)

    repeated = product_client.post(
        f"/api/products/{product['product_id']}/calculations", json=body)
    assert repeated.status_code == 200
    assert len(product_client.session.exec(select(ProductCalculationRun)).all()) == 1


def test_repricing_sur_d_autres_termes_est_refuse(product_client):
    product = _create(product_client, key="product-for-wrong-repricing")
    other = _pricing_input(script="# Autre produit\nAT MATURITY\n  PAY 0.5\n")
    receipt = signed_receipt(
        build_pricing_receipt(PricingRequest.model_validate(other), 0.5),
        secret=receipt_signing_secret(), result={"price": 0.5},
    )
    response = product_client.post(
        f"/api/products/{product['product_id']}/calculations", json={
            "command_key": "retain-wrong-repricing",
            "expected_revision": product["revision"],
            "pricing_receipt": receipt,
        })
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "PRODUCT_CALCULATION_TERMS_MISMATCH"
    assert product_client.session.exec(select(ProductCalculationRun)).all() == []


def test_frozen_object_ne_partage_pas_ses_structures_internes():
    frozen = FrozenObject({"rows": [{"date": "2027-01-01"}]})
    projection = frozen.to_dict()
    projection["rows"][0]["date"] = "2099-01-01"
    assert frozen.to_dict()["rows"][0]["date"] == "2027-01-01"


def test_rfq_consomme_les_termes_du_product_et_l_enrichit(product_client, monkeypatch):
    # This legacy Product-only fixture deliberately has no organization or desk.
    from backend.app.api import rfq as rfq_api
    monkeypatch.setattr(rfq_api, "require_create_desk", lambda *_: None)
    product = _create(product_client, key="product-for-rfq")
    response = product_client.post("/api/rfq", json={
        "product_id": product["product_id"],
        "product_terms_version": product["terms_version"],
        "name": "AO depuis Product",
        "kind": "indicatif",
        "sens": "achat",
        "script_snapshot": "AT MATURITY\n  PAY 0",
        "params": {
            "underlyings": [{"sigma": 0.24, "q": 0.01}],
            "corr_matrix": [[1.0]], "r": 0.03, "N": 2000,
            "model": "constant",
        },
    })
    assert response.status_code == 201, response.text
    rfq = response.json()
    assert rfq["product_id"] == product["product_id"]
    assert rfq["script_snapshot"] == product["terms"]["script"]
    assert rfq["params"]["underlyings"][0]["name"] == "SX5E"

    refreshed = product_client.get(f"/api/products/{product['product_id']}").json()
    assert refreshed["revision"] == 2
    assert refreshed["rfqs"][0]["reference"] == rfq["reference"]


def test_rfq_depuis_pricer_conserve_tout_le_panier_du_product(product_client, monkeypatch):
    from backend.app.api import rfq as rfq_api
    monkeypatch.setattr(rfq_api, "require_create_desk", lambda *_: None)
    underlyings = [
        {"name": "LVMH", "ticker": "MC.PA", "ccy": "EUR",
         "s0": 1.0, "sigma": 0.21, "q": 0.018},
        {"name": "DAX", "ticker": "^GDAXI", "ccy": "EUR",
         "s0": 1.0, "sigma": 0.27, "q": 0.031},
    ]
    correlation = [[1.0, 0.45], [0.45, 1.0]]
    product = _create(
        product_client, key="multi-product-for-rfq",
        pricing_input=_pricing_input(
            underlyings=underlyings, corr_matrix=correlation))

    response = product_client.post("/api/rfq", json={
        "product_id": product["product_id"],
        "product_terms_version": product["terms_version"],
        "name": "AO worst-of depuis Pricer", "kind": "indicatif", "sens": "achat",
        "script_snapshot": "AT MATURITY\n  PAY 0",
        "params": {
            "underlyings": [
                {"s0": 1.0, "sigma": 0.21, "q": 0.018},
                {"s0": 1.0, "sigma": 0.27, "q": 0.031},
            ],
            "corr_matrix": correlation, "r": 0.03, "N": 2000,
            "model": "constant",
        },
    })

    assert response.status_code == 201, response.text
    rfq = response.json()
    assert [u["ticker"] for u in rfq["params"]["underlyings"]] == ["MC.PA", "^GDAXI"]
    assert [u["sigma"] for u in rfq["params"]["underlyings"]] == [0.21, 0.27]
    assert rfq["params"]["corr_matrix"] == correlation


def test_booking_direct_rattache_l_execution_au_product(product_client):
    pricing_input = _pricing_input()
    request = PricingRequest.model_validate(pricing_input)
    receipt = signed_receipt(
        build_pricing_receipt(request, 0.9825),
        secret=receipt_signing_secret(), result={"price": 0.9825},
    )
    product = _create(
        product_client, key="product-for-booking",
        receipt=receipt, pricing_input=pricing_input)
    response = product_client.post("/api/deals", json={
        "product_id": product["product_id"],
        "product_terms_version": product["terms_version"],
        "sens": "vente", "contrepartie": "Banque Test", "counterparty_id": 1, "devise": "EUR",
        "nominal": 1_000_000, "fair_value": 98.25, "price_traded": 98.20,
        "trade_date": "2026-09-14", "strike_date": "2026-09-14",
        "value_date": "2026-09-16", "maturity_date": "2027-09-14",
        "payment_date": "2027-09-16", "T": 1.0,
        "underlyings": [{"name": "SX5E", "ticker": "^STOXX50E", "ccy": "EUR"}],
        "observation_times": [1.0],
        "script_snapshot": pricing_input["script"],
        "market_snapshot": {}, "pricing_receipt": receipt,
        "transaction_format": "EMTN", "instrument_family": "NOTE",
    })
    assert response.status_code == 201, response.text
    deal = response.json()
    assert deal["product_id"] == product["product_id"]
    assert deal["product_terms_version"] == product["terms_version"]

    refreshed = product_client.get(f"/api/products/{product['product_id']}").json()
    assert refreshed["execution"]["deal_id"] == deal["id"]
    assert refreshed["intent"]["counterparty_id"] == 1
    assert refreshed["lifecycle"]["deal_status"] == "actif"
    assert any(event["label"] == "Maturité"
               for event in refreshed["lifecycle"]["events"])
    assert refreshed["revision"] == 3


def test_booking_direct_cree_un_product_interne_sans_doublon(product_client):
    pricing_input = _pricing_input()
    request = PricingRequest.model_validate(pricing_input)
    receipt = signed_receipt(
        build_pricing_receipt(request, 0.9825),
        secret=receipt_signing_secret(), result={"price": 0.9825},
    )
    response = product_client.post("/api/deals", json={
        "sens": "vente", "contrepartie": "Banque Test", "counterparty_id": 1, "devise": "EUR",
        "nominal": 1_000_000, "fair_value": 98.25, "price_traded": 98.20,
        "trade_date": "2026-09-14", "strike_date": "2026-09-14",
        "value_date": "2026-09-16", "maturity_date": "2027-09-14",
        "payment_date": "2027-09-16", "T": 1.0,
        "underlyings": [{"name": "SX5E", "ticker": "^STOXX50E", "ccy": "EUR"}],
        "observation_times": [1.0], "script_snapshot": pricing_input["script"],
        "market_snapshot": {}, "pricing_receipt": receipt,
        "transaction_format": "EMTN", "instrument_family": "NOTE",
    })
    assert response.status_code == 201, response.text
    deal = response.json()
    assert deal["product_id"] is not None
    product = product_client.session.get(ProductRecord, deal["product_id"])
    assert product.listed is False
    refreshed = product_client.get(f"/api/products/{deal['product_id']}").json()
    assert refreshed["execution"]["deal_id"] == deal["id"]
    assert len(refreshed["calculations"]) == 1
    assert product_client.get("/api/products").json() == []


def test_booking_depuis_un_indicatif_reutilise_exactement_son_product(product_client):
    pricing_input = _pricing_input()
    indicative_response = product_client.post("/api/indicatives", json={
        "product_name": "Autocall à documenter",
        "pricing_input": pricing_input,
        "script_snapshot": pricing_input["script"],
        "underlyings": pricing_input["underlyings"],
        "devise": "EUR",
    })
    assert indicative_response.status_code == 201, indicative_response.text
    indicative = indicative_response.json()
    receipt = signed_receipt(
        build_pricing_receipt(PricingRequest.model_validate(pricing_input), 0.9825),
        secret=receipt_signing_secret(), result={"price": 0.9825},
    )

    response = product_client.post("/api/deals", json={
        "indicative_id": indicative["id"],
        "sens": "vente", "contrepartie": "Banque Test", "counterparty_id": 1, "devise": "EUR",
        "nominal": 1_000_000, "fair_value": 98.25, "price_traded": 98.20,
        "trade_date": "2026-09-14", "strike_date": "2026-09-14",
        "value_date": "2026-09-16", "maturity_date": "2027-09-14",
        "payment_date": "2027-09-16", "T": 1.0,
        "underlyings": [{"name": "SX5E", "ticker": "^STOXX50E", "ccy": "EUR"}],
        "observation_times": [1.0], "script_snapshot": pricing_input["script"],
        "market_snapshot": {}, "pricing_receipt": receipt,
        "transaction_format": "EMTN", "instrument_family": "NOTE",
    })
    assert response.status_code == 201, response.text
    deal = response.json()
    assert deal["product_id"] == indicative["product_id"]
    products = product_client.session.exec(select(ProductRecord)).all()
    assert len(products) == 1
    refreshed = product_client.get(f"/api/products/{deal['product_id']}").json()
    assert refreshed["execution"]["deal_id"] == deal["id"]
    assert refreshed["indicatives"][0]["status"] == "converti"


def test_booking_direct_refuse_un_recu_non_signe(product_client):
    pricing_input = _pricing_input()
    unsigned_receipt = build_pricing_receipt(
        PricingRequest.model_validate(pricing_input), 0.9825)
    product = _create(product_client, key="product-for-unsigned-booking")
    response = product_client.post("/api/deals", json={
        "product_id": product["product_id"],
        "product_terms_version": product["terms_version"],
        "sens": "vente", "contrepartie": "Banque Test", "counterparty_id": 1, "devise": "EUR",
        "nominal": 1_000_000, "fair_value": 98.25, "price_traded": 98.20,
        "trade_date": "2026-09-14", "strike_date": "2026-09-14",
        "value_date": "2026-09-16", "maturity_date": "2027-09-14",
        "payment_date": "2027-09-16", "T": 1.0,
        "underlyings": [{"name": "SX5E", "ticker": "^STOXX50E", "ccy": "EUR"}],
        "observation_times": [1.0], "script_snapshot": pricing_input["script"],
        "market_snapshot": {}, "pricing_receipt": unsigned_receipt,
    })
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "PRODUCT_PRICING_RECEIPT_INVALID"
    assert product_client.session.exec(select(Deal)).all() == []


def test_kid_et_emt_s_attachent_directement_au_product(product_client):
    product = _create(product_client, key="product-for-documents")
    kid = product_client.post("/api/kid/save", json={
        "product_id": product["product_id"],
        "calculation_receipt": _kid_evidence(product_client, product['product_id']),
        "product_terms_version": product["terms_version"],
        "product_title": product["name"],
        "sri": 4, "mrm": 4, "crm": 2, "vev": 0.15, "T_rhp": 1.0,
        "horizons": [], "costs": {},
    })
    assert kid.status_code == 201, kid.text
    assert kid.json()["product_id"] == product["product_id"]

    emt = product_client.post("/api/emt/save", json={
        "product_id": product["product_id"],
        "product_terms_version": product["terms_version"],
        "product_title": product["name"],
        "sri": 4, "mrm": 4, "crm": 2, "T_rhp": 1.0,
        "capital_tier": "indetermine", "capital_label": "Non garanti",
        "knowledge_tier": "avance", "knowledge_label": "Client averti",
        "risk_tolerance": "Perte en capital", "objective": "Croissance",
    })
    assert emt.status_code == 201, emt.text
    assert emt.json()["product_id"] == product["product_id"]

    refreshed = product_client.get(f"/api/products/{product['product_id']}").json()
    assert [document["kind"] for document in refreshed["documents"]] == ["KID", "EMT"]
    assert refreshed["revision"] == 3


def test_calcul_emt_prend_les_termes_du_product_comme_autorite(product_client):
    product = _create(product_client, key="product-for-emt-compute")
    request = _pricing_input(
        script="# Corps client divergent\nAT MATURITY\n  PAY 0.5\n",
        T=2.0,
        maturity_date="2028-09-14",
    )
    request.update({
        "product_id": product["product_id"],
        "product_terms_version": product["terms_version"],
        "sri": 4, "mrm": 4, "crm": 2,
    })
    response = product_client.post("/api/emt/compute", json=request)
    assert response.status_code == 200, response.text
    assert response.json()["T_rhp"] == pytest.approx(product["terms"]["T"])


def test_document_product_est_telechargeable_et_historique(product_client):
    product = _create(product_client, key="product-for-upload")
    response = product_client.post(
        "/api/documents",
        params={
            "title": "Term sheet",
            "doc_type": "termsheet_indicatif",
            "product_id": product["product_id"],
            "product_terms_version": product["terms_version"],
        },
        files={"file": ("term-sheet.pdf", b"document-test", "application/pdf")},
    )
    assert response.status_code == 201, response.text
    document = response.json()
    assert document["product_id"] == product["product_id"]
    assert product_client.get(
        f"/api/documents/{document['id']}/download").content == b"document-test"
    assert product_client.delete(f"/api/documents/{document['id']}").status_code == 409

    refreshed = product_client.get(f"/api/products/{product['product_id']}").json()
    assert refreshed["documents"][-1]["kind"] == "DOCUMENT"


def _book_for_final_terms(client, *, level=4162.5):
    pricing_input = _pricing_input()
    receipt = signed_receipt(build_pricing_receipt(PricingRequest.model_validate(pricing_input), 0.9825),
                             secret=receipt_signing_secret(), result={"price": 0.9825})
    response = client.post("/api/deals", json={
        "sens": "vente", "contrepartie": "Banque Test", "counterparty_id": 1, "devise": "EUR",
        "nominal": 1_000_000, "fair_value": 98.25, "price_traded": 98.20,
        "trade_date": "2026-09-14", "strike_date": "2026-09-14", "value_date": "2026-09-16",
        "maturity_date": "2027-09-14", "payment_date": "2027-09-16", "T": 1.0,
        "underlyings": [{"name": "SX5E", "ticker": "^STOXX50E", "ccy": "EUR", "s0_abs": level}],
        "observation_times": [1.0], "script_snapshot": pricing_input["script"],
        "market_snapshot": {}, "pricing_receipt": receipt,
        "transaction_format": "EMTN", "instrument_family": "NOTE",
    })
    assert response.status_code == 201, response.text
    deal = response.json()
    return deal, {"deal_id": deal["id"], "expected_contract_version": deal["contract_version"],
                  "expected_product_terms_version": deal["product_terms_version"]}


def test_final_terms_pins_booking_pdf_and_versions(product_client, monkeypatch):
    from reportlab import rl_config
    from backend.app.api import deals
    from backend.tests.test_economic_amendments import approved, DECISION

    monkeypatch.setattr(rl_config, "pageCompression", 0)
    deal, request = _book_for_final_terms(product_client)
    endpoint = "/api/documents/final-terms"
    response = product_client.post(endpoint, json=request)
    assert response.status_code == 200, response.text
    v1 = response.json()
    url = f"/api/documents/{v1['id']}/download"
    assert v1["doc_type"] == "termsheet_final" and v1["product_id"] == deal["product_id"]
    assert v1["metadata"]["contract_version"] == 1
    assert v1["product_terms_version"] == request["expected_product_terms_version"]
    assert product_client.post(endpoint, json=request).json()["id"] == v1["id"]
    assert product_client.get("/api/documents?asset=equity").json() == [v1]
    pdf1 = product_client.get(url)
    assert pdf1.headers["content-type"] == "application/pdf"
    assert pdf1.content.startswith(b"%PDF-")
    assert sha256(pdf1.content).hexdigest() == v1["metadata"]["pdf_sha256"]
    for text_pdf in (b"Banque Test", b"4 162,5", b"98,2 %", b"14/09/2027", b"PAY 1"):
        assert text_pdf in pdf1.content
    assert b"98,25" not in pdf1.content  # The internal fair value is not a term.
    assert product_client.delete(f"/api/documents/{v1['id']}").status_code == 409

    session = product_client.session
    user = product_client.current["user"]
    user.role = "admin"
    session.add(user)
    session.commit()
    booked = session.get(Deal, deal["id"])
    request_id = approved(session, booked, user)
    amended = deals.apply_amendment(booked.id, request_id, DECISION, user, session)["deal"]
    assert amended["contract_version"] == 2
    assert product_client.post(endpoint, json=request).status_code == 409
    request.update(expected_contract_version=2, expected_product_terms_version=amended["product_terms_version"])
    latest = product_client.post(endpoint, json=request)
    assert latest.status_code == 200, latest.text
    v2 = latest.json()
    assert v2["id"] != v1["id"] and "Deal v2" in v2["title"]
    assert product_client.get(url).content == pdf1.content
    assert b"1 400 000" in product_client.get(f"/api/documents/{v2['id']}/download").content
    audits = session.exec(select(AuditEvent).where(AuditEvent.action == "PRODUCT_FINAL_TERMS_RETAINED")).all()
    assert len(audits) == 2


def test_final_terms_checks_access_and_refuses_tampered_archive(product_client, tmp_path):
    deal, request = _book_for_final_terms(product_client)
    endpoint = "/api/documents/final-terms"
    assert product_client.post(endpoint, json={**request, "expected_product_terms_version": 9}).status_code == 409
    response = product_client.post(endpoint, json=request)
    assert response.status_code == 200, response.text
    document_id = response.json()["id"]
    url = f"/api/documents/{document_id}/download"

    product_client.current["user"] = product_client.users["bob"]
    assert product_client.post(endpoint, json=request).status_code == 404
    assert product_client.get(url).status_code == 404
    assert product_client.get("/api/documents", params={"deal_id": deal["id"]}).json() == []

    alice = product_client.users["alice"]
    alice.role = "checker"
    product_client.current["user"] = alice
    assert product_client.post(endpoint, json=request).status_code == 403
    assert product_client.get(url).status_code == 200

    stored = product_client.session.get(Document, document_id)
    (tmp_path / "documents" / stored.file_path).write_bytes(b"%PDF-tampered")
    assert product_client.get(url).status_code == 409


def test_final_terms_with_missing_initial_level_keeps_library_empty(product_client):
    _, request = _book_for_final_terms(product_client, level=None)
    response = product_client.post("/api/documents/final-terms", json=request)
    assert response.status_code == 422, response.text
    assert "niveau initial" in response.json()["detail"]
    assert product_client.get("/api/documents").json() == []


def test_final_terms_fixes_only_the_governed_strike_and_keeps_old_pdf(product_client, monkeypatch):
    from backend.app.api import documents
    from reportlab import rl_config

    monkeypatch.setattr(documents, "business_today", lambda: date(2026, 9, 20))
    monkeypatch.setattr(rl_config, "pageCompression", 0)
    deal, request = _book_for_final_terms(product_client, level=None)
    session = product_client.session
    event = session.exec(select(DealEvent).where(DealEvent.deal_id == deal["id"], DealEvent.t_years == 0)).one()

    def official_version(version, level, status, previous=None):
        value = json.dumps({"SX5E": level})
        proof = str(version) * 64
        row = OfficialFixingVersion(
            deal_id=deal["id"], deal_event_id=event.id, version=version, status=status,
            supersedes_id=previous, spots_json=value, provider="TEST", source_type="EXCHANGE",
            external_reference=f"OFFICIAL-{version}", observed_at=datetime(2026, 9, 14, 17),
            venue="Exchange", calendar="XPAR", timezone="Europe/Paris", evidence_sha256="e" * 64,
            record_sha256=proof, capture_reason="Cours officiel de recette", entered_by=1,
        )
        session.add(row)
        session.flush()
        event.status = "observé"
        event.fixing_status = status
        event.spots_json = value
        event.current_fixing_version_id = row.id
        event.fixing_record_sha256 = proof
        session.add(event)
        session.commit()
        return row.id

    endpoint = "/api/documents/final-terms"
    pending = official_version(1, 4150, "RECEIVED")
    assert product_client.post(endpoint, json=request).status_code == 409
    assert product_client.get("/api/documents").json() == []

    fixed = official_version(2, 4162.5, "VALIDATED", pending)
    initial = product_client.post(endpoint, json=request)
    assert initial.status_code == 200, initial.text
    v2 = initial.json()
    proof = v2["metadata"]["initial_fixing"]
    assert (proof["version_id"], proof["version"], proof["event_date"]) == (fixed, 2, "2026-09-14")
    old_url = f"/api/documents/{v2['id']}/download"
    pdf2 = product_client.get(old_url).content
    assert b"4 162,5" in pdf2 and b"Fixing officiel du 14/09/2026" in pdf2

    official_version(3, 4172, "APPLIED", fixed)
    updated = product_client.post(endpoint, json=request)
    assert updated.status_code == 200, updated.text
    v3 = updated.json()
    assert v3["id"] != v2["id"] and "Fixing v3" in v3["title"]
    assert b"4 172" in product_client.get(f"/api/documents/{v3['id']}/download").content
    assert product_client.get(old_url).content == pdf2


def test_migration_pose_une_protection_sql_sur_les_versions(product_client):
    from backend.app.db.product_migrations import migrate_product_links

    migrate_product_links(product_client.session.connection())
    product_client.session.commit()
    _create(product_client, key="immutable-product")
    with pytest.raises(Exception, match="Historique produit immuable"):
        product_client.session.execute(text(
            "UPDATE product_terms_versions SET reason='réécrit' WHERE id=1"))
        product_client.session.commit()
    product_client.session.rollback()
