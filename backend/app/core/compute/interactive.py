"""Interactive pricing off the request thread: warm processes, a deadline,
cancellation (P1-4).

The Pricer used to run its Monte Carlo inside the HTTP request, on a server
thread: no deadline, no way to stop it, and a script that loops held the
thread until the server was restarted. Closing the browser changed nothing.

Here each calculation runs in a separate worker process that the server can
kill. Workers are started ahead of time: a fresh process on Windows spends 4
to 7 seconds importing the application before it can price anything
(measured 19/11/2026), against about a millisecond for a warm one. A worker
that is killed — cancellation, deadline, client gone — is replaced in the
background; the others keep running.

Not the DB queue of queue_store.py: that one waits for a worker daemon
started separately, which is right for a VaR study and wrong for a price the
user is waiting for on screen. Jobs live in memory and die with the server,
like the HTTP request they replace.
"""
from __future__ import annotations

import collections
import logging
import multiprocessing
import os
import threading
import time
import traceback
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from importlib import import_module
from multiprocessing.connection import wait as wait_for_connections
from typing import Any, Callable

from .pricing_progress import progress_sink, scenario_progress_sink
from .windows_worker import WindowsWorker

logger = logging.getLogger(__name__)

# "app" under run.py, "backend.app" under pytest: the worker imports the
# same package as the server.
_PACKAGE = __name__.rsplit(".core.", 1)[0]

DEFAULT_WORKERS = 2
DEFAULT_TIMEOUT_SECONDS = 600.0
WORKER_STARTUP_SECONDS = 20.0
# A job nobody has asked about for this long is stopped: the Pricer polls
# about twice a second, and a background tab is throttled to once a minute.
DEFAULT_ABANDON_SECONDS = 120.0
# Terminal jobs stay readable this long, then are forgotten.
RETENTION_SECONDS = 600.0
MAX_ACTIVE_PER_USER = 4

TERMINAL = frozenset({"done", "failed", "cancelled", "timeout", "abandoned"})


