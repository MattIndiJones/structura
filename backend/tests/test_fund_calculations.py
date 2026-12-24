"""Reconcile economic positions, cash, risk and immutable publications."""
from datetime import date, datetime, timedelta, timezone
import json

from fastapi import HTTPException
import pandas as pd
import pytest
from sqlmodel import Session

from backend.app.api.fund_contracts import SettlementEntry
from backend.app.api.fund_movements import post_settlement
from backend.app.core import amc_prices
from backend.app.core.lifecycle_controls import official_input_hash
from backend.app.db.fund_models import (
    Fund, FundCashMovement, FundDealAllocation, FundEquityTrade, FundExternalMark, FundPortfolioLink,
)
from backend.app.db.models import (
    Deal, DealEvent, Entity, LifecycleProposal, OfficialFixingVersion, Portfolio, User, ValuationRun,
)
from backend.app.services import fund_calculations, fund_marks, market_data
from backend.app.services.fund_calculations import publish_fund_run, run_fund_process
from backend.app.services.fund_marks import json_dict
from backend.app.services.fund_terminal import recover_terminal_settlements


DAY = date(2026, 2, 24)
NEXT = date(2026, 2, 25)


@pytest.fixture
def book(moteur_integre):
    with Session(moteur_integre) as session:
        entity = Entity(name="Pilot")
        session.add(entity)
        session.flush()
        user = User(username="pilot", password_hash="fixture", email="pilot@example.test",
                    role="admin", entity_id=entity.id)
        session.add(user)
        session.flush()
        fund = Fund(entity_id=entity.id, owner_id=user.id, name="Pilot", currency="EUR",
                    timezone="Europe/Paris", cutoff_time="18:00")
        stock = Portfolio(name="Stocks", user_id=user.id, entity_id=entity.id)
        hedge = Portfolio(name="Hedges", user_id=user.id, entity_id=entity.id)
        session.add_all((fund, stock, hedge))
        session.flush()
        for pocket in stock, hedge:
            session.add(FundPortfolioLink(fund_id=fund.id, portfolio_id=pocket.id,
                                          effective_date=DAY, created_by=user.id))
            session.add(FundCashMovement(fund_id=fund.id, portfolio_id=pocket.id, currency="EUR",
                                         amount=1000, kind="OPENING", effective_date=DAY,
                                         reference="Opening balance", request_key=f"opening:{pocket.id}",
                                         created_by=user.id))
        session.commit()
        yield session, fund, stock, hedge, user.id


def _process(book, day=DAY, portfolio_id=None, **options):
    session, fund, _, _, actor_id = book
    return run_fund_process(session, fund, actor_id, day, portfolio_id, **options)


def _publish(book, run):
    session, fund, _, _, actor_id = book
    return publish_fund_run(session, fund, run, actor_id)


def test_equity_pending_and_confirmed_settlement_never_change_nav_twice(book, monkeypatch):
    observations = pd.Series([53.0, 53.0], index=pd.DatetimeIndex([DAY, NEXT]))
    monkeypatch.setattr(fund_marks, "local_history",
                        lambda *_: (observations, {"currency": "EUR", "provider": "FIXTURE"}))
    session, fund, stock, _, actor_id = book
    trade = FundEquityTrade(fund_id=fund.id, portfolio_id=stock.id, ticker="ABC.PA",
                            instrument_name="Primary", currency="EUR", side="BUY", quantity=10,
                            unit_price=50, fees=1, trade_date=DAY, settlement_date=NEXT, broker="Fixture",
                            external_reference="trade-1", request_key="trade-1", created_by=actor_id)
    session.add(trade)
    session.add(FundExternalMark(fund_id=fund.id, portfolio_id=stock.id, position_key="equity:ABC.PA",
                                 value=51, unit="per_share", currency="EUR", source="Fixture",
                                 quote_type="MID", as_of_date=DAY, observed_at=datetime(2026, 2, 24, 16),
                                 request_key="external-abc", created_by=actor_id))
    session.commit()
    before = _process(book)
    assert before.status == "COMPLETE"
    initial = json_dict(before.result_json)
    assert initial["totals"]["nav"] == pytest.approx(2029.0)
    assert initial["totals"]["confirmed_cash"] == pytest.approx(2000.0)
    assert initial["totals"]["external_nav"] == pytest.approx(2009.0)
    assert initial["risk_by_factor"][0]["net"] == pytest.approx(5.3)
    assert initial["scenarios"][0]["net"] == pytest.approx(-53)
    assert _process(book).id == before.id
    _publish(book, before)

    session.add(FundCashMovement(fund_id=fund.id, portfolio_id=stock.id, currency="EUR",
                                 amount=-501, kind="SETTLEMENT", effective_date=NEXT, reference="Cash confirmation",
                                 request_key="settled-1", equity_trade_id=trade.id, created_by=actor_id))
    session.commit()
    after = _process(book, NEXT)
    snapshot = json_dict(after.result_json)
    assert snapshot["totals"]["nav"] == pytest.approx(2029.0)
    assert snapshot["totals"]["confirmed_cash"] == pytest.approx(1499.0)
    assert snapshot["totals"]["pnl"] == pytest.approx(0.0)
    assert snapshot["totals"]["external_nav"] is None


