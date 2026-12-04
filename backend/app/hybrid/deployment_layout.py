"""Static installation catalogue and atomic writes for local manifests."""

import json
from pathlib import Path
import secrets


ROOT = Path(__file__).resolve().parents[3]
ORGANIZATIONS = (
    ("bnp-paribas", "BNP Paribas", "respond_rfq"),
    ("societe-generale", "Société Générale", "respond_rfq"),
    ("citi", "Citi", "respond_rfq"),
    ("ubs", "UBS", "respond_rfq"),
    ("leonteq", "Leonteq", "request_rfq"),
    ("kepler-cheuvreux-solutions", "Kepler Cheuvreux Solutions", "request_rfq"),
)


def atomic_json(path, payload):
    temporary = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
