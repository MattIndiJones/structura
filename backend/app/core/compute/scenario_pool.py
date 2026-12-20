"""Bounded repricing workers with timestamps taken in the pricing process."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import multiprocessing
from multiprocessing.connection import Connection, wait
import os
import time
from typing import Any

from .executor import ambient_cancel
from .pricers.scenario_grid import price_scenario_grid_job
from .windows_worker import WindowsWorker


WORKER_START_TIMEOUT_SECONDS = 45.0
CELL_TIMEOUT_SECONDS = 300.0


def _worker_main(connection: Connection, price: Callable[[dict], dict]) -> None:
    # Import the pricing engine before telling the parent the worker is ready.
    # On a cold Windows launch its imports belong to startup, not to the cell.
    from ..payscript import engine  # noqa: F401

    with connection:
        connection.send(("ready", None))
        while True:
            try:
                payload = connection.recv()
            except (EOFError, OSError):
                return
            if payload is None:
                return
            started = time.monotonic()
            connection.send(("started", started))
            try:
                result = price(payload)
            except Exception as exc:
                connection.send(("failed", (time.monotonic(), str(exc) or type(exc).__name__)))
            else:
                connection.send(("done", (time.monotonic(), result)))


@dataclass(frozen=True)
class ScenarioTiming:
    job_id: int
    wait_ms: int
    compute_ms: int


class ScenarioPoolError(ValueError):
    def __init__(self, message: str, timing: ScenarioTiming | None = None, *,
                 status_code: int = 422, phase: str = "compute"):
        super().__init__(message)
        self.timing = timing
        self.status_code = status_code
        self.phase = phase


@dataclass
class _Worker:
    connection: Connection
    process: Any
    created: float
    ready: bool = False
    job_id: int | None = None
    dispatched: float | None = None
    started: float | None = None

    @classmethod
    def start(cls, context, price: Callable[[dict], dict]) -> _Worker:
        parent, child = context.Pipe()
        process = None
        try:
            if os.name == "nt":
                # The desktop launcher can hang in multiprocessing's Windows
                # spawn. Reuse its isolated-pipe process bootstrap.
                process = WindowsWorker(child)
                parent.send((_worker_main, price))
            else:
                process = context.Process(target=_worker_main, args=(child, price), daemon=True)
                process.start()
        except BaseException:
            if process is not None and process.pid is not None:
                cls(parent, process, time.monotonic()).stop(kill=True)
            else:
                parent.close()
            raise
        finally:
            child.close()
        return cls(parent, process, time.monotonic())

    def stop(self, *, kill: bool) -> None:
        try:
            if self.process.is_alive():
                if kill:
                    self.process.terminate()
                else:
                    self.connection.send(None)
        except (OSError, ValueError):
            pass
        self.process.join(timeout=1.0)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(timeout=1.0)
        self.connection.close()

    def timing(self, queued: float, now: float) -> ScenarioTiming:
        assert self.job_id is not None
        started = self.started if self.started is not None else now
        return ScenarioTiming(self.job_id, round(1000 * (started - queued)), round(1000 * (now - started)))


def run_scenario_pool(
    jobs: list[tuple[int, dict]],
    max_workers: int,
    report: Callable[[list[ScenarioTiming], list[ScenarioTiming]], None],
    *,
    cell_timeout: float = CELL_TIMEOUT_SECONDS,
    worker_timeout: float = WORKER_START_TIMEOUT_SECONDS,
    price: Callable[[dict], dict] = price_scenario_grid_job,
) -> tuple[dict[int, dict], list[ScenarioTiming]]:
    """Keep waiting cells in the supervisor; give each ready worker one cell."""
    if not jobs:
        return {}, []
    context = multiprocessing.get_context("spawn")
    should_cancel = ambient_cancel.get()
    queued = time.monotonic()
    waiting = iter(jobs)
    workers: list[_Worker] = []
    results: dict[int, dict] = {}
    timings: list[ScenarioTiming] = []
    finished = False
    try:
        for _ in range(max(1, min(len(jobs), max_workers))):
            try:
                workers.append(_Worker.start(context, price))
            except (OSError, ValueError) as exc:
                raise ScenarioPoolError("Impossible de démarrer un processus de scénarios.",
                                        status_code=503, phase="startup") from exc
        while len(results) < len(jobs):
            if should_cancel is not None and should_cancel():
                raise ScenarioPoolError("Calcul annulé.", status_code=499, phase="cancelled")
            connections = wait([worker.connection for worker in workers], timeout=.25)
            for worker in workers:
                if worker.connection in connections:
                    try:
                        event, data = worker.connection.recv()
                    except (EOFError, OSError) as exc:
                        timing = worker.timing(queued, time.monotonic()) if worker.job_id is not None else None
                        phase = "compute" if worker.started is not None else "wait" if worker.ready else "startup"
                        raise ScenarioPoolError("Un processus de scénarios s’est arrêté.", timing,
                                                status_code=503, phase=phase) from exc
                    if event == "ready":
                        worker.ready = True
                    elif event == "started":
                        worker.started = data
                    else:
                        ended, payload = data
                        timing = worker.timing(queued, ended)
                        if event == "failed":
                            raise ScenarioPoolError(payload, timing)
                        if ended - worker.started > cell_timeout:
                            raise ScenarioPoolError(f"Le calcul a dépassé {cell_timeout:g} s.", timing, status_code=504)
                        results[timing.job_id] = payload
                        timings.append(timing)
                        worker.job_id = worker.dispatched = worker.started = None
                if worker.ready and worker.job_id is None:
                    task = next(waiting, None)
                    if task is not None:
                        worker.job_id, payload = task
                        worker.dispatched = time.monotonic()
                        try:
                            worker.connection.send(payload)
                        except (OSError, ValueError) as exc:
                            raise ScenarioPoolError("Impossible d’envoyer le scénario au processus.",
                                                    worker.timing(queued, time.monotonic()),
                                                    status_code=503, phase="wait") from exc

            now = time.monotonic()
            active = [worker.timing(queued, now) for worker in workers if worker.started is not None]
            report(timings, active)
            for worker in workers:
                if worker.started is not None and now - worker.started > cell_timeout:
                    raise ScenarioPoolError(f"Le calcul a dépassé {cell_timeout:g} s.", worker.timing(queued, now),
                                            status_code=504)
                if not worker.ready and now - worker.created > worker_timeout:
                    raise ScenarioPoolError(f"Un processus de scénarios n’a pas démarré après {worker_timeout:g} s.",
                                            status_code=503, phase="startup")
                if (worker.dispatched is not None and worker.started is None
                        and now - worker.dispatched > worker_timeout):
                    raise ScenarioPoolError(
                        f"Le processus n’a pas commencé le scénario après {worker_timeout:g} s.",
                        worker.timing(queued, now),
                        status_code=503, phase="wait",
                    )
        finished = True
        return results, timings
    finally:
        for worker in workers:
            worker.stop(kill=not finished)