def test_transfers_neutralize_pocket_pnl_and_consolidated_nav(book):
    session, fund, stock, hedge, actor_id = book
    initial_fund = _process(book)
    _publish(book, initial_fund)
    _process(book, portfolio_id=stock.id)
    _process(book, portfolio_id=hedge.id)
    for pocket, amount in ((stock, -125), (hedge, 125)):
        session.add(FundCashMovement(fund_id=fund.id, portfolio_id=pocket.id, currency="EUR",
                                     amount=amount, kind="TRANSFER", effective_date=NEXT,
                                     reference="Between pockets", transfer_key="transfer-1",
                                     request_key=f"transfer-1:{pocket.id}", created_by=actor_id))
    session.commit()
    assert json_dict(_process(book, NEXT).result_json)["totals"]["pnl"] == 0
    snapshot = json_dict(_process(book, NEXT, portfolio_id=stock.id).result_json)
    assert snapshot["totals"]["confirmed_cash"] == 875
    assert snapshot["totals"]["pnl"] == 0


def test_reopening_a_completed_run_creates_a_frozen_version(book):
    first = _process(book)
    first_version = _publish(book, first)
    second = _process(book, refresh=True)
    second_version = _publish(book, second)
    assert first.context_hash == second.context_hash and first.id != second.id
    assert (first.attempt, second.attempt) == (1, 2)
    assert json_dict(first.result_json) == json_dict(second.result_json)
    assert (first_version.version, second_version.version) == (1, 2)
    assert second_version.supersedes_id == first_version.id


