"""VaR/ES study endpoints — launches an async ComputeBatch (kind=
'var_scenario') covering every active deal in scope × every generated market
scenario (historical and/or parametric — both run side by side in the same
study, never blended, per the VaR chantier discussion), and lets the caller
poll it. The API prepares and commits the study, then wakes the
installation's VaR worker to reprice the scenarios asynchronously.

Aggregation (VaR/ES/percentiles per method) happens lazily on first poll
after the batch reaches a terminal state, then gets cached onto the batch
row (result_summary_json) — the worker itself stays completely
VaR-agnostic, it only knows about generic jobs (see queue_store.py)."""
from __future__ import annotations
from collections.abc import Collection
import json
import math
import re
from datetime import date, datetime, timedelta
from typing import Annotated, Literal
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
import numpy as np
from pydantic import BaseModel, Field
from sqlmodel import Session, select
from ..db.database import get_session
from ..runtime import business_today, consultation_mode
from ..core.risk_scope import HistoryDataScope, archived_data_scope
from ..db.models import Deal, Portfolio, ComputeBatch, ComputeJob, User, position_sign
from .auth import get_current_user
from ..services.market_data import load_hist_prices
from ..core.amc_prices import cached_fx_history
from ..core.market_policy import freshness
from ..core.market_storage import read_view
from ..core.compute.batch_worker import VAR_JOB_KIND
from ..core.compute.queue_store import enqueue_batch
from ..core.var_engine import (
    FX_SCENARIO_MODEL, PARAMETRIC_VOL_MODEL, VAR_VOL_WINDOW, MarketScenario,
    build_deal_scenario_base, apply_scenario_to_deal_base, fx_horizon_returns, parametric_return_window,
    generate_historical_scenarios, generate_parametric_scenarios, aggregate_var, average_var_tail, var_tail_weights,
)
from ..core.compute_budget import estimate_var_portfolio
from ..core.valuation_context import canonical_fingerprint

router = APIRouter(prefix="/api/portfolios", tags=["var"])
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class VarRequest(BaseModel):
    data_scope: Literal["PRODUCTION", "UAT"] = "PRODUCTION"
    method: Literal["historical", "parametric", "both"] = "both"
    confidence: float = Field(default=0.95, gt=0, lt=1)
    horizon_days: int = Field(default=1, ge=1, le=20)
    lookback_years: float = Field(default=5.0, ge=0.5, le=10.0)
    n_parametric: int = Field(default=2000, ge=100, le=5000)
    # deal_valuation enforces the same 1,000-path numerical floor. Exposing
    # 500 here made the accepted request differ silently from the run and its
    # budget estimate.
    n_paths_per_scenario: int = Field(default=3000, ge=1000, le=20000)
    max_workers: int = Field(default=4, ge=1, le=4)
    confirmation_token: str | None = None


def _deal_descriptor(deal: Deal) -> dict:
    return {
        "deal_id": deal.id,
        "reference": deal.reference,
        "nominal": deal.nominal,
        "currency": deal.devise,
    }


def _scenario_shocks(jobs: list[ComputeJob]) -> list[dict] | None:
    """Recover the adjusted shock vectors in their archived underlying order."""
    shocks = {}
    for job in jobs:
        payload = json.loads(job.payload_json)
        if payload.get("settlement_claim"):
            continue
        assets = (payload.get("valuation_context") or {}).get("underlyings") or payload.get("engine_uls")
        spots, vols = payload.get("spot_mult"), payload.get("vol_add")
        if not assets or not spots or not vols or len(assets) != len(spots) or len(assets) != len(vols):
            return None
        for asset, spot, vol in zip(assets, spots, vols, strict=True):
            ticker = asset.get("ticker") or asset.get("name")
            if not ticker or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (spot, vol)):
                return None
            row = {
                "ticker": ticker, "name": asset.get("name") or ticker,
                "spot_pct": 100 * (spot - 1), "vol_pts": 100 * vol,
            }
            known = shocks.setdefault(ticker, row)
            if any(not math.isclose(known[key], row[key], abs_tol=1e-9) for key in ("spot_pct", "vol_pts")):
                return None
    return [shocks[ticker] for ticker in sorted(shocks)]


