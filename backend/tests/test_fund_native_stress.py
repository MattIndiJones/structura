"""Replay signed synthetic rates and credit archives through the fund stress API."""

from datetime import timedelta
from math import exp, fsum

import pytest
from sqlmodel import Session

from backend.app.core.product.credit_pilot import benchmark_terms, case_cutoff
from backend.app.core.product.models import Product
from backend.app.core.product.native_schedule import resolve_native_schedule
from backend.app.core.product.rates_pilot import pilot_market, pilot_terms
from backend.app.core.valuation_context import canonical_json, json_transport_fingerprint
from backend.app.db.fund_models import FundRun
from backend.app.db.models import ValuationRun
from backend.app.services import fund_stress
from backend.app.services import native_template_deal_valuation as native
from backend.tests.test_fund_stress import _close, _simulate, desk  # noqa: F401


def _native_close(desk, family, *, late_archive=False):
    case = "A" if family == "rates" else "INITIAL-DATED"
    terms = pilot_terms()[0] if family == "rates" else benchmark_terms("CDS", case)
    _, rates_cutoff = pilot_market("A")
    cutoff = rates_cutoff if family == "rates" else case_cutoff(case)
    day = cutoff.date()
    schedule = resolve_native_schedule(terms, product_id=1, terms_version=1).schedule
    product = Product(product_id=1, terms=terms, terms_version=1, native_schedule=schedule,
                      intent={"nominal": 1_000_000, "side": "BUY"})
    context = native._FrozenMtm(deal_id=desk.deal, contract_version=1, product=product,
                                booking={"initial_settlement_eur": -100}, case=case, cutoff=cutoff, facts=(),
                                assumptions=native.NativeCreditAssumptions(), engine_fingerprint=native._engine(family))
    result = native._calculate(context)
    frozen, value = context.model_dump(mode="json"), result.model_dump(mode="json")
    with Session(desk.engine) as session:
        archive = ValuationRun(deal_id=desk.deal, user_id=desk.user, contract_version=1, run_type=native.RUN_TYPE,
                              engine_fingerprint=context.engine_fingerprint, context_json=canonical_json(frozen),
                              context_hash=json_transport_fingerprint(frozen), result_json=canonical_json(value),
                              diagnostics_json=canonical_json({"result_fingerprint": json_transport_fingerprint(value)}))
        session.add(archive)
        session.flush()
        position = {"kind": "DEAL", "instrument": terms.instrument_type, "deal_id": desk.deal,
                    "position_key": f"deal:{desk.deal}", "portfolio_id": desk.pockets[0], "currency": "EUR",
                    "quantity": product.intent.nominal, "mtm": None, "reference": "Témoin natif",
                    "internal_evidence": {"native_archive_ids": [archive.id], "contract_version": 1}}
        snapshot = {"as_of": day.isoformat(), "currency": "EUR", "positions": [position],
                    "market_cutoff": (cutoff - timedelta(minutes=1) if late_archive else cutoff).isoformat(),
                    "portfolios": [{"id": desk.pockets[0], "name": "Recette native"}], "totals": {"nav": None}}
        run = FundRun(fund_id=desk.fund, as_of_date=day, scope_key=day.isoformat(), status="COMPLETE",
                      context_hash=f"native-stress-witness-{late_archive}", result_json=canonical_json(snapshot),
                      context_json=canonical_json({"native_archive_id": archive.id}), created_by=desk.user)
        session.add(run)
        session.commit()
        return f"/api/funds/{desk.fund}/runs/{run.id}/stress-scenarios", product, result


def test_fund_frn_stress_matches_discounted_flows_and_leaves_official_pnl_unavailable(desk):
    path, product, original = _native_close(desk, "rates")
    capabilities = desk.client.get(path).json()["native_risk"]
    assert capabilities["rates"]["positions"] == capabilities["rates"]["archived_positions"] == 1
    assert capabilities["market_quality"] == "synthetic"
    assert "native_scenario" not in _simulate(desk, path)["positions"][0]

    shock = 25.0
    response = _simulate(desk, path, rates_curve_bps=shock)
    position, = response["positions"]
    scenario = position["native_scenario"]
    assert scenario["status"] == "REPRICED" and scenario["currency"] == "EUR"
    assert scenario["base_mtm"] == pytest.approx(original.economic_dirty_pv_eur, abs=0.005)
    assert scenario["evidence"]["replay_difference"] == pytest.approx(0, abs=0.005)
    assert position["pnl"] is None and response["totals"]["pnl"] is None
    market = original.context.market
    day = market.valuation_date
    leg = next(leg for leg in product.native_schedule.legs if leg.kind == "floating_coupon")
    principal = next(event.date for leg in product.native_schedule.legs if leg.kind == "principal" for event in leg.events)
    shock_fraction = shock / 10_000

    def discount(date):
        return market.discount.factor_at(date) * exp(-shock_fraction * (date - day).days / 365)

    expected = [product.intent.nominal * discount(principal)]
    for period in leg.periods:
        start, end = period.projection_start, period.projection_end
        ratio = market.projection.factor_at(start) / market.projection.factor_at(end)
        ratio *= exp(shock_fraction * (end - start).days / 365)
        margin = product.terms.floating_leg.margin_bps / 10_000
        expected.append(product.intent.nominal * (ratio - 1 + margin * period.year_fraction) * discount(period.payment_date))
    assert scenario["stressed_mtm"] == pytest.approx(fsum(expected), abs=0.005)
    assert scenario["pnl"] == pytest.approx(scenario["stressed_mtm"] - scenario["base_mtm"], abs=0.005)
    assert desk.client.post(path, json={"rates_curve_bps": 501}).status_code == 422
    assert desk.client.post(path, json={"credit_spread_bps": 1}).status_code == 422


def test_fund_cds_spread_stress_matches_archived_cs01_and_rejects_late_evidence(desk):
    path, _, original = _native_close(desk, "credit")
    assert "native_scenario" not in _simulate(desk, path)["positions"][0]
    scenario = _simulate(desk, path, credit_spread_bps=1)["positions"][0]["native_scenario"]
    cs01 = next(item.value for item in original.result.sensitivities if item.key == "cs01")
    assert scenario["pnl"] == pytest.approx(cs01, abs=0.005)
    assert scenario["evidence"]["replay_difference"] == pytest.approx(0, abs=0.005)
    assert scenario["evidence"]["method"] == "PARALLEL_PAR_SPREADS_REBOOTSTRAPPED"
    floor = _simulate(desk, path, credit_spread_bps=-500)["positions"][0]["native_scenario"]
    assert floor["status"] == "UNAVAILABLE" and floor["pnl"] is None

    late_path, _, _ = _native_close(desk, "credit", late_archive=True)
    refused = _simulate(desk, late_path, credit_spread_bps=1)["positions"][0]["native_scenario"]
    assert refused["status"] == "UNAVAILABLE" and refused["pnl"] is None


def test_equity_shock_keeps_compatible_reference_when_no_native_shock_is_requested(desk, monkeypatch):
    def forbidden(*_args):
        pytest.fail("Aucun rejeu natif requis pour un choc actions seul.")

    def with_native_label(snapshot):
        snapshot["positions"][0]["instrument"] = "FRN"

    monkeypatch.setattr(fund_stress, "native_position_stress", forbidden)
    path = _close(desk, prepare_snapshot=with_native_label)
    shock = _simulate(desk, path, spot_pct=-10)
    assert shock["positions"][0]["pnl"] == pytest.approx(-150)
    assert "native_scenario" not in shock["positions"][0]
