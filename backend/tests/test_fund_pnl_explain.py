"""Arithmetic, evidence limits and scopes for the archived fund explanation."""

import pytest

from backend.app.services.fund_pnl_explain import EFFECTS, ArchivedPnlExplain, _Line, _Mark, _finish


def _equity(quantity, spot, fx):
    return {"quantity": quantity, "instrument": "SAN.PA", "mtm_local": quantity * spot,
            "mtm": quantity * spot * fx, "underlyings": [{"spot": spot}]}


def _row(kind, before, after, *, portfolio=1, key="equity:SAN.PA", cash=0.0, claims=0.0):
    before_mtm, after_mtm = before["mtm"], after["mtm"]
    change = after_mtm - before_mtm
    return {"key": f"{portfolio}:{key}", "position_key": key, "reference": key, "name": key,
            "kind": kind, "portfolio_id": portfolio, "pnl": change + cash + claims,
            "mtm_change": change, "cash_change": cash, "claims_change": claims}


def test_equity_size_and_fx_explain_exact_reported_pnl_when_settlement_is_documented():
    before, after = _equity(10, 100, .8), _equity(12, 110, .9)
    row = _row("EQUITY", before, after, cash=-198)
    line = _Line(row, before, after, .8, .9).explain(None)
    assert line["status"] == "COMPLETE"
    assert line["pnl"] == 190
    assert {factor: line["effects"][factor] for factor in ("spot", "fx", "position_change", "cash", "residual")} == pytest.approx({
        "spot": 90, "fx": 100, "position_change": 198, "cash": -198, "residual": 0,
    })
    assert line["underlyings"][0]["spot"] == 90

    row = _row("EQUITY", before, after)
    without_trading_evidence = _Line(row, before, after, .8, .9).explain(None)
    assert without_trading_evidence["status"] == "PARTIAL"
    assert without_trading_evidence["effects"]["position_change"] is None
    assert without_trading_evidence["effects"]["residual"] == pytest.approx(288)


def test_mark_mismatch_preserves_archived_pnl_without_claiming_market_explanation():
    old, new = {"quantity": 1000, "mtm": 950, "mtm_local": 950}, {"quantity": 1000, "mtm": 980, "mtm_local": 980}
    row = _row("DEAL", old, new, key="deal:3")
    mark_before, mark_after = _Mark(12, 1, .95, {}, 1, False), _Mark(13, 1, .98, {}, 1, False)
    line = _Line(row, old, new, 1.0, 1.0, mark_before, mark_after).explain(lambda *_: {"before": .94, "after": .98})
    assert line["status"] == "PARTIAL"
    assert line["replay"] == pytest.approx({"before_run_id": 12, "after_run_id": 13, "before_gap": -10, "after_gap": 0})
    assert line["effects"]["residual"] == 30
    assert line["effects"]["spot"] is None


def test_portfolio_residual_is_checked_after_aggregation():
    original = {"context": {"previous_run_id": 9, "run_id": 10}, "status": "COMPLETE", "diagnostics": [],
                "portfolios": [{"portfolio_id": 1, "name": "Témoin", "pnl": 200.008, "status": "COMPLETE"}],
                "totals": {"pnl": 200.008, "residual": 0.0, "external_flows": 0.0, "internal_transfers": 0.0}}
    rows = [_finish({"kind": "DEAL", "portfolio_id": 1, "pnl": 100.004,
                     "effects": {**dict.fromkeys(EFFECTS), "spot": 100}}, replayed=True) for _ in range(2)]
    assert all(row["status"] == "COMPLETE" for row in rows)
    result = ArchivedPnlExplain(original, None, [])._result(rows)
    assert result["status"] == result["portfolios"][0]["status"] == "PARTIAL"
    assert result["totals"]["accounting_residual"] == 0
    assert result["totals"]["residual"] == pytest.approx(.008)