def _aggregate_var_jobs(jobs: list[ComputeJob], params: dict, *, tail_deal_ids: Collection[int] | None = ()) -> dict:
    """Build a publishable VaR result only on a scenario-complete scope.

    The requested book and the automatically reduced book are two separate
    statements.  The first never publishes a number after any exclusion or
    failed job.  The second removes the UNION of failed deals from every
    scenario, then publishes only if that fixed reduced universe is complete.

    Pass None for tail_deal_ids to include tails for all deals in that scope.
    """
    confidence = params.get("confidence", 0.95)
    preflight = [dict(item, phase="preflight")
                 for item in params.get("preflight_exclusions", [])]
    included = list(params.get("included_deals", []))
    requested = list(params.get("requested_deals", []))
    scenarios = list(params.get("scenarios", []))

    parsed_jobs = []
    job_errors = []
    for job in jobs:
        try:
            payload = json.loads(job.payload_json or "{}")
            meta = payload.get("_meta", {})
        except (TypeError, ValueError, json.JSONDecodeError):
            meta = {}
        parsed_jobs.append((job, meta))

    # Compatibility for batches launched before the scope metadata existed.
    if not included:
        seen = {}
        for _job, meta in parsed_jobs:
            deal_id = meta.get("deal_id")
            if deal_id is not None:
                seen.setdefault(deal_id, {
                    "deal_id": deal_id,
                    "reference": meta.get("reference") or str(deal_id),
                    "nominal": meta.get("nominal"),
                    "currency": meta.get("currency"),
                })
        included = list(seen.values())
    if not requested:
        requested = included + [{k: v for k, v in item.items() if k != "phase"}
                                for item in preflight]
    if not scenarios:
        seen_scenarios = set()
        for _job, meta in parsed_jobs:
            key = meta.get("scenario_key")
            if key is not None and key not in seen_scenarios:
                scenarios.append({"key": key, "method": meta.get("method")})
                seen_scenarios.add(key)

    included_by_id = {item.get("deal_id"): item for item in included
                      if item.get("deal_id") is not None}
    records = {}
    fx_impacts = {}
    priced_jobs = {}
    failures_by_deal: dict[int, list[dict]] = {}
    unattributed_errors = []

    def fail(deal_id, scenario_key, reason, job=None):
        item = {"scenario_key": scenario_key, "reason": reason}
        if job is not None:
            item.update({"job_id": job.id, "label": job.label})
            job_errors.append({
                "job_id": job.id, "label": job.label,
                "deal_id": deal_id, "scenario_key": scenario_key,
                "error": reason,
            })
        if deal_id is None:
            unattributed_errors.append(item)
        else:
            failures_by_deal.setdefault(deal_id, []).append(item)

    for job, meta in parsed_jobs:
        deal_id = meta.get("deal_id")
        scenario_key = meta.get("scenario_key")
        if deal_id is None or scenario_key is None:
            fail(deal_id, scenario_key, "Métadonnées de job VaR incomplètes.", job)
            continue
        pair = (scenario_key, deal_id)
        if pair in records:
            fail(deal_id, scenario_key, "Job VaR dupliqué pour ce deal et ce scénario.", job)
            continue
        if job.status != "done":
            fail(deal_id, scenario_key, job.error or "Valorisation non terminée.", job)
            records[pair] = None
            continue
        try:
            result = json.loads(job.result_json or "{}")
            price, before = float(result["price"]), float(meta["mtm_before"])
            nominal, rate = float(meta["nominal"]), float(meta["fx_rate"])
            direction = float(meta.get("position_sign", 1.0))
            if params.get("fx_model") == FX_SCENARIO_MODEL:
                shocked_rate = float(meta["fx_rate_shocked"])
                if not (math.isfinite(shocked_rate) and shocked_rate > 0):
                    raise ValueError("Taux de change sous choc invalide.")
                # Translate local P&L at initial FX, then translate the shocked
                # local position at the FX difference (includes the cross term).
                fx_impacts[pair] = price * nominal * (shocked_rate - rate) * direction
            delta_eur = ((price - before) * nominal * rate * direction) + fx_impacts.get(pair, 0)
            if not math.isfinite(delta_eur) or not math.isfinite(rate) or rate <= 0:
                raise ValueError("P&L ou taux de change initial invalide.")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            fail(deal_id, scenario_key, f"Résultat de job VaR inexploitable : {exc}", job)
            records[pair] = None
            continue
        records[pair] = delta_eur
        priced_jobs[pair] = job

    # A missing matrix cell is just as incomplete as an explicitly failed job.
    for scenario in scenarios:
        key = scenario.get("key")
        for deal_id in included_by_id:
            if (key, deal_id) not in records:
                fail(deal_id, key, "Valorisation absente pour ce scénario.")

    runtime_exclusions = []
    for deal_id, failures in failures_by_deal.items():
        deal = included_by_id.get(deal_id, {"deal_id": deal_id, "reference": str(deal_id)})
        runtime_exclusions.append({
            **deal,
            "phase": "calculation",
            "reason": f"{len(failures)} valorisation(s) échouée(s) ou absente(s).",
            "failures": failures,
        })
    exclusions = preflight + runtime_exclusions
    failed_ids = set(failures_by_deal)
    effective_ids = [deal_id for deal_id in included_by_id if deal_id not in failed_ids]

    def scope_result(deal_ids: list[int]) -> dict | None:
        if not deal_ids or not scenarios:
            return None
        buckets = []
        for scenario in scenarios:
            key = scenario.get("key")
            values = [records.get((key, deal_id)) for deal_id in deal_ids]
            if any(value is None for value in values):
                return None
            buckets.append({
                "scenario_key": key,
                "method": scenario.get("method"),
                "delta_eur": sum(values),
                **{field: scenario[field] for field in ("fx_pct", "start_date", "end_date") if field in scenario},
            })
        references = {deal_id: included_by_id[deal_id].get("reference") or str(deal_id)
                      for deal_id in deal_ids}
        explained_ids = deal_ids if tail_deal_ids is None else [deal_id for deal_id in deal_ids if deal_id in tail_deal_ids]

        def summarize_method(method):
            ranked = sorted((b for b in buckets if b["method"] == method), key=lambda b: b["delta_eur"])
            if not ranked:
                return None
            summary = aggregate_var([b["delta_eur"] for b in ranked], confidence)
            contribution_rows = [
                {"deal_id": deal_id, "reference": references[deal_id],
                 "loss_eur": round(-average_var_tail(
                     [records[(b["scenario_key"], deal_id)] for b in ranked], confidence), 2)}
                for deal_id in deal_ids
            ]
            summary["es_contributions"] = sorted(contribution_rows, key=lambda row: -row["loss_eur"])
            if explained_ids:
                tails = {deal_id: [] for deal_id in explained_ids}
                sign = 1 if method == "parametric" else -1
                for rank, (bucket, weight) in enumerate(zip(ranked, var_tail_weights(len(ranked), confidence)), start=1):
                    key = bucket["scenario_key"]
                    for deal_id, tail in tails.items():
                        loss = -records[(key, deal_id)]
                        currency = included_by_id[deal_id].get("currency")
                        fx_shock = bucket.get("fx_pct", {}).get(currency)
                        tail.append({
                            "scenario_key": key, "rank": rank, "weight": weight,
                            "portfolio_loss_eur": -bucket["delta_eur"], "deal_loss_eur": loss,
                            "gap_impact_eur": weight * loss * sign,
                            "shocks": _scenario_shocks([priced_jobs[(key, deal_id)]]),
                            **({"fx_pct": {currency: fx_shock} if fx_shock is not None else {},
                                "fx_delta_eur": fx_impacts[(key, deal_id)]}
                               if (key, deal_id) in fx_impacts else {}),
                        })
                summary["es_tails"] = tails
            summary["worst_scenarios"] = []
            for bucket in ranked[:10]:
                key = bucket["scenario_key"]
                summary["worst_scenarios"].append({
                    **bucket, "delta_eur": round(bucket["delta_eur"], 2),
                    "deal_impacts": [
                        {"deal_id": deal_id, "reference": references[deal_id],
                         "delta_eur": round(records[(key, deal_id)], 2),
                         **({"fx_delta_eur": round(fx_impacts[(key, deal_id)], 2)}
                            if (key, deal_id) in fx_impacts else {})}
                        for deal_id in deal_ids
                    ],
                    "shocks": _scenario_shocks([priced_jobs[(key, deal_id)] for deal_id in deal_ids]),
                })
            return summary

        return {
            "historical": summarize_method("historical"),
            "parametric": summarize_method("parametric"),
            "worst_scenarios": sorted(
                [{**b, "delta_eur": round(b["delta_eur"], 2)} for b in buckets],
                key=lambda item: item["delta_eur"],
            )[:10],
        }

    global_complete = not exclusions and not unattributed_errors
    global_scope = scope_result(effective_ids) if global_complete else None
    if global_scope is None:
        global_complete = False

    reduced_scope = None
    if not global_complete and effective_ids and not unattributed_errors:
        reduced = scope_result(effective_ids)
        if reduced is not None:
            reduced_scope = {
                "label": "VaR du périmètre calculable — hors exclusions",
                "status": "complete",
                "included_deals": [included_by_id[deal_id] for deal_id in effective_ids],
                "excluded_deals": exclusions,
                **reduced,
            }

    requested_count = len(requested)
    effective_count = len(effective_ids)
    coverage = {
        "requested_deals": requested_count,
        "included_deals": effective_count,
        "excluded_deals": len(exclusions),
        "deal_coverage_pct": (
            round(100.0 * effective_count / requested_count, 2)
            if requested_count else None
        ),
    }
    return {
        "details_version": 1,
        "publication_status": "complete" if global_complete else "incomplete",
        "global_status": "complete" if global_complete else "incomplete",
        # Backwards-compatible locations intentionally stay empty when the
        # requested portfolio is incomplete.  An older UI therefore cannot
        # accidentally display the reduced scope as the global VaR.
        "historical": global_scope["historical"] if global_scope else None,
        "parametric": global_scope["parametric"] if global_scope else None,
        "worst_scenarios": global_scope["worst_scenarios"] if global_scope else [],
        "reduced_scope": reduced_scope,
        "coverage": coverage,
        "excluded_deals": exclusions,
        "job_errors": job_errors[:20],
        "unattributed_errors": unattributed_errors,
    }


