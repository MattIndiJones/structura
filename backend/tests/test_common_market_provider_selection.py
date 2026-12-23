"""Fixing capture must identify the same provider as the history reader."""
from types import SimpleNamespace

from app.services import common_market, market_data, scenario_market


def test_common_market_provider_precedes_client_default(monkeypatch, tmp_path):
    monkeypatch.setattr(scenario_market, "configured_path", lambda: None)
    monkeypatch.setattr(common_market, "configured_root", lambda: tmp_path)
    assert market_data.market_data_provider_for_deal(SimpleNamespace(client_id=None), None) == "QISTRA_COMMON_MARKET"


def test_scenario_provider_keeps_priority(monkeypatch, tmp_path):
    monkeypatch.setattr(scenario_market, "configured_path", lambda: tmp_path / "scenario.json")
    monkeypatch.setattr(common_market, "configured_root", lambda: tmp_path)
    assert market_data.market_data_provider_for_deal(SimpleNamespace(client_id=None), None) == scenario_market.PROVIDER


def test_default_provider_without_private_market(monkeypatch):
    monkeypatch.setattr(scenario_market, "configured_path", lambda: None)
    monkeypatch.setattr(common_market, "configured_root", lambda: None)
    assert market_data.market_data_provider_for_deal(SimpleNamespace(client_id=None), None) == "YAHOO_FINANCE"
