#!/usr/bin/env python3
"""Daemon worker for the generic compute module (backend/app/core/compute/).

Polls compute_batches for queued (or stale-running, i.e. abandoned by a
crashed worker) work, executes every job of a claimed batch in parallel
(ProcessPoolExecutor by default — see core/compute/executor.py for why
threads don't help the PayScript engine), and persists each job's result as
soon as it completes so a caller can poll progress without waiting for the
whole batch to drain.

Optional standalone runner for the generic queue. The Structura server
dispatches VaR studies automatically through the same batch executor.

Usage (from the repo root):
    .venv\\Scripts\\python.exe backend\\scripts\\run_compute_worker.py
    .venv\\Scripts\\python.exe backend\\scripts\\run_compute_worker.py --once
    .venv\\Scripts\\python.exe backend\\scripts\\run_compute_worker.py --poll-seconds 5 --max-workers 4
    .venv\\Scripts\\python.exe backend\\scripts\\run_compute_worker.py --threads   # only for an I/O-bound pricer, see executor.py
"""
from __future__ import annotations
import argparse
import logging
import os
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.app.db.database import engine, init_db
from backend.app.core.compute.batch_worker import process_next_batch as run_next_batch


def process_next_batch(worker_name: str, max_workers: int, use_processes: bool,
                       job_timeout_seconds: float = 300.0) -> bool:
    return run_next_batch(engine, worker_name, max_workers, use_processes, job_timeout_seconds)


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--once", action="store_true",
                   help="Traite au plus un batch puis quitte (pas de boucle de poll)")
    p.add_argument("--poll-seconds", type=float, default=2.0,
                   help="Intervalle entre deux vérifications de la file quand elle est vide (défaut: 2s)")
    p.add_argument("--max-workers", type=int, default=4,
                   help="Nombre de jobs traités en parallèle par batch (défaut: 4)")
    p.add_argument("--threads", action="store_true",
                   help="Utilise des threads au lieu de processus — déconseillé pour du repricing "
                        "PayScript (voir core/compute/executor.py), réservé à un pricer externe I/O-bound")
    p.add_argument("--job-timeout-seconds", type=float, default=300.0,
                   help="Durée maximale d'un job avant arrêt de sa fenêtre (défaut: 300s)")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    init_db()
    worker_name = f"{socket.gethostname()}-{os.getpid()}"
    print(f"Compute worker '{worker_name}' démarré "
          f"(max_workers={args.max_workers}, {'threads' if args.threads else 'processus'}) "
          f"— Ctrl+C pour arrêter.")

    while True:
        did_work = process_next_batch(
            worker_name, args.max_workers, use_processes=not args.threads,
            job_timeout_seconds=args.job_timeout_seconds)
        if args.once:
            break
        if not did_work:
            time.sleep(args.poll_seconds)


if __name__ == "__main__":
    # Required on Windows: multiprocessing uses spawn (no fork), which
    # re-imports this module in every worker process — without this guard,
    # each spawned worker would re-run main() itself instead of just
    # importing run_batch's target function.
    main()