def _add_archived_details(cached: dict, rebuilt: dict) -> None:
    """Enrich an existing published report when its numbers reconcile exactly."""
    reduced = cached.get("global_status") == "incomplete"
    published = cached.get("reduced_scope") if reduced else cached
    detailed = rebuilt.get("reduced_scope") if reduced else rebuilt
    if published and detailed:
        for method in ("historical", "parametric"):
            before, after = published.get(method), detailed.get(method)
            if before and after and _same_var_measures(before, after):
                for field in ("es_contributions", "worst_scenarios"):
                    before[field] = after[field]
    cached["details_version"] = rebuilt["details_version"]


def _same_var_measures(before: dict, after: dict) -> bool:
    return all(before.get(key) == after.get(key) for key in ("var_eur", "es_eur", "n_scenarios"))


def _var_fx_input(currency: str, start: str, as_of: date) -> tuple[dict[str, float], dict]:
    try:
        rates, source = cached_fx_history(currency, "EUR", start, as_of.isoformat())
    except ValueError:
        return {}, {"rate": None, "status": "INVALID_CURRENCY_PAIR"}
    observations = {stamp.date().isoformat(): float(value) for stamp, value in rates.items()}
    effective = next(reversed(observations), None)
    quality = freshness(effective, as_of, "reporting_fx")
    return observations, {
        **source, **quality,
        "rate": observations[effective] if quality["qualified"] else None,
        "series_hash": canonical_fingerprint(observations) if observations else None,
    }