def test_publication_requires_a_snapshot_after_fund_cutoff(book, monkeypatch):
    monkeypatch.setattr(fund_calculations, "business_now", lambda: datetime(2026, 2, 24, 16, tzinfo=timezone.utc))
    preview = _process(book)
    with pytest.raises(ValueError, match="heure d’arrêté"):
        _publish(book, preview)
    monkeypatch.setattr(fund_calculations, "business_now", lambda: datetime(2026, 2, 24, 17, tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="Relancez la clôture"):
        _publish(book, preview)
    close = _process(book)
    assert close.context_hash != preview.context_hash
    assert _publish(book, close).run_id == close.id


def test_missing_equity_mark_blocks_internal_nav_even_with_external_mark(book, monkeypatch):
    monkeypatch.setattr(fund_marks, "local_history", lambda *_: (None, {}))
    monkeypatch.setattr(market_data, "load_hist_prices", lambda *_, **__: pytest.fail("Téléchargement implicite"))
    session, fund, stock, _, actor_id = book
    session.add(FundEquityTrade(fund_id=fund.id, portfolio_id=stock.id, ticker="ABC.PA",
                                instrument_name="Primary", currency="EUR", side="BUY", quantity=1,
                                unit_price=50, trade_date=DAY, settlement_date=NEXT, broker="Fixture",
                                external_reference="trade-1", request_key="trade-1", created_by=actor_id))
    session.add(FundExternalMark(fund_id=fund.id, portfolio_id=stock.id, position_key="equity:ABC.PA",
                                 value=51, unit="per_share", currency="EUR", source="Fixture",
                                 quote_type="MID", as_of_date=DAY, observed_at=datetime(2026, 2, 24, 16),
                                 request_key="external-abc", created_by=actor_id))
    session.commit()
    run = _process(book)
    result = json_dict(run.result_json)
    assert result["totals"]["nav"] is None
    assert result["totals"]["external_nav"] == 2001
    assert result["positions"][0]["external_mtm"] == 51
    assert result["scenarios"][0]["status"] == "UNAVAILABLE"
    with pytest.raises(ValueError, match="bloquants"):
        _publish(book, run)


def test_equity_cutoff_and_revision_preserve_publication(book, monkeypatch):
    session, fund, stock, _, actor_id = book
    before_day = DAY - timedelta(days=1)
    series = pd.Series([50.0, 60.0], index=pd.DatetimeIndex([before_day, DAY]))
    source = {"currency": "EUR", "provider": "FIXTURE", "snapshot": "fixture-v1"}
    monkeypatch.setattr(fund_marks, "local_history", lambda *_: (series, source))
    session.add(FundEquityTrade(fund_id=fund.id, portfolio_id=stock.id, ticker="ABC.PA",
                                instrument_name="Primary", currency="EUR", side="BUY", quantity=2,
                                unit_price=50, trade_date=DAY, settlement_date=NEXT, broker="Fixture",
                                external_reference="cutoff-equity", request_key="cutoff-equity", created_by=actor_id))
    session.commit()
    monkeypatch.setattr(fund_calculations, "business_now", lambda: datetime(2026, 2, 24, 16, tzinfo=timezone.utc))
    preview = _process(book)
    position = json_dict(preview.result_json)["positions"][0]
    assert position["mtm"] == 100
    assert position["internal_evidence"]["observation_date"] == before_day.isoformat()

    monkeypatch.setattr(fund_calculations, "business_now", lambda: datetime(2026, 2, 25, 16, tzinfo=timezone.utc))
    source["published_at"] = "2026-02-24T17:15:00Z"
    late = _process(book)
    position = json_dict(late.result_json)["positions"][0]
    assert position["mtm"] == 100
    assert position["internal_evidence"]["rejected_at_cutoff"][DAY.isoformat()]["observed_at"] == (
        "2026-02-24T17:15:00+00:00")
    source["published_at"] = "2026-02-24T16:45:00Z"
    first = _process(book)
    frozen = first.result_json
    assert json_dict(frozen)["positions"][0]["mtm"] == 120
    assert _publish(book, first).version == 1

    series.loc[pd.Timestamp(DAY)] = 62
    source["snapshot"] = "fixture-v2"
    changed = _process(book)
    assert changed.context_hash != first.context_hash
    assert json_dict(changed.result_json)["positions"][0]["mtm"] == 124
    assert first.result_json == frozen
    assert _publish(book, first).version == 1
    assert _publish(book, changed).version == 2


def test_daily_fx_is_pinned_before_cutoff_without_download(book, monkeypatch, tmp_path):
    session, fund, stock, _, actor_id = book
    monkeypatch.setattr(amc_prices, "_FX_STORE", tmp_path)
    monkeypatch.setattr(amc_prices, "get_fx_series", lambda *_a, **_kw: pytest.fail("Téléchargement implicite"))
    session.add(FundCashMovement(fund_id=fund.id, portfolio_id=stock.id, currency="USD", amount=100,
                                 kind="DEPOSIT", effective_date=DAY, reference="USD",
                                 request_key="fx-cutoff", created_by=actor_id))
    session.commit()
    rates = pd.DataFrame({"rate": [0.9, 1.2]}, index=pd.DatetimeIndex([DAY - timedelta(days=1), DAY]))
    rates.to_parquet(tmp_path / "USDEUR.parquet")
    first = _process(book)
    snapshot = json_dict(first.result_json)
    assert snapshot["totals"]["nav"] == pytest.approx(2090)
    assert snapshot["fx"]["USD"]["cutoff_basis"] == "UTC_DAY_END"
    assert json_dict(first.context_json)["market_inputs"]["fx"]["USD"] == snapshot["fx"]["USD"]
    _publish(book, first)

    rates.loc[rates.index[0], "rate"] = 0.95
    rates.to_parquet(tmp_path / "USDEUR.parquet")
    changed = _process(book)
    assert changed.id != first.id
    assert json_dict(changed.result_json)["totals"]["nav"] == pytest.approx(2095)
    rates.iloc[1:].to_parquet(tmp_path / "USDEUR.parquet")
    missing = _process(book)
    assert json_dict(missing.result_json)["totals"]["nav"] is None


def test_archive_uses_observation_time_instead_of_calculation_time(book):
    session, fund, _, _, actor_id = book
    deal = Deal(reference="Time evidence", user_id=actor_id, entity_id=fund.entity_id)
    session.add(deal)
    session.flush()
    previous_id = None
    for calculation_day, stamp in ((26, "16:45"), (27, "17:15")):
        payload = {"valuation_date": DAY.isoformat(), "mtm": 0.99, "market_used": {"data": {
            "contractual_history": {"effective_dates": {"ABC.PA": DAY.isoformat()},
                                    "observed_at": f"2026-02-24T{stamp}:00Z"},
        }}}
        run = ValuationRun(deal_id=deal.id, user_id=actor_id, run_type="MTM", contract_version=deal.contract_version,
                           context_hash=f"archive-{calculation_day}", created_at=datetime(2026, 2, calculation_day),
                           result_json=json.dumps(payload))
        session.add(run)
        session.flush()
        if previous_id is None:
            previous_id = run.id
    close = fund_marks.FundMarks(session, fund.id, "EUR", DAY, fund_calculations.fund_cutoff(fund, DAY),
                                  {deal.id}, set())
    matched, _ = close.matching_run(deal, "MTM")
    assert matched.id == previous_id


def test_recalled_unpaid_note_leaves_risk_and_retains_issuer_receivable(book):
    session, fund, stock, _, actor_id = book
    deal = Deal(reference="RECALL-01", user_id=actor_id, entity_id=fund.entity_id,
                status="callé", sens="vente", nominal=1000, devise="EUR", price_traded=100,
                contrepartie="Émetteur test", trade_date=DAY.isoformat(), value_date=DAY.isoformat(),
                payment_date=NEXT.isoformat(), settlement_date=NEXT.isoformat(),
                settlement_amount=1.10, realized_payout=1.15)
    session.add(deal)
    session.flush()
    session.add(FundDealAllocation(fund_id=fund.id, portfolio_id=stock.id, deal_id=deal.id,
                                   effective_date=DAY, created_by=actor_id))
    session.add(DealEvent(deal_id=deal.id, event_date=NEXT.isoformat(), status="callé"))
    session.add(FundCashMovement(fund_id=fund.id, portfolio_id=stock.id, currency="EUR",
                                 amount=-1000, kind="SETTLEMENT", effective_date=DAY,
                                 reference="Purchase settled", request_key="recall-principal",
                                 deal_id=deal.id, created_by=actor_id))
    session.commit()
    run = _process(book, NEXT)
    assert run.status == "COMPLETE"
    snapshot = json_dict(run.result_json)
    assert snapshot["positions"] == []
    assert snapshot["coverage"]["risk_eligible"] == 0
    assert snapshot["concentrations"][0]["settlement_receivable"] == pytest.approx(1150.0)
    assert snapshot["totals"]["nav"] == pytest.approx(2150.0)
    third_day = date(2026, 2, 26)
    session.add(FundCashMovement(fund_id=fund.id, portfolio_id=stock.id, currency="EUR",
                                 amount=500, kind="REDEMPTION", effective_date=third_day,
                                 reference="Partial repayment", request_key="recall-partial",
                                 deal_id=deal.id, created_by=actor_id))
    session.commit()
    paid = json_dict(_process(book, third_day).result_json)
    assert paid["concentrations"][0]["settlement_receivable"] == pytest.approx(650.0)
    assert paid["totals"]["confirmed_cash"] == pytest.approx(1500.0)
    assert paid["totals"]["nav"] == pytest.approx(2150.0)


@pytest.mark.parametrize("outcome,fraction,valid_hash,valid_date,projected", [
    ("callé", 1.10, True, True, False), ("final", 0.70, True, True, False), ("ki", 0.0, True, True, False),
    ("final", 0.70, False, True, False), ("final", 0.70, True, False, False),
    ("final", 0.70, True, False, True), ("final", 0.70, False, True, True),
])
def test_legacy_terminal_settlement_uses_only_the_applied_official_payoff(
        book, outcome, fraction, valid_hash, valid_date, projected):
    session, fund, stock, _, actor_id = book
    maturity = date(2026, 12, 30) if outcome == "callé" else NEXT if valid_date else DAY
    deal = Deal(reference="TERMINAL-LEGACY", user_id=actor_id, entity_id=fund.entity_id,
                status="callé" if outcome == "callé" else "échu", resolution_outcome=outcome,
                sens="vente", nominal=1000, devise="EUR", price_traded=100, trade_date=DAY.isoformat(),
                value_date=DAY.isoformat(), maturity_date=maturity.isoformat(),
                payment_date=(date(2026, 12, 31) if outcome == "callé" else NEXT).isoformat(),
                realized_payout=fraction + 0.05, settlement_amount=fraction if projected else None)
    session.add(deal)
    session.flush()
    session.add(FundDealAllocation(fund_id=fund.id, portfolio_id=stock.id, deal_id=deal.id,
                                   effective_date=DAY, created_by=actor_id))
    session.add(FundCashMovement(fund_id=fund.id, portfolio_id=stock.id, currency="EUR", amount=-1000,
                                 kind="SETTLEMENT", effective_date=DAY, reference="Purchase settled",
                                 request_key="legacy-principal", deal_id=deal.id, created_by=actor_id))
    applied_at = datetime(2026, 2, 26, 10)
    event = DealEvent(deal_id=deal.id, event_index=1, t_years=1.0, event_date=NEXT.isoformat(), status=outcome,
                      fixing_status="APPLIED", data_category="FIXING_OFFICIAL", applied_at=applied_at)
    session.add(event)
    session.flush()
    version = OfficialFixingVersion(
        deal_id=deal.id, deal_event_id=event.id, version=1, status="APPLIED", provider="FIXTURE",
        source_type="USER_DECISION", external_reference="Fixing de recette", observed_at=datetime(2026, 2, 25, 16),
        venue="XPAR", calendar="XPAR", timezone="Europe/Paris", evidence_sha256="fixture",
        record_sha256="fixture", capture_reason="Recette cash", entered_by=actor_id, applied_at=applied_at,
    )
    session.add(version)
    session.flush()
    event.current_fixing_version_id = version.id
    event.fixing_version = version.version
    digest = official_input_hash(deal, [event.model_copy(update={"fixing_status": "VALIDATED"})])
    # Neither the cumulative payout nor the original maturity payment of an autocall is the receivable.
    result = {"outcome": outcome, "event_id": event.id, "event_date": event.event_date,
              "input_kind": "VALIDATED_EVENT_FIXINGS", "realized_payout": deal.realized_payout}
    if outcome == "callé":
        result.update(settlement_amount=fraction, settlement_date=NEXT.isoformat())
    else:
        result["maturity_payout"] = fraction
    proposal = LifecycleProposal(deal_id=deal.id, event_id=event.id, dedup_key="terminal-legacy",
                                 status="APPLIED", proposed_outcome=outcome, applied_at=applied_at,
                                 official_result_json=json.dumps(result),
                                 official_input_hash=digest if valid_hash else "divergent")
    session.add(proposal)
    session.commit()

    late = applied_at.date()
    actor = session.get(User, actor_id)
    payment = SettlementEntry(portfolio_id=stock.id, deal_id=deal.id, kind="REDEMPTION", currency="EUR",
                              amount=max(1000 * fraction, 1), value_date=late, reference="Règlement de recette",
                              request_key="terminal-legacy-payment")
    if not valid_date or (not valid_hash and not projected):
        rejected = json_dict(_process(book, late).result_json)
        assert any(issue["code"] == "REDEMPTION_AMOUNT_MISSING" and issue["blocking"]
                   for issue in rejected["exceptions"])
        assert not any(row["kind"] == "REDEMPTION" for cash in rejected["cash"] for row in cash["obligations"])
        with pytest.raises(HTTPException) as rejection:
            post_settlement(fund.id, payment, actor, session)
        assert rejection.value.status_code == 422
        assert session.get(Deal, deal.id).settlement_amount == (fraction if projected else None)
        return

    with_amount = deal.model_copy(update={"settlement_amount": fraction})
    assert recover_terminal_settlements(session, [with_amount]) == {}
    official = recover_terminal_settlements(session, [with_amount], include_projected=True)
    if valid_hash:
        assert official[deal.id].coupon_cash_flows is None
    else:
        assert official == {}
    inconsistent = with_amount.model_copy(update={"settlement_amount": fraction + 0.1})
    assert recover_terminal_settlements(session, [inconsistent], include_projected=True) == {}

    previous = _process(book, NEXT)
    _publish(book, previous)
    outstanding = _process(book, late)
    before = json_dict(outstanding.result_json)
    projection = json_dict(outstanding.context_json)["deals"][0]
    assert projection["settlement_amount"] == fraction
    if valid_hash:
        assert projection["settlement_date"] == NEXT.isoformat()
        assert projection["settlement_evidence"] == {"proposal_id": proposal.id, "event_id": event.id,
                                                     "official_input_hash": digest}
    assert not any(issue["blocking"] for issue in before["exceptions"])
    redemptions = [row for cash in before["cash"] for row in cash["obligations"] if row["kind"] == "REDEMPTION"]
    if fraction == 0:
        assert redemptions == []
        with pytest.raises(HTTPException, match="dépasse le solde"):
            post_settlement(fund.id, payment, actor, session)
        return

    assert len(redemptions) == 1 and redemptions[0]["overdue"]
    assert redemptions[0]["amount"] == pytest.approx(payment.amount)
    post_settlement(fund.id, payment, actor, session)
    paid = json_dict(_process(book, late).result_json)
    assert paid["totals"]["confirmed_cash"] == pytest.approx(before["totals"]["confirmed_cash"] + payment.amount)
    assert paid["totals"]["pending_cash"] == pytest.approx(50)
    assert paid["totals"]["nav"] == pytest.approx(before["totals"]["nav"])
    assert paid["totals"]["pnl"] == pytest.approx(0)
    assert session.get(Deal, deal.id).settlement_amount == (fraction if projected else None)
