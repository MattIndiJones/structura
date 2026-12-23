"""Read the QISTRA–Structura daily market catalogue in a Research installation."""

from datetime import date, datetime, timedelta
from hashlib import file_digest, sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
import subprocess
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

import pandas as pd
import pyarrow.parquet as parquet


FORMAT = "qistra-structura-market-v1"
DIGEST = re.compile(r"[0-9a-f]{64}")
INDEX_PREFIX = "QISTRA."
_refresh_request_lock = Lock()
_last_refresh_request = float('-inf')


def configured_root():
    value = os.environ.get("STRUCTURA_COMMON_MARKET")
    if value and os.environ.get("STRUCTURA_WORKSHOP_CHILD") == "1":
        return Path(value)
    if os.environ.get("STRUCTURA_BOOTSTRAP_PROFILE") == "admin_workbench" and os.environ.get("STRUCTURA_ADMIN_WORKBENCH_CONFIG"):
        value = os.environ.get("QISTRA_COMMON_MARKET")
        return Path(value) if value else None
    return None


def request_refresh():
    """Submit the same Windows task used by the nightly refresh."""
    global _last_refresh_request
    task = os.environ.get("STRUCTURA_COMMON_MARKET_REFRESH_TASK")
    if not task and _period_writer(configured_root()):
        task = "QISTRA-Structura-CommonMarket"
    if os.name != "nt" or not task:
        raise ValueError("Le déclenchement du référentiel partagé n’est pas configuré sur cette instance.")
    with _refresh_request_lock:
        if monotonic() - _last_refresh_request < 30:
            return
        command = Path(os.environ["SystemRoot"]) / "System32" / "schtasks.exe"
        result = subprocess.run(
            [str(command), "/Run", "/TN", task],
            capture_output=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise ValueError("La tâche de rafraîchissement du référentiel partagé n’a pas pu être démarrée.")
        _last_refresh_request = monotonic()


def _period_writer(root):
    if not root:
        return None
    try:
        settings = json.loads((root / ".refresh" / "qistra-writer.json").read_text(encoding="utf-8-sig"))
        python, checkout = Path(settings["python"]), Path(settings["checkout"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if python.is_absolute() and checkout.is_absolute() and python.is_file() and checkout.is_dir():
        return python, checkout
    return None


def period_refresh_options():
    root = configured_root()
    if not _period_writer(root):
        return None
    path = root / "instruments.json"
    if not path.is_file():
        return None
    assets = json.loads(path.read_text(encoding="utf-8"))["yahoo"]
    now = datetime.now(ZoneInfo("Europe/Paris"))
    latest = now.date() if now.hour >= 23 else now.date() - timedelta(days=1)
    return {"latest_date": latest.isoformat(),
            "items": [{"ticker": ticker, "label": asset["label"]} for ticker, asset in sorted(assets.items())]}


def refresh_period(ticker, start, end=None):
    root = configured_root()
    writer = _period_writer(root)
    if writer is None:
        raise ValueError("Le rédacteur du référentiel commun doit être configuré sur ce poste.")
    python, checkout = writer
    command = [str(python), "-B", "-m", "src.qistra.interfaces.cli.common_market",
               "--root", str(root), "refresh-period", f"--ticker={ticker}", "--start", start.isoformat()]
    if end is not None:
        command.extend(["--end", end.isoformat()])
    try:
        process = subprocess.run(command, cwd=checkout,
                                 capture_output=True, encoding="utf-8", timeout=90,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = json.loads(process.stdout)
    except (OSError, KeyError, ValueError, subprocess.TimeoutExpired) as exc:
        raise ValueError("La collecte ciblée du référentiel commun n’a pas abouti. Consulte le journal local.") from exc
    if process.returncode:
        raise ValueError(result.get("error", "La collecte ciblée a échoué."))
    return result


def _fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256((encoded + "\n").encode("utf-8")).hexdigest()


def catalogue(root):
    payload = json.loads((root / "catalogue.json").read_text(encoding="utf-8"))
    if payload.get("format") != FORMAT or not isinstance(payload.get("versions"), dict):
        raise ValueError("Format du référentiel commun non pris en charge.")
    return payload["versions"]


def read_series(root, ticker, version):
    if not isinstance(version, str) or not DIGEST.fullmatch(version):
        raise ValueError(f"Série commune indisponible pour {ticker}.")
    directory = root / "series" / version
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    declared = manifest.pop("version", None)
    if (manifest.get("format") != FORMAT or manifest.get("series") != ticker or declared != version
            or _fingerprint(manifest) != version):
        raise ValueError(f"Manifeste du référentiel invalide pour {ticker}.")
    path = directory / "observations.parquet"
    with path.open("rb") as stream:
        if path.is_symlink() or file_digest(stream, "sha256").hexdigest() != manifest.get("sha256"):
            raise ValueError(f"Empreinte des observations invalide pour {ticker}.")
        stream.seek(0)
        data = parquet.read_table(stream, columns=["date", "value"]).to_pydict()
    series = pd.Series(data["value"], index=pd.to_datetime(data["date"]), dtype="float64")
    if len(series) != manifest["rows"] or not series.index.is_unique or not series.index.is_monotonic_increasing:
        raise ValueError(f"Observations du référentiel invalides pour {ticker}.")
    return {**manifest, "version": version}, series


def read_scenario(root, scenario, version):
    if not isinstance(version, str) or not DIGEST.fullmatch(version):
        raise ValueError("Version de marché fictif invalide.")
    item = json.loads((root / "scenarios" / (version + ".json")).read_text(encoding="utf-8"))
    if (_fingerprint(item) != version or item.get("id") != scenario or item.get("kind") != "synthetic"
            or item.get("format") != "qistra-structura-scenarios-v1"):
        raise ValueError("Empreinte du scénario fictif invalide.")
    return {**item, "version": version}


def scenario_catalogue(root):
    path = root / "scenarios.json"
    if not path.is_file():
        return []
    index = json.loads(path.read_text(encoding="utf-8"))
    if index.get("format") != "qistra-structura-scenarios-v1":
        raise ValueError("Format des scénarios fictifs non pris en charge.")
    return [{key: value for key, value in read_scenario(root, code, version).items() if key != "plan"}
            for code, version in sorted(index["versions"].items())]


def observed_underlyings(root):
    path = root / "instruments.json"
    if not path.is_file():
        return {}
    assets = json.loads(path.read_text(encoding="utf-8"))["yahoo"]
    groups = {}
    for ticker, asset in sorted(assets.items()):
        if not asset["currency"]:
            continue
        item = {"ticker": ticker, "label": asset["label"], "ccy": asset["currency"],
                "asset_class": asset["asset_class"] if asset["asset_class"] in {"index", "equity"} else "unknown"}
        for group in asset["groups"]:
            groups.setdefault(group, []).append(item)
    return groups


def price_series(root, ticker, versions, adjusted):
    key = ticker + ":ADJ" if adjusted and not ticker.startswith(INDEX_PREFIX) else ticker
    manifest, values = read_series(root, key, versions.get(key))
    return manifest, values


def index_underlyings(root):
    items = []
    for ticker, version in sorted(catalogue(root).items()):
        if not ticker.startswith(INDEX_PREFIX):
            continue
        manifest, _ = read_series(root, ticker, version)
        meta = manifest["metadata"]
        if meta["kind"] == "published_index":
            items.append({"ticker": ticker, "label": meta["label"], "ccy": meta["currency"], "asset_class": "index"})
    return items


def fixing(root, ticker, day, *, version=None):
    """Require the exact published date, with the version pinned in the pricing receipt."""
    manifest, series = read_series(root, ticker, catalogue(root).get(ticker) if version is None else version)
    observed_day = pd.Timestamp(day)
    if observed_day not in series.index:
        raise ValueError(f"Fixing absent du référentiel pour {ticker} au {day.isoformat()}.")
    value = float(series.loc[observed_day])
    if not isfinite(value):
        raise ValueError(f"Fixing invalide pour {ticker} au {day.isoformat()}.")
    meta = manifest["metadata"]
    return {"ticker": ticker, "date": day.isoformat(), "value": value, "version": manifest["version"],
            "currency": meta["currency"], "unit": meta["unit"], "kind": meta["kind"], "provider": meta["source"]}


def history(root, tickers, start, end, adjusted, raw_history, allow_partial):
    from .market_history import align_backtest_history, align_history

    if date.fromisoformat(start) > date.fromisoformat(end):
        raise ValueError("La date de début doit précéder la date de fin.")
    versions = catalogue(root)
    series, sources, failures = {}, {}, {}
    for ticker in dict.fromkeys(tickers):
        try:
            manifest, values = price_series(root, ticker, versions, adjusted)
            meta = manifest["metadata"]
            if meta["unit"] == "rate_fraction":
                raise ValueError("Cette série est un taux. Utiliser le lecteur de constat.")
            if adjusted and meta["kind"] != "published_index" and meta.get("price_type") != "ADJUSTED_CLOSE":
                raise ValueError("Historique ajusté indisponible dans le référentiel commun.")
            values = values.loc[start:end]
            if values.empty:
                raise ValueError("Aucune observation dans la fenêtre.")
            series[ticker] = values
            sources[ticker] = {"provider": meta["source"], "storage": "QISTRA_COMMON_MARKET",
                               "price_type": meta["price_type"], "currency": meta["currency"],
                               "quote_unit": meta.get("quote_unit", meta["currency"]),
                               "kind": meta["kind"], "publication_calendar": meta.get("publication_calendar"),
                               "snapshot": manifest["version"], "available_observations": len(values),
                               "first_observation": values.index[0].date().isoformat(),
                               "last_observation": values.index[-1].date().isoformat()}
        except (OSError, ValueError, KeyError) as exc:
            failures[ticker] = str(exc)
    align = align_backtest_history if raw_history else align_history
    result = align(tickers, series, start, end, adjusted, sources, failures, allow_partial)
    result["provider"] = "QISTRA_COMMON_MARKET"
    result["snapshots"] = {ticker: source["snapshot"] for ticker, source in sources.items()}
    return result


def resolve_pricing_spots(request):
    for underlying in request.underlyings:
        ticker = underlying.ticker.strip().upper()
        market = underlying.market_data or {}
        claimed = market.get("common_market_fixing")
        if not ticker.startswith(INDEX_PREFIX):
            if "common_market_fixing" in market:
                underlying.market_data = {key: value for key, value in market.items() if key != "common_market_fixing"}
            continue
        if claimed is not None and (not isinstance(claimed, dict) or not isinstance(claimed.get("version"), str)):
            raise ValueError(f"Version de fixing invalide pour {ticker}.")
        root = configured_root()
        strike = request.strike_date or request.anchor
        if root is None or strike is None:
            raise ValueError("Un indice QISTRA exige le profil de recette et une date de strike explicite.")
        version = claimed["version"] if claimed is not None else None
        observed = fixing(root, ticker, strike, version=version)
        if observed["kind"] != "published_index" or observed["value"] <= 0 or observed["currency"] != underlying.ccy:
            raise ValueError(f"Le niveau publié et la devise du sous-jacent {ticker} sont incompatibles.")
        underlying.spot0 = observed["value"]
        underlying.market_data = {**market, "common_market_fixing": observed}
