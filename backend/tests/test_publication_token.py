"""Deposer_Jeton.bat writes the Cloudflare tunnel token where the publication
launcher reads it, without ever printing it."""
import base64
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "publication"


@pytest.fixture
def script(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("deposer_jeton", SCRIPTS / "deposer_jeton.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "LOCAL_DIR", tmp_path / "StructuraPublication")
    monkeypatch.setattr(module, "TOKEN_FILE", tmp_path / "StructuraPublication" / "tunnel-token.txt")
    monkeypatch.setattr(module, "clear_clipboard", lambda: None)
    return module


def token(tunnel, secret="c2VjcmV0LW5vdC1yZWFs"):
    fields = {"a": "0123456789abcdef", "t": tunnel, "s": secret}
    return base64.b64encode(json.dumps(fields).encode()).decode().rstrip("=")


def test_recognises_a_token_alone_or_inside_the_install_command(script):
    own = token(script.TUNNEL_ID)
    assert script.tunnel_of(own) == script.TUNNEL_ID
    assert script.find_token(f"  {own}\r\n") == own
    assert script.find_token(f"cloudflared.exe service install {own}") == own
    assert script.find_token("cloudflared.exe service install") is None
    assert script.find_token("eyJub3QiOiAidW5lIGNsw6kifQ") is None  # base64 JSON, but not a token
    assert script.find_token("") is None


def test_stores_the_token_from_the_clipboard_and_never_prints_it(script, monkeypatch, capsys):
    own = token(script.TUNNEL_ID)
    monkeypatch.setattr(script, "clipboard", lambda: f"cloudflared.exe service install {own}")
    script.run()
    assert script.TOKEN_FILE.read_text(encoding="ascii") == own
    assert own not in capsys.readouterr().out


def test_refuses_the_token_of_another_tunnel(script, monkeypatch):
    monkeypatch.setattr(script, "clipboard", lambda: token("11111111-2222-3333-4444-555555555555"))
    with pytest.raises(script.PublicationError, match="autre tunnel"):
        script.run()
    assert not script.TOKEN_FILE.exists()


def test_asks_for_the_token_when_the_clipboard_holds_something_else(script, monkeypatch):
    own = token(script.TUNNEL_ID)
    monkeypatch.setattr(script, "clipboard", lambda: "https://dash.cloudflare.com/")
    monkeypatch.setattr(script.getpass, "getpass", lambda prompt: own)
    script.run()
    assert script.TOKEN_FILE.read_text(encoding="ascii") == own

    monkeypatch.setattr(script.getpass, "getpass", lambda prompt: "pas un jeton")
    with pytest.raises(script.PublicationError, match="Tunnel token"):
        script.run()