def _env_number(name: str, default: float, cast=float, minimum=None):
    try:
        value = cast(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(minimum, value) if minimum is not None else value


# ── What runs inside a worker ──────────────────────────────────────

# The Pricer's analyses, run like the price (P1-4, second step). Each takes
# only its validated request.
ANALYSES = {
    "profile": ("api.pricing", "profile_endpoint"),
    "paths": ("api.pricing", "paths_endpoint"),
    "proba": ("api.pricing", "proba_endpoint"),
    "backtest": ("api.pricing", "backtest_endpoint"),
    "backtest_compare": ("api.pricing", "backtest_compare_endpoint"),
    "mtf": ("api.pricing", "mtf_endpoint"),
    "mtf_drilldown": ("api.pricing", "mtf_drilldown_endpoint"),
    "solve": ("api.simulation", "solve_endpoint"),
    "grid": ("api.simulation", "grid_endpoint"),
}
# The stress scenarios and the MtF comparison start their own process pool
# in the server. A worker is a daemon process, forbidden to have children, and
# killing it would leave its pool running. They run instead in a thread of
# the server, one at a time: cancellation, deadline and abandonment reach
# their pools through executor.ambient_cancel, which terminates the pool's
# processes — the same stop a long batch already had.
POOL_ANALYSES = {
    "scenarios": ("api.scenarios", "scenarios_endpoint"),
    "mtf_compare": ("api.pricing", "mtf_comparison_endpoint"),
}
POOL_CONCURRENCY = 1
# One MtF request can use the full MtF memory budget. A comparison already
# admits the combined cost of its two legs. The server owns this reservation
# for both HTTP calls and jobs, including those it sends to other processes.
MTF_KINDS = frozenset({"mtf", "mtf_drilldown", "mtf_compare"})
_mtf_slot = threading.Lock()
_mtf_reserved_by_runner = ContextVar("structura_mtf_reserved_by_runner", default=False)
# A backtest over years of history, a candidate comparison, a solver or a
# grid can legitimately run longer than a price: their deadline is longer.
LONG_RUNNING = frozenset({"backtest", "backtest_compare", "solve", "grid", "mtf", "mtf_compare", "mtf_drilldown", "scenarios"})
LONG_TIMEOUT_SECONDS = 1800.0


def with_mtf_reservation(endpoint):
    """Reserve the per-service MtF slot for a synchronous call."""
    @wraps(endpoint)
    def reserved(*args, **kwargs):
        if _mtf_reserved_by_runner.get():
            return endpoint(*args, **kwargs)
        if not _mtf_slot.acquire(blocking=False):
            from fastapi import HTTPException
            raise HTTPException(429, "Un Mark to Future est déjà en cours. Relancez le calcul à sa fin.")
        try:
            return endpoint(*args, **kwargs)
        finally:
            _mtf_slot.release()
    return reserved


def _run_dispatched(target, kind, request):
    """The supervisor retains ownership while this job runs its route."""
    token = _mtf_reserved_by_runner.set(kind in MTF_KINDS)
    try:
        return target(kind, request)
    finally:
        _mtf_reserved_by_runner.reset(token)


def execute(kind: str, request: Any) -> dict:
    """Run one interactive calculation through its HTTP endpoint function,
    so the queued path returns exactly what the synchronous route returns."""
    from fastapi import HTTPException
    from fastapi.encoders import jsonable_encoder

    if kind == "price":
        endpoint = import_module(f"{_PACKAGE}.api.pricing").price_endpoint
        call = lambda: endpoint(request)                          # noqa: E731
    elif kind in ANALYSES or kind in POOL_ANALYSES:
        module, name = ANALYSES.get(kind) or POOL_ANALYSES[kind]
        endpoint = getattr(import_module(f"{_PACKAGE}.{module}"), name)
        call = lambda: endpoint(request)                          # noqa: E731
    elif kind in ("in_life", "implied_funding"):
        module = import_module(f"{_PACKAGE}.api.inlife")
        endpoint = module.price_in_life if kind == "in_life" else module.implied_funding
        # The user only gates the route (get_current_pricer), checked by the
        # server before the job was accepted; the calculation never reads it.
        call = lambda: endpoint(request, None)                    # noqa: E731
    else:
        return dict(ok=False, status_code=400, detail=f"Calcul inconnu : {kind!r}.")
    try:
        return dict(ok=True, result=jsonable_encoder(call()))
    except HTTPException as error:
        return dict(ok=False, status_code=error.status_code, detail=error.detail)
    except Exception as error:                                     # noqa: BLE001
        return dict(ok=False, status_code=500,
                    detail=f"Erreur interne du calcul ({type(error).__name__}).",
                    traceback=traceback.format_exc())


WARM_MODULES = ("api.pricing", "api.inlife", "api.simulation")


def _worker_main(connection, target, warm_modules) -> None:
    for name in warm_modules:
        import_module(f"{_PACKAGE}.{name}")
    connection.send(("ready", None, None))
    while True:
        try:
            message = connection.recv()
        except (EOFError, OSError):          # the server is gone
            return
        if message is None:
            return
        job_id, kind, request = message
        token = progress_sink.set(lambda phase: connection.send(("progress", job_id, phase)))
        try:
            outcome = _run_dispatched(target, kind, request)
        except BaseException as error:       # noqa: BLE001 — must answer
            outcome = dict(ok=False, status_code=500,
                           detail=f"Erreur interne du calcul ({type(error).__name__}).",
                           traceback=traceback.format_exc())
        finally:
            progress_sink.reset(token)
        try:
            connection.send(("result", job_id, outcome))
        except (EOFError, OSError):
            return


# ── Server side ────────────────────────────────────────────────────

@dataclass
class Job:
    id: str
    user_id: int | None
    kind: str
    request: Any
    created: float = field(default_factory=time.monotonic)
    status: str = "queued"
    phase: str | None = None
    started: float | None = None
    finished: float | None = None
    last_seen: float = field(default_factory=time.monotonic)
    cancel_requested: bool = False
    outcome: dict | None = None
    cancel_event: threading.Event | None = None      # pool analyses, run in a thread
    continue_in_background: bool = False
    scenario_progress: dict | None = None
    mtf_reserved: bool = False

    def reserve_mtf(self) -> bool:
        if self.mtf_reserved or self.kind not in MTF_KINDS:
            return True
        self.mtf_reserved = _mtf_slot.acquire(blocking=False)
        return self.mtf_reserved

    def release_mtf(self) -> None:
        if self.mtf_reserved:
            self.mtf_reserved = False
            _mtf_slot.release()

    def snapshot(self, position: int | None = None) -> dict:
        now = time.monotonic()
        body = dict(job_id=self.id, kind=self.kind, status=self.status,
                    queue_position=position,
                    elapsed_ms=round(1000 * ((self.finished or now) - self.started))
                    if self.started else 0)
        if self.continue_in_background:
            body["continue_in_background"] = True
        if self.status == "queued":
            body["queued_ms"] = round(1000 * (now - self.created))
        elif self.kind == "scenarios" and self.started is not None:
            body["queued_ms"] = round(1000 * (self.started - self.created))
        if self.scenario_progress is not None:
            body["scenario_progress"] = self.scenario_progress
        if self.phase is not None:
            body["phase"] = self.phase
        if self.status == "done":
            body["result"] = self.outcome["result"]
        elif self.status in TERMINAL:
            body["status_code"] = (self.outcome or {}).get("status_code")
            body["detail"] = (self.outcome or {}).get("detail")
        return body


class _Slot:
    def __init__(self, context, target, warm_modules):
        parent, child = context.Pipe()
        self.connection = parent
        self.process = None
        try:
            if os.name == "nt":
                self.process = WindowsWorker(child)
                self.connection.send((_worker_main, target, warm_modules))
            else:
                self.process = context.Process(target=_worker_main, args=(child, target, warm_modules),
                                               name="structura-pricing", daemon=True)
                self.process.start()
        except BaseException:
            if self.process is not None and self.process.pid is not None:
                self.stop(kill=True)
            else:
                parent.close()
            raise
        finally:
            child.close()
        self.started_at = time.monotonic()
        self.ready = False
        self.job: Job | None = None

    def stop(self, *, kill: bool) -> None:
        try:
            if kill:
                self.process.terminate()
            else:
                self.connection.send(None)
        except (OSError, ValueError):
            pass
        self.process.join(timeout=2.0)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(timeout=2.0)
        self.connection.close()


class QueueFull(Exception):
    pass


class InteractiveRunner:
    """Warm worker processes and an in-memory queue of interactive jobs."""

    def __init__(self, workers: int | None = None, *, timeout: float | None = None,
                 abandon_after: float | None = None, retention: float = RETENTION_SECONDS,
                 startup_timeout: float = WORKER_STARTUP_SECONDS,
                 target: Callable[[str, Any], dict] = execute,
                 warm_modules: tuple[str, ...] = WARM_MODULES,
                 max_active_per_user: int = MAX_ACTIVE_PER_USER,
                 pool_target: Callable[[str, Any], dict] = execute,
                 pool_kinds: frozenset[str] = frozenset(POOL_ANALYSES)):
        self.workers = workers or _env_number("STRUCTURA_PRICING_WORKERS", DEFAULT_WORKERS, int, 1)
        self.timeout = timeout or _env_number("STRUCTURA_PRICING_TIMEOUT_SECONDS",
                                              DEFAULT_TIMEOUT_SECONDS, float, 1.0)
        self.abandon_after = abandon_after or DEFAULT_ABANDON_SECONDS
        self.startup_timeout = startup_timeout
        self.retention = retention
        self.max_active_per_user = max_active_per_user
        self._target, self._warm = target, warm_modules
        self._context = multiprocessing.get_context("spawn")
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._queue: collections.deque[str] = collections.deque()
        self._slots: list[_Slot] = []
        self._pool_target, self._pool_kinds = pool_target, pool_kinds
        self._threads: dict[str, Job] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def timeout_for(self, kind: str) -> float:
        return max(self.timeout, LONG_TIMEOUT_SECONDS) if kind in LONG_RUNNING else self.timeout

    # -- lifecycle --

    def start(self) -> "InteractiveRunner":
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._supervise, name="structura-pricing-supervisor",
                                                daemon=True)
                self._thread.start()
        return self

    def shutdown(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10.0)
        with self._lock:
            slots, self._slots = self._slots, []
            for job_id in list(self._queue):
                self._finish(self._jobs[job_id], "cancelled", dict(
                    status_code=503, detail="Serveur arrêté pendant le calcul."))
            self._queue.clear()
        for slot in slots:
            if slot.job is not None and slot.job.status == "running":
                self._finish(slot.job, "cancelled", dict(status_code=503,
                                                         detail="Serveur arrêté pendant le calcul."))
            slot.stop(kill=slot.job is not None or not slot.ready)
            if slot.job is not None and not slot.process.is_alive():
                slot.job.release_mtf()
        with self._lock:
            for job in self._threads.values():
                job.cancel_event.set()           # run_batch stops its pool
                if job.status == "running":
                    self._finish(job, "cancelled", dict(status_code=503,
                                                        detail="Serveur arrêté pendant le calcul."))

    # -- requests --

    def submit(self, kind: str, request: Any, user_id: int | None, *,
               continue_in_background: bool = False) -> dict:
        self.start()
        with self._lock:
            active = sum(1 for job in self._jobs.values()
                         if job.user_id == user_id and job.status in ("queued", "running"))
            if active >= self.max_active_per_user:
                raise QueueFull(f"{active} calculs déjà en cours pour cet utilisateur : "
                                "attendez leur fin ou annulez-en un.")
            job = Job(uuid.uuid4().hex, user_id, kind, request,
                      continue_in_background=continue_in_background)
            self._jobs[job.id] = job
            self._queue.append(job.id)
            return self._snapshot(job, len(self._queue))

    def status(self, job_id: str, user_id: int | None) -> dict | None:
        with self._lock:
            job = self._owned(job_id, user_id)
            if job is None:
                return None
            job.last_seen = time.monotonic()
            position = (list(self._queue).index(job.id) + 1) if job.status == "queued" else None
            return self._snapshot(job, position)

    def _snapshot(self, job: Job, position: int | None):
        state = job.snapshot(position)
        if job.status == "queued" and job.kind not in self._pool_kinds:
            if not any(slot.ready and not slot.connection.closed and slot.process.is_alive() for slot in self._slots):
                state["phase"] = "starting_worker"
        return state

    def cancel(self, job_id: str, user_id: int | None) -> dict | None:
        with self._lock:
            job = self._owned(job_id, user_id)
            if job is None:
                return None
            if job.status == "queued":
                self._queue.remove(job.id)
                self._finish(job, "cancelled", dict(status_code=499, detail="Calcul annulé."))
            elif job.status == "running":
                job.cancel_requested = True     # the supervisor kills its worker
            return job.snapshot()

    def wait(self, job_id: str, user_id: int | None, timeout: float) -> dict | None:
        """Test and script helper: poll until the job is terminal."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.status(job_id, user_id)
            if state is None or state["status"] in TERMINAL:
                return state
            time.sleep(0.05)
        return self.status(job_id, user_id)

    def _owned(self, job_id, user_id):
        job = self._jobs.get(job_id)
        return job if job is not None and job.user_id == user_id else None

    # -- supervisor --

    def _finish(self, job: Job, status: str, outcome: dict | None) -> None:
        job.status, job.outcome, job.finished = status, outcome, time.monotonic()

    def _supervise(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:                                      # noqa: BLE001
                logger.exception("Superviseur du pricing interactif : cycle en échec")
                time.sleep(0.5)

    def _tick(self) -> None:
        with self._lock:
            self._slots = [slot for slot in self._slots if self._alive(slot)]
            while len(self._slots) < self.workers:
                try:
                    self._slots.append(_Slot(self._context, self._target, self._warm))
                except OSError:
                    logger.exception("Impossible de démarrer un processus de pricing")
                    break
            connections = [slot.connection for slot in self._slots if not slot.connection.closed]
        if connections:
            ready = wait_for_connections(connections, timeout=0.1)
        else:
            self._stop.wait(0.5)
            ready = ()
        with self._lock:
            for slot in self._slots:
                if slot.connection in ready:
                    self._receive(slot)
            self._enforce_deadlines()
            self._dispatch()
            self._forget_old()

    def _alive(self, slot: _Slot) -> bool:
        if slot.process.is_alive() and not slot.connection.closed:
            if slot.ready or time.monotonic() - slot.started_at < self.startup_timeout:
                return True
            logger.warning("Processus de pricing %s non prêt après %g s : remplacement.",
                           slot.process.pid, self.startup_timeout)
            slot.stop(kill=True)
            return False
        if slot.job is not None and slot.job.status == "running":
            self._finish(slot.job, "failed", dict(
                status_code=500, detail="Le processus de calcul s'est arrêté pendant le pricing."))
            logger.error("Processus de pricing arrêté (code %s) pendant %s",
                         slot.process.exitcode, slot.job.kind)
        if not slot.connection.closed:
            slot.stop(kill=slot.process.is_alive())
        elif slot.process.is_alive():
            slot.stop(kill=True)
        if slot.process.is_alive():
            return True              # Retain any reservation until the process exits.
        if slot.job is not None:
            slot.job.release_mtf()
        return False

    def _receive(self, slot: _Slot) -> None:
        try:
            tag, job_id, outcome = slot.connection.recv()
        except (EOFError, OSError):
            slot.connection.close()            # _alive() replaces it next tick
            return
        if tag == "ready":
            slot.ready = True
            return
        job = slot.job
        if job is None or job.id != job_id or job.status != "running":
            return
        if tag == "progress":
            job.phase = outcome
            return
        slot.job = None
        job.release_mtf()
        if outcome.get("ok"):
            self._finish(job, "done", outcome)
            return
        if outcome.get("traceback"):
            logger.error("Pricing interactif %s en échec\n%s", job.kind, outcome["traceback"])
        self._finish(job, "failed", dict(status_code=outcome.get("status_code", 500),
                                         detail=outcome.get("detail")))

    def _enforce_deadlines(self) -> None:
        now = time.monotonic()
        for job in [job for job in self._threads.values() if job.status == "running"]:
            stop = self._deadline(job, now)
            if stop is not None:
                job.cancel_event.set()           # run_batch terminates the pool's processes
                self._finish(job, *stop)
        for slot in self._slots:
            job = slot.job
            stop = self._deadline(job, now) if job is not None and job.status == "running" else None
            if stop is None:
                continue
            self._finish(job, *stop)
            slot.stop(kill=True)               # replaced on the next tick

    def _deadline(self, job: Job, now: float):
        if job.cancel_requested:
            return "cancelled", dict(status_code=499, detail="Calcul annulé.")
        if now - job.started > self.timeout_for(job.kind):
            logger.warning("Pricing interactif %s interrompu après %g s", job.kind, self.timeout_for(job.kind))
            return "timeout", dict(status_code=504, detail=(
                f"Calcul interrompu après {self.timeout_for(job.kind):g} s. Réduisez le nombre de "
                "trajectoires ou de Greeks, ou vérifiez que le script se termine."))
        if self._is_abandoned(job, now):
            return "abandoned", dict(status_code=499, detail="Calcul arrêté : plus aucun écran ne le suivait.")
        return None

    def _is_abandoned(self, job: Job, now: float) -> bool:
        return not job.continue_in_background and now - job.last_seen > self.abandon_after

    def _dispatch(self) -> None:
        ready = [slot for slot in self._slots
                 if slot.ready and not slot.connection.closed and slot.process.is_alive()]
        idle = [slot for slot in ready if slot.job is None]
        now = time.monotonic()
        waiting: collections.deque[str] = collections.deque()
        while self._queue:
            job_id = self._queue.popleft()
            job = self._jobs[job_id]
            if job.status != "queued":
                continue
            if self._is_abandoned(job, now):
                self._finish(job, "abandoned", dict(
                    status_code=499, detail="Calcul arrêté : plus aucun écran ne le suivait."))
                continue
            if job.kind in self._pool_kinds:
                if len(self._threads) < POOL_CONCURRENCY and job.reserve_mtf():
                    self._start_thread(job)
                    continue
            elif idle and job.reserve_mtf():
                slot = idle.pop()
                slot.job = job
                try:
                    slot.connection.send((job.id, job.kind, job.request))
                except Exception as error:
                    self._finish(job, "failed", dict(status_code=500, detail=(
                        f"Envoi du calcul impossible ({type(error).__name__}).")))
                    slot.connection.close()   # _alive() reaps the slot before releasing the job.
                    continue
                job.status, job.started = "running", time.monotonic()
                continue
            if job.kind not in self._pool_kinds and not ready and now - job.created > 2 * self.startup_timeout:
                self._finish(job, "failed", dict(status_code=503, detail=(
                    "Les processus de pricing n’ont pas démarré. Relancez le calcul."
                )))
                continue
            waiting.append(job_id)
        self._queue = waiting

    def _start_thread(self, job: Job) -> None:
        job.cancel_event = threading.Event()
        job.status, job.started = "running", time.monotonic()
        self._threads[job.id] = job
        try:
            threading.Thread(target=self._run_in_thread, args=(job,), name="structura-pricing-pool",
                             daemon=True).start()
        except RuntimeError as error:
            self._threads.pop(job.id)
            job.release_mtf()
            self._finish(job, "failed", dict(status_code=500, detail=(
                f"Démarrage du calcul impossible ({type(error).__name__}).")))

    def _run_in_thread(self, job: Job) -> None:
        from .executor import ambient_cancel
        token = ambient_cancel.set(job.cancel_event.is_set)

        def report(progress: dict) -> None:
            with self._lock:
                if job.status == "running":
                    job.scenario_progress = progress

        def report_phase(phase: str) -> None:
            with self._lock:
                if job.status == "running":
                    job.phase = phase

        scenario_token = scenario_progress_sink.set(report if job.kind == "scenarios" else None)
        phase_token = progress_sink.set(report_phase if job.kind == "mtf_compare" else None)
        try:
            outcome = _run_dispatched(self._pool_target, job.kind, job.request)
        except BaseException as error:                             # noqa: BLE001 — must answer
            outcome = dict(ok=False, status_code=500,
                           detail=f"Erreur interne du calcul ({type(error).__name__}).",
                           traceback=traceback.format_exc())
        finally:
            scenario_progress_sink.reset(scenario_token)
            progress_sink.reset(phase_token)
            ambient_cancel.reset(token)
        with self._lock:
            # The slot frees only once the pool is really stopped.
            self._threads.pop(job.id, None)
            job.release_mtf()
            if job.status != "running":          # cancelled, timed out or abandoned meanwhile
                return
            if outcome.get("ok"):
                self._finish(job, "done", outcome)
                return
            if outcome.get("traceback"):
                logger.error("Pricing interactif %s en échec\n%s", job.kind, outcome["traceback"])
            self._finish(job, "failed", dict(status_code=outcome.get("status_code", 500),
                                             detail=outcome.get("detail")))

    def _forget_old(self) -> None:
        now = time.monotonic()
        for job_id in [job.id for job in self._jobs.values()
                       if job.status in TERMINAL and now - job.finished > self.retention]:
            del self._jobs[job_id]


_runner: InteractiveRunner | None = None
_runner_lock = threading.Lock()


def get_runner() -> InteractiveRunner:
    global _runner
    with _runner_lock:
        if _runner is None:
            _runner = InteractiveRunner()
        return _runner


def warm_runner() -> None:
    get_runner().start()


def shutdown_runner() -> None:
    global _runner
    with _runner_lock:
        runner, _runner = _runner, None
    if runner is not None:
        runner.shutdown()
