"""Installation-local dispatch for VaR, with a CPU process pool per study."""
from __future__ import annotations

import logging
from multiprocessing import get_context
import os
from threading import Event, Lock, Thread

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from .batch_worker import VAR_JOB_KIND, process_next_batch
from ...db.models import ComputeBatch


logger = logging.getLogger(__name__)


class VarWorker:
    def __init__(self, engine: Engine):
        self._engine = engine
        self._lock = Lock()
        self._wake = Event()
        self._stop = Event()
        self._thread: Thread | None = None

    def _has_unfinished_studies(self) -> bool:
        with Session(self._engine) as session:
            return session.exec(select(ComputeBatch.id).where(
                ComputeBatch.kind == VAR_JOB_KIND, ComputeBatch.total_jobs > 0,
                ComputeBatch.status.in_(["queued", "running"]),
            ).limit(1)).first() is not None

    def resume(self) -> None:
        if self._has_unfinished_studies():
            self.wake()

    def wake(self) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            self._wake.set()
            if self._thread is None or not self._thread.is_alive():
                self._thread = Thread(target=self._serve, name="Structura VaR worker", daemon=True)
                self._thread.start()

    def _serve(self) -> None:
        name = f"structura-var-{os.getpid()}"
        context = get_context("spawn")
        logger.info("Worker VaR %s démarré", name)
        while not self._stop.is_set():
            # Clear before querying so a submission during the scan can wake the wait.
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                if process_next_batch(self._engine, name, 4, True, kind=VAR_JOB_KIND,
                                      stopping=self._stop.is_set, process_context=context):
                    continue
                retry_in = 5 if self._has_unfinished_studies() else None
            except Exception:
                logger.exception("Échec du worker VaR. La file sera relue.")
                retry_in = 5
            self._wake.wait(retry_in)

    def close(self) -> None:
        with self._lock:
            self._stop.set()
            self._wake.set()
            thread = self._thread
        if thread:
            thread.join()
