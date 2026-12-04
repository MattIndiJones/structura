"""Batch and replay the daily fictional Research rolls through the existing queue."""

import json
from typing import Annotated

from fastapi import APIRouter
from pydantic import Field
from sqlmodel import select

from ..core.product.models import FrozenModel
from ..core.structured_indices.rates_credit import RatesCreditPrepareRequest, prepare_rates_credit
from ..core.structured_indices.rates_credit_evidence import (
    Digest, RESEARCH_RATES_ISSUE, RESEARCH_RATES_MTM, ResearchReceipt, sign_preparation, verify_research_receipt,
)
from ..core.structured_indices.rates_credit_long import SCENARIOS, make_plan
from ..core.structured_indices.rates_credit_roll import replay_roll
from ..core.structured_indices.schemas import Reference
from ..core.valuation_context import json_transport_fingerprint
from ..db.models import ComputeBatch, ComputeJob
from ..services.common_market import configured_root

from .research_rates_credit import (
    Database, ResearchBatch, ResearchBatchTicket, ResearchUser, _MAX_JOBS, _fail, _raise_known, _require_engine,
    _submit, receipt_signing_secret,
)


router = APIRouter(prefix="/api/v1/structured-indices/rates-credit", tags=["structured-indices"])


class LongScenario(FrozenModel):
    scenario_id: Reference
    version: Digest


class LongRun(LongScenario):
    run_id: Reference
    plan_fingerprint: Digest
    expected_engine_fingerprint: Digest


class LongBatch(LongRun):
    number: Annotated[int, Field(ge=0, lt=128, strict=True)]


class LongReplay(LongRun):
    batch_ids: Annotated[tuple[int, ...], Field(min_length=1, max_length=128)]


def _resolve(body):
    root = configured_root()
    if root is None:
        _fail("SYNTHETIC_CATALOGUE_UNAVAILABLE", "Le référentiel commun de recette doit être configuré.", 503)
    if body.scenario_id not in SCENARIOS:
        raise ValueError("Ce scénario ne propose pas de backtest quotidien sur vingt ans.")
    return make_plan(root.resolve(), body.scenario_id, body.version)


def _chunks(plan):
    jobs = {"issue": [], "mtm": []}
    for session in plan["sessions"]:
        for job in session["jobs"]:
            jobs[job["operation"]].append((session["day"], session["cutoff"], job))
    return [(kind, values[start:start + _MAX_JOBS])
            for kind, values in jobs.items() for start in range(0, len(values), _MAX_JOBS)]


def _prepared(plan, user_id, secret):
    records = {}
    for vintage in plan["millesimes"]:
        millesime = prepare_rates_credit(RatesCreditPrepareRequest.model_validate(vintage))
        proof = sign_preparation(millesime.fingerprint, user_id, secret)
        records[vintage["millesime_id"]] = {"millesime": millesime, "preparation_proof": proof}
    return records


def _batch_request(body, number, chunk, prepared, label):
    kind, entries = chunk
    batch = ResearchBatch.model_validate({
        "run_id": body.run_id, "request_key": f"long:{body.run_id}:{number}", "label": label,
        "expected_engine_fingerprint": body.expected_engine_fingerprint,
        "jobs": [{**prepared[job["millesime_id"]], "job_id": job["job_id"], "market": job["market"],
                  "valuation_date": day, "cutoff": cutoff} for day, cutoff, job in entries],
    })
    return kind, batch


def _resolved_run(body):
    _require_engine(body.expected_engine_fingerprint)
    scenario, plan, _, digest = _resolve(body)
    if digest != body.plan_fingerprint:
        _fail("RESEARCH_PLAN_UNAVAILABLE", "Le plan figé de ce calcul ne correspond plus à la recette disponible.", 409)
    return scenario, plan, _chunks(plan)


@router.post("/long-plan")
def long_plan(body: LongScenario, current: ResearchUser):
    try:
        scenario, plan, _, digest = _resolve(body)
        return {"plan_fingerprint": digest, "engine_fingerprint": _require_engine(None),
                "sessions": len(plan["sessions"]), "start": scenario["start"], "end": scenario["end"],
                "batches": [{"kind": kind, "jobs": len(entries)} for kind, entries in _chunks(plan)]}
    except (OSError, ValueError, KeyError) as exc:
        _raise_known(ValueError(str(exc)))


@router.post("/long-batches", status_code=202)
def long_batch(body: LongBatch, current: ResearchUser, session: Database) -> ResearchBatchTicket:
    try:
        scenario, plan, chunks = _resolved_run(body)
        if body.number >= len(chunks):
            raise ValueError("Numéro de lot hors du plan figé.")
        prepared = _prepared(plan, current.id, receipt_signing_secret())
        kind, batch = _batch_request(body, body.number, chunks[body.number], prepared, scenario["label"])
        return _submit(session, current, batch, kind)
    except (OSError, ValueError, KeyError) as exc:
        _raise_known(ValueError(str(exc)))


def _read_receipts(session, batch, expected, body, current, secret):
    records = session.exec(select(ComputeJob).where(ComputeJob.batch_id == batch.id)
                           .order_by(ComputeJob.job_index)).all()
    if len(records) != len(expected.jobs):
        raise ValueError("Le lot de recette ne contient pas tous les jobs attendus.")
    for row, job in zip(records, expected.jobs, strict=True):
        signed = json.loads(row.result_json)
        receipt = ResearchReceipt.model_validate(signed["receipt"])
        envelope = json.loads(row.payload_json)
        if (row.status != "done" or receipt.run_id != body.run_id or receipt.job_id != job.job_id
                or not verify_research_receipt(receipt, envelope["job"], signed["result"], current.id, secret)):
            raise ValueError(f"Le reçu du job {job.job_id} n’a pas pu être vérifié.")
        yield receipt.job_id, signed


@router.post("/long-replay")
def long_replay(body: LongReplay, current: ResearchUser, session: Database):
    try:
        scenario, plan, chunks = _resolved_run(body)
        if len(set(body.batch_ids)) != len(body.batch_ids) or len(body.batch_ids) != len(chunks):
            raise ValueError("Les lots fournis ne couvrent pas le plan complet.")
        secret = receipt_signing_secret()
        prepared = _prepared(plan, current.id, secret)
        evidence = {}
        for number, (batch_id, chunk) in enumerate(zip(body.batch_ids, chunks, strict=True)):
            batch = session.get(ComputeBatch, batch_id)
            if batch is None or batch.user_id != current.id:
                _fail("RESEARCH_BATCH_NOT_FOUND", "Lot de calcul introuvable.", 404)
            operation, expected = _batch_request(body, number, chunk, prepared, scenario["label"])
            params = json.loads(batch.params_json)
            if (batch.kind != (RESEARCH_RATES_ISSUE if operation == "issue" else RESEARCH_RATES_MTM)
                    or batch.status != "completed" or params.get("run_id") != body.run_id
                    or params.get("engine_fingerprint") != body.expected_engine_fingerprint
                    or params.get("request_sha256") != json_transport_fingerprint(expected.model_dump(mode="json"))):
                raise ValueError("Un lot ne correspond pas au plan figé ou son calcul est incomplet.")
            evidence.update(_read_receipts(session, batch, expected, body, current, secret))
        replay = replay_roll({**plan, "run_id": body.run_id}, evidence)
        return {**replay, "pricing_fingerprint": json_transport_fingerprint(
            {key: item["result"] for key, item in evidence.items()})}
    except (OSError, ValueError, KeyError) as exc:
        _raise_known(ValueError(str(exc)))