def _launch_var_study(deals: list[Deal], session: Session, user_id: int,
                       label: str, body: VarRequest, *,
                       scope: str = "global", portfolio_id: int | None = None) -> dict:
    deals = [d for d in deals if (getattr(d, "uat_batch_id", None) is not None) == (body.data_scope == "UAT")]
    if not deals:
        raise HTTPException(422, "Aucun deal actif dans cette sélection.")
    requested_deals = [_deal_descriptor(deal) for deal in deals]
    bases = []
    skipped = []
    tickers: set[str] = set()
    as_of = business_today()
    end = as_of.isoformat()
    start = (as_of - timedelta(days=round(body.lookback_years * 365.25) + 60)).isoformat()
    currencies = {(deal.devise or "").strip().upper() for deal in deals} - {"EUR"}
    # Pin all FX pairs to one cache revision for the study.
    with read_view():
        fx_inputs = {currency: _var_fx_input(currency, start, as_of) for currency in sorted(currencies)}
    for d in deals:
        base = build_deal_scenario_base(d, session, body.n_paths_per_scenario)
        if base.get("skipped"):
            skipped.append({**_deal_descriptor(d), "reason": base["reason"]})
            continue
        currency = (d.devise or "").strip().upper()
        fx_rate = 1.0 if currency == "EUR" else fx_inputs[currency][1]["rate"]
        if fx_rate is None:
            # A VaR is a loss expressed in euros. Converting at parity because
            # the rate was missing understates the tail by whatever the real
            # rate happens to be — silently, and precisely on the figure a
            # limit is checked against. Skipped and named, like any other
            # deal this run cannot value.
            evidence = fx_inputs[currency][1]
            skipped.append({
                **_deal_descriptor(d),
                "reason": {"code": "VAR_FX_RATE_UNAVAILABLE",
                           "message": f"Taux de change {(currency or 'devise non renseignée')}/EUR indisponible dans le cache.",
                           "fx_status": evidence["status"], "effective_date": evidence.get("effective_date")},
            })
            continue
        base["fx_rate"] = fx_rate
        base["currency"] = currency
        # Carried into each job's _meta so the aggregation, which runs long
        # after the deal rows are out of scope, still knows which way the
        # position points. A book of offsetting longs and shorts otherwise
        # reports the sum of their risks instead of the net.
        base["position_sign"] = position_sign(d)
        bases.append(base)
        tickers.update(base["tickers"])

    included_deals = [{
        "deal_id": base["deal_id"], "reference": base["reference"],
        "nominal": base["nominal"], "currency": base.get("currency"),
    } for base in bases]
    common_params = {
        "data_scope": body.data_scope, "is_test": body.data_scope == "UAT",
        "scope": scope, "portfolio_id": portfolio_id, "scope_version": 1,
        "method": body.method, "confidence": body.confidence,
        "horizon_days": body.horizon_days, "lookback_years": body.lookback_years,
        "n_deals": len(bases), "max_workers": body.max_workers,
        "requested_deals": requested_deals,
        "included_deals": included_deals,
        "preflight_exclusions": skipped,
        "fx_model": FX_SCENARIO_MODEL if fx_inputs else "eur-only",
        "fx_inputs": {currency: evidence for currency, (_, evidence) in fx_inputs.items()},
        "data_providers": sorted({
            base.get("data_provider") for base in bases
            if base.get("data_provider")
        }),
    }
    if not bases:
        common_params.update({
            "n_scenarios_historical": 0,
            "n_scenarios_parametric": 0,
            "scenarios": [],
        })
        batch = enqueue_batch(
            session, user_id, VAR_JOB_KIND, label,
            job_payloads=[], job_labels=[], params=common_params,
        )
        result_summary = _aggregate_var_jobs([], common_params)
        batch.status = "failed"
        batch.finished_at = datetime.utcnow()
        batch.result_summary_json = json.dumps(result_summary)
        session.add(batch)
        session.commit()
        return {
            "batch_id": batch.id, "status": batch.status, "total_jobs": 0,
            "deals_included": 0, "deals_skipped": skipped, "n_scenarios": 0,
        }

    ticker_list = sorted(tickers)
    fx_prices = {currency: fx_inputs[currency][0]
                 for currency in sorted({base["currency"] for base in bases} - {"EUR"})}
    scenarios = []
    if ticker_list:
        px_data = load_hist_prices(ticker_list, start, end, adjusted=True)
        if "error" in px_data:
            raise HTTPException(422, px_data["error"])
        dates_list, prices = px_data["dates"], px_data["prices"]
        common_params["market_data"] = {
            key: px_data.get(key) for key in (
                "provider", "price_type", "adjusted", "requested_start",
                "requested_end", "asof_effective", "effective_dates",
                "age_sessions", "warnings", "fetched_at",
            ) if key in px_data
        }
    else:
        prices = {}
        first = date.fromisoformat(start)
        dates_list = [
            day.isoformat() for offset in range((as_of - first).days + 1)
            if (day := first + timedelta(days=offset)).weekday() < 5
        ] if fx_prices else []

    fx_returns = fx_horizon_returns(fx_prices, dates_list, body.horizon_days)
    if fx_returns:
        valid = np.isfinite(np.stack(list(fx_returns.values()))).all(axis=0)
        history_start = max(VAR_VOL_WINDOW - 1 if ticker_list else 0,
                            len(valid) - round(body.lookback_years * 252))
        history = valid[history_start:]
        parametric_sample = valid[-parametric_return_window(body.lookback_years):]
        common_params["fx_coverage"] = {
            "currencies": sorted(fx_returns),
            "historical_expected": len(history),
            "historical_joint": int(history.sum()),
            "parametric_expected": len(parametric_sample),
            "parametric_joint": int(parametric_sample.sum()),
        }
    if ticker_list or fx_returns:
        if body.method in ("historical", "both"):
            historical = generate_historical_scenarios(
                prices, dates_list, ticker_list, lookback_years=body.lookback_years,
                horizon_days=body.horizon_days, fx_returns=fx_returns)
            if not historical:
                raise HTTPException(422, detail={
                    "code": "VAR_FACTOR_COVERAGE_INCOMPLETE",
                    "message": "Historique insuffisant pour les scénarios historiques de VaR.",
                    "fx_coverage": common_params.get("fx_coverage"),
                })
            scenarios += historical
        if body.method in ("parametric", "both"):
            parametric = generate_parametric_scenarios(
                prices, dates_list, ticker_list, n_scenarios=body.n_parametric,
                horizon_days=body.horizon_days, lookback_years=body.lookback_years, fx_returns=fx_returns)
            if not parametric:
                raise HTTPException(422, detail={
                    "code": "VAR_FACTOR_COVERAGE_INCOMPLETE",
                    "message": "Historique insuffisant pour calibrer la VaR paramétrique.",
                    "fx_coverage": common_params.get("fx_coverage"),
                })
            scenarios += parametric
            if ticker_list:
                common_params["parametric_vol_model"] = PARAMETRIC_VOL_MODEL
    else:
        # A book of fixed EUR receivables has zero risk in the factors modeled.
        # Materialize one scenario per requested method so the usual complete
        # aggregation path publishes that zero with full coverage.
        if body.method in ("historical", "both"):
            scenarios.append(MarketScenario(
                key="fixed-historical", label="Créances à régler",
                method="historical"))
        if body.method in ("parametric", "both"):
            scenarios.append(MarketScenario(
                key="fixed-parametric", label="Créances à régler",
                method="parametric"))
    # Reject the requested universe before allocating any jobs or requesting
    # a compute confirmation. An absent factor must never become a zero shock.
    missing = sorted({tk for s in scenarios for tk in ticker_list
                      if tk not in s.spot_pct or tk not in s.vol_pts
                      or not math.isfinite(s.spot_pct[tk]) or not math.isfinite(s.vol_pts[tk])})
    missing += [f"{currency}/EUR" for currency in fx_prices if any(
        currency not in scenario.fx_pct or not math.isfinite(scenario.fx_pct[currency])
        or scenario.fx_pct[currency] <= -100 for scenario in scenarios)]
    if missing:
        raise HTTPException(422, detail={"code": "VAR_FACTOR_COVERAGE_INCOMPLETE",
            "message": "VaR refusée : facteurs de marché incomplets.",
            "missing_factors": missing, "requested_factors": ticker_list + [f"{currency}/EUR" for currency in fx_prices]})

    estimate = estimate_var_portfolio(bases, len(scenarios), body.max_workers)
    confirmation_payload = {
        "deal_ids": [base["deal_id"] for base in bases],
        "method": body.method, "confidence": body.confidence,
        "horizon_days": body.horizon_days, "lookback_years": body.lookback_years,
        "n_parametric": body.n_parametric,
        "n_paths_per_scenario": body.n_paths_per_scenario,
        "max_workers": body.max_workers, "estimate": estimate,
        "fx_inputs": common_params["fx_inputs"],
    }
    confirmation_token = canonical_fingerprint(confirmation_payload)
    if estimate["hard_refusal"]:
        raise HTTPException(422, detail={
            "code": "COMPUTE_BUDGET_EXCEEDED",
            "message": "VaR refusée avant soumission : plafond de calcul dépassé.",
            "estimate": estimate,
        })
    if (estimate["confirmation_required"]
            and body.confirmation_token != confirmation_token):
        raise HTTPException(409, detail={
            "code": "COMPUTE_CONFIRMATION_REQUIRED",
            "message": "Cette VaR est lourde et requiert une confirmation explicite.",
            "confirmation_token": confirmation_token,
            "estimate": estimate,
        })

    job_payloads, job_labels = [], []
    for scenario in scenarios:
        for base in bases:
            payload = apply_scenario_to_deal_base(base, scenario)
            currency = base["currency"]
            multiplier = 1.0 if currency == "EUR" else 1.0 + scenario.fx_pct[currency] / 100.0
            payload["_meta"] = {
                "scenario_key": scenario.key, "method": scenario.method,
                "deal_id": base["deal_id"], "reference": base["reference"],
                "mtm_before": base["mtm_before"],
                "nominal": base["nominal"], "fx_rate": base["fx_rate"],
                "currency": currency, "fx_rate_shocked": base["fx_rate"] * multiplier,
                "position_sign": base["position_sign"],
            }
            job_payloads.append(payload)
            job_labels.append(f"{scenario.label} / {base['reference']}")

    batch = enqueue_batch(
        session, user_id, VAR_JOB_KIND, label,
        job_payloads=job_payloads, job_labels=job_labels,
        params={
            **common_params,
            "cost_estimate": estimate,
            "job_timeout_seconds": 300.0,
            "n_scenarios_historical": sum(1 for s in scenarios if s.method == "historical"),
            "n_scenarios_parametric": sum(1 for s in scenarios if s.method == "parametric"),
            "scenarios": [
                {"key": s.key, "method": s.method, "label": s.label,
                 **({"fx_pct": s.fx_pct} if s.fx_pct else {}),
                 **({"start_date": s.start_date, "end_date": s.end_date} if s.start_date else {})}
                for s in scenarios
            ],
        },
    )
    return {
        "batch_id": batch.id, "status": batch.status, "total_jobs": batch.total_jobs,
        "deals_included": len(bases), "deals_skipped": skipped,
        "n_scenarios": len(scenarios), "cost_estimate": estimate,
    }


