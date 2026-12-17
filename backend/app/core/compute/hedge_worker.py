"""Own the process of one persistent hedge study."""

from multiprocessing import get_context, parent_process
import os
from time import monotonic

from .windows_worker import WindowsWorker


HEDGE_TIMEOUT_SECONDS = 1800.


def _run_study(run_id, stopping):
    from ...db.database import engine
    from ...services.hedge_studies import _worker

    _worker(engine, run_id, stopping)


def _run_spawned_study(run_id, stop):
    parent = parent_process()
    _run_study(run_id, lambda: stop.is_set() or (parent is not None and not parent.is_alive()))


def _run_windows_study(channel, run_id):
    def stopping():
        # The parent closes the pipe on cancellation or when the server exits.
        try:
            return channel.poll()
        except OSError:
            return True

    _run_study(run_id, stopping)


def _wait_for_study(process, stopping, cancel, deadline):
    while process.is_alive() and not stopping() and monotonic() < deadline:
        process.join(timeout=.25)
    if not process.is_alive():
        return ("failed", "Processus de calcul de couverture interrompu") if process.exitcode else None
    if stopping():
        cancel()
        process.join(timeout=3.)
        return "cancelled", "Calcul annulé"
    return "failed", "Durée maximale du calcul de couverture dépassée"


def _terminate_if_alive(process):
    if process.is_alive():
        process.terminate()
        process.join()


def run_hedge_process(run_id, stopping):
    """Return a terminal status and message when the owned process cannot finish."""
    if stopping():
        return "cancelled", "Calcul annulé"
    context = get_context("spawn")
    deadline = monotonic() + HEDGE_TIMEOUT_SECONDS
    if os.name == "nt":
        parent, child = context.Pipe()
        with parent, child:
            process = WindowsWorker(child)
            try:
                child.close()
                parent.send((_run_windows_study, run_id))
                return _wait_for_study(process, stopping, parent.close, deadline)
            finally:
                _terminate_if_alive(process)

    stop = context.Event()
    process = context.Process(target=_run_spawned_study, args=(run_id, stop), daemon=True)
    try:
        process.start()
        return _wait_for_study(process, stopping, stop.set, deadline)
    finally:
        _terminate_if_alive(process)
        process.close()
