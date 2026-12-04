"""Drain a durable compute batch for the server or the standalone worker."""
from __future__ import annotations

from collections.abc import Callable
import json
import logging
from multiprocessing.context import BaseContext
import time

from sqlalchemy.engine import Engine
from sqlmodel import Session

from .executor import run_batch
from .pricers.athena import ATHENA_JOB_KINDS
from .queue_store import (
    claim_next_batch, finalize_batch, lease_is_active, pending_jobs,
    record_job_result, release_batch, renew_lease,
)
from ..structured_indices.rates_credit_evidence import RESEARCH_RATES_JOB_KINDS


VAR_JOB_KIND = "var_scenario"
logger = logging.getLogger(__name__)


def process_next_batch(
    engine: Engine,
    worker_name: str,
    max_workers: int,
    use_processes: bool,
    job_timeout_seconds: float = 300.0,
    *,
    kind: str | None = None,
    stopping: Callable[[], bool] | None = None,
    process_context: BaseContext | None = None,
) -> bool:
    """Claim and finish one batch. Return False if no batch is claimable."""
    with Session(engine) as session:
        batch = claim_next_batch(session, worker_name, kind=kind)
        if not batch:
            return False
        batch_id, job_kind, lease_token = batch.id, batch.kind, batch.lease_token
        params = json.loads(batch.params_json or "{}")

    workers = max(1, min(max_workers, int(params.get("max_workers", max_workers))))
    window = workers * 2
    timeout = float(params.get("job_timeout_seconds", job_timeout_seconds))
    research_pool = job_kind in ATHENA_JOB_KINDS or job_kind in RESEARCH_RATES_JOB_KINDS
    warm_pool = research_pool or job_kind == VAR_JOB_KIND
    logger.info("Worker %s : lot %s (%s), fenêtre de %s tâches", worker_name, batch_id, job_kind, window)
    last_heartbeat = 0.0

    def is_stopping():
        return stopping is not None and stopping()

    def on_result(job_id, result):
        if not is_stopping():
            with Session(engine) as session:
                record_job_result(session, job_id, result.ok, result.result, result.error, lease_token=lease_token)

    def tick():
        nonlocal last_heartbeat
        now = time.monotonic()
        if now - last_heartbeat >= 10.0:
            with Session(engine) as session:
                renew_lease(session, batch_id, lease_token)
            last_heartbeat = now

    def cancelled_or_lease_lost():
        if is_stopping():
            return True
        with Session(engine) as session:
            return not lease_is_active(session, batch_id, lease_token)

    def take_jobs(limit):
        if is_stopping():
            return []
        with Session(engine) as session:
            if not renew_lease(session, batch_id, lease_token):
                return []
            jobs = pending_jobs(session, batch_id, limit=limit, lease_token=lease_token)
            return [(job.id, json.loads(job.payload_json)) for job in jobs]

    try:
        while jobs := take_jobs(window):
            run_batch(
                job_kind, jobs, max_workers=workers, use_processes=research_pool or use_processes,
                on_result=on_result, should_cancel=cancelled_or_lease_lost, on_tick=tick,
                job_timeout_seconds=timeout, window_size=window,
                more_jobs=take_jobs if warm_pool else None, process_context=process_context,
            )
            if cancelled_or_lease_lost():
                return True
        if not is_stopping():
            with Session(engine) as session:
                final = finalize_batch(session, batch_id, lease_token=lease_token)
                if final:
                    logger.info("Worker %s : lot %s %s (%s réussies, %s en échec)", worker_name, batch_id,
                                final.status, final.completed_jobs, final.failed_jobs)
        return True
    finally:
        if is_stopping():
            with Session(engine) as session:
                release_batch(session, batch_id, lease_token)
