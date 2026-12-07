"""Own the process of one persistent hedge study."""

from multiprocessing import get_context, parent_process
from time import monotonic


HEDGE_TIMEOUT_SECONDS = 1800.


def _run_study(run_id, stop):
    from ...db.database import engine
    from ...services.hedge_studies import _worker

    parent = parent_process()
    _worker(engine, run_id, lambda: stop.is_set() or (parent is not None and not parent.is_alive()))


def run_hedge_process(run_id, stopping):
    """Return a terminal status and message when the owned process cannot finish."""
    if stopping():
        return "cancelled", "Calcul annulé"
    context = get_context("spawn")
    stop = context.Event()
    deadline = monotonic() + HEDGE_TIMEOUT_SECONDS
    process = context.Process(target=_run_study, args=(run_id, stop), daemon=True)
    try:
        process.start()
        while process.is_alive() and not stopping() and monotonic() < deadline:
            process.join(timeout=.25)
        if not process.is_alive():
            return ("failed", "Processus de calcul de couverture interrompu") if process.exitcode else None
        if stopping():
            stop.set()
            process.join(timeout=3.)
            return "cancelled", "Calcul annulé"
        return "failed", "Durée maximale du calcul de couverture dépassée"
    finally:
        if process.is_alive():
            process.terminate()
            process.join()
        process.close()
