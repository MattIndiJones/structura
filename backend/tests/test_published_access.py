"""A page published through the Cloudflare tunnel reaches the server from
127.0.0.1, like the browser of the PC itself. The accesses reserved to the
local workstation must still refuse it."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from backend.app.core.published_access import PROXY_HEADERS, from_local_workstation, proxied
from backend.app.hybrid import admin_workbench
from backend.app.hybrid.deployment import prepare
from backend.app.hybrid.platform import create_app

# What Cloudflare's edge and connector add to a relayed request.
TUNNEL = {"CF-Connecting-IP": "203.0.113.7", "CF-Ray": "8f1e2d3c4b5a6978-CDG", "X-Forwarded-For": "203.0.113.7"}
LOCAL_ADMIN = {"X-Structura-Development": "1", "Origin": "http://127.0.0.1:8000"}


def request(headers=None, host="127.0.0.1"):
    raw = [(name.lower().encode(), value.encode()) for name, value in (headers or {}).items()]
    return Request({"type": "http", "method": "POST", "path": "/", "headers": raw, "client": (host, 51000)})


def test_loopback_without_forwarding_headers_is_the_local_workstation():
    assert from_local_workstation(request()) and from_local_workstation(request(host="::1"))
    assert not from_local_workstation(request(host="192.168.1.40"))
    assert not from_local_workstation(request(host="testclient"))
    assert from_local_workstation(request(host="testclient"), allow_testclient=True)
    assert not from_local_workstation(None) and not proxied(None)


@pytest.mark.parametrize("header", PROXY_HEADERS)
def test_any_forwarding_header_makes_a_loopback_request_remote(header):
    relayed = request({header: "203.0.113.7"})
    assert proxied(relayed)
    assert not from_local_workstation(relayed)
    assert not from_local_workstation(relayed, allow_testclient=True)


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    (tmp_path / "platform.json").write_text(json.dumps({"url": "http://127.0.0.1:8100"}), encoding="utf-8")
    installation = SimpleNamespace(data_dir=tmp_path, port=8000,
                                   public_descriptor=lambda: {"url": "http://127.0.0.1:8000"})
    monkeypatch.setattr(admin_workbench, "config", lambda: installation)
    monkeypatch.setenv("STRUCTURA_DEVELOPER_ACCESS", "1")
    return installation


def test_password_less_admin_is_refused_through_the_tunnel(workbench):
    assert admin_workbench._require_local_development(request(LOCAL_ADMIN)) is workbench
    # Even with the exact local origin and header forged, a relayed request
    # never opens Admin without a password.
    with pytest.raises(HTTPException) as refused:
        admin_workbench._require_local_development(request({**LOCAL_ADMIN, **TUNNEL}))
    assert refused.value.status_code == 403


def test_published_page_is_offered_neither_admin_card_nor_portal(workbench):
    local = admin_workbench.options(request())
    assert local == {"admin_workbench": True, "development_admin_enabled": True,
                     "platform_url": "http://127.0.0.1:8100"}
    published = admin_workbench.options(request(TUNNEL))
    assert published == {"admin_workbench": True, "development_admin_enabled": False, "platform_url": None}
    # Without a request (internal callers), the local behaviour is unchanged.
    assert admin_workbench.options() == local


def test_publication_script_recognises_protected_and_older_builds(workbench):
    spec = importlib.util.spec_from_file_location(
        "publier_structura", Path(__file__).resolve().parents[2] / "scripts" / "publication" / "publier_structura.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert script.protected(admin_workbench.options(request(TUNNEL)))
    # What the code before publication returned to every caller.
    assert not script.protected(admin_workbench.options(request()))
    assert not script.protected({"admin_workbench": False, "development_admin_enabled": False, "platform_url": None})


def test_development_tickets_are_refused_through_the_tunnel(tmp_path, monkeypatch):
    configs = prepare(tmp_path / "hybrid")
    platform = configs[0]
    monkeypatch.setenv("STRUCTURA_INSTALLATION_CONFIG", str(platform.data_dir / "installation.json"))
    monkeypatch.setenv("STRUCTURA_DATA_DIR", str(platform.data_dir))
    monkeypatch.setenv("STRUCTURA_DEVELOPER_ACCESS", "1")
    body = {"installation_id": str(configs[1].installation_id), "username": "front"}
    with TestClient(create_app()) as client:
        headers = {"X-Structura-Development": "1"}
        assert client.post("/api/platform/development/session", json=body, headers=headers).status_code == 200
        relayed = client.post("/api/platform/development/session", json=body, headers={**headers, **TUNNEL})
        assert relayed.status_code == 403