def _dispatch_var(request: Request, result: dict) -> None:
    if result["status"] == "queued":
        worker = request.app.state.var_worker
        worker.wake()


@router.post("/var-global", status_code=202)
def launch_var_global(
    request: Request,
    body: VarRequest,
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    statement = select(Deal).where(Deal.status.in_(["actif", "en_reglement"]))
    from ..services.business_access import visible_deals
    deals = visible_deals(session, session.exec(statement).all(), current)
    result = _launch_var_study(list(deals), session, current.id, "VaR — tous portefeuilles", body)
    _dispatch_var(request, result)
    result["scope"] = "global"
    return result


@router.post("/{portfolio_id}/var", status_code=202)
def launch_var_portfolio(
    portfolio_id: int,
    request: Request,
    body: VarRequest,
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    p = session.get(Portfolio, portfolio_id)
    from .portfolios import _portfolio_accessible
    if not _portfolio_accessible(p, current):
        raise HTTPException(404, "Portefeuille introuvable")
    from .portfolios import _portfolio_deals
    deals = _portfolio_deals(session, portfolio_id, ("actif", "en_reglement"), current=current)
    result = _launch_var_study(list(deals), session, current.id, f"VaR — {p.name}", body,
                               scope="portfolio", portfolio_id=portfolio_id)
    _dispatch_var(request, result)
    result["scope"] = "portfolio"
    result["portfolio_id"] = portfolio_id
    return result


@router.get("/var-history")
def list_var_history(
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
    data_scope: HistoryDataScope = "PRODUCTION",
    scope: Literal["global", "portfolio"] = "global",
    portfolio_id: int | None = None,
    limit: int = 10,
    all_views: bool = False,
):
    """Classify archived params only; never relabel an old mixed study."""
    rows = session.exec(select(ComputeBatch).where(
        ComputeBatch.user_id == current.id, ComputeBatch.kind == VAR_JOB_KIND)
        .order_by(ComputeBatch.created_at.desc(), ComputeBatch.id.desc())).all()
    result = []
    for batch in rows:
        params = json.loads(batch.params_json or "{}")
        origin = archived_data_scope(params, require_view=True)
        if origin != data_scope:
            continue
        if not all_views and origin != "LEGACY_UNQUALIFIED" and (
                params["scope"] != scope or params.get("portfolio_id") != portfolio_id):
            continue
        result.append(dict(id=batch.id, label=batch.label, status=batch.status,
            created_at=batch.created_at.isoformat(), total_jobs=batch.total_jobs,
            completed_jobs=batch.completed_jobs, failed_jobs=batch.failed_jobs,
            params=params, data_scope=origin))
    return result[:max(1, min(limit, 100))]


def _owned_var_batch(batch_id: int, current: User, session: Session) -> ComputeBatch:
    batch = session.get(ComputeBatch, batch_id)
    if not batch or batch.user_id != current.id or batch.kind != VAR_JOB_KIND:
        raise HTTPException(404, "Étude VaR introuvable")
    return batch


@router.get("/var/{batch_id}")
def get_var_result(
    batch_id: int,
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    batch = _owned_var_batch(batch_id, current, session)

    row = {
        "batch_id": batch.id, "label": batch.label, "status": batch.status,
        "total_jobs": batch.total_jobs, "completed_jobs": batch.completed_jobs,
        "failed_jobs": batch.failed_jobs, "created_at": batch.created_at.isoformat(),
        "finished_at": batch.finished_at.isoformat() if batch.finished_at else None,
        "params": json.loads(batch.params_json) if batch.params_json else {},
        "result": None,
    }
    row["data_scope"] = archived_data_scope(row["params"], require_view=True)
    if batch.status in ("queued", "running"):
        return row

    cached = None
    if batch.result_summary_json and batch.result_summary_json != "{}":
        cached = json.loads(batch.result_summary_json)
        # A legacy partial summary has no publication status.  Rebuild it when
        # failures are known so it can no longer leak a partial portfolio VaR.
        if not cached.get("publication_status") and batch.failed_jobs:
            cached = None
        elif cached.get("details_version") == 1:
            row["result"] = cached
            return row

    jobs = session.exec(select(ComputeJob).where(ComputeJob.batch_id == batch_id)).all()
    result_summary = _aggregate_var_jobs(jobs, row["params"])
    if cached is not None:
        _add_archived_details(cached, result_summary)
        result_summary = cached
    elif result_summary["publication_status"] == "incomplete" and batch.status != "cancelled":
        row["status"] = "failed"
    if not consultation_mode():
        batch.status = row["status"]
        batch.result_summary_json = json.dumps(result_summary)
        session.add(batch)
        session.commit()

    row["result"] = result_summary
    return row


def _archived_es_details(batch: ComputeBatch, session: Session, tail_deal_ids: Collection[int] | None):
    if batch.status in ("queued", "running"):
        raise HTTPException(409, "L’étude VaR est encore en cours.")

    params = json.loads(batch.params_json or "{}")
    jobs = session.exec(select(ComputeJob).where(ComputeJob.batch_id == batch.id)).all()
    rebuilt = _aggregate_var_jobs(jobs, params, tail_deal_ids=tail_deal_ids)
    reduced = rebuilt.get("global_status") == "incomplete"
    detailed = (rebuilt.get("reduced_scope") if reduced else rebuilt) or {}
    cached = json.loads(batch.result_summary_json or "{}")
    published = (cached.get("reduced_scope") if reduced else cached) or {}
    has_publication = bool(cached.get("publication_status"))
    if has_publication and cached.get("global_status") != rebuilt.get("global_status"):
        raise HTTPException(409, "Le périmètre archivé diffère de celui de l’ES publié.")

    for method in ("historical", "parametric"):
        after = detailed.get(method)
        if not after or not after.get("es_tails"):
            raise HTTPException(404, "Le détail des scénarios doit être disponible pour les deux méthodes.")
        before = published.get(method)
        if has_publication:
            if not before or not _same_var_measures(before, after):
                raise HTTPException(409, "Les scénarios archivés ne se réconcilient pas avec l’ES publié.")
            previous = {row["deal_id"]: row["loss_eur"] for row in before.get("es_contributions", [])}
            if any(row["loss_eur"] != previous.get(row["deal_id"], row["loss_eur"])
                   for row in after["es_contributions"] if row["deal_id"] in after["es_tails"]):
                raise HTTPException(409, "Les scénarios archivés ne se réconcilient pas avec l’ES publié.")
    return params, detailed, reduced


@router.get("/var/{batch_id}/deals/{deal_id}/es-scenarios")
def get_var_deal_es_scenarios(
    batch_id: int,
    deal_id: int,
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    batch = _owned_var_batch(batch_id, current, session)
    _, detailed, _ = _archived_es_details(batch, session, (deal_id,))
    return {
        method: {
            "loss_eur": next(row["loss_eur"] for row in detailed[method]["es_contributions"] if row["deal_id"] == deal_id),
            "scenarios": detailed[method]["es_tails"][deal_id],
        }
        for method in ("historical", "parametric")
    }


@router.get("/var/{batch_id}/es-export", response_class=Response, responses={
    200: {"content": {XLSX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}}},
})
def export_var_es(
    batch_id: int,
    current: Annotated[User, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
):
    from ..core.var_export import build_var_es_workbook

    batch = _owned_var_batch(batch_id, current, session)
    params, detailed, reduced = _archived_es_details(batch, session, None)
    label = re.sub(r"[^A-Za-z0-9-]+", "-", batch.label.removeprefix("VaR — ")).strip("-")[:80]
    filename = f"VaR-ES-{label or 'portefeuille'}-{batch_id}.xlsx"
    return Response(
        build_var_es_workbook(batch.label, batch_id, params, detailed, reduced),
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )
