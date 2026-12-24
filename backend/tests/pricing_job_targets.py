"""Calculations for test_pricing_jobs.py, importable by a spawned worker."""
import os
from pathlib import Path
import time


def run(kind, request):
    if kind == "price":                  # routes test: the validated request crossed over
        return dict(ok=True, result=dict(script=request.script, pid=os.getpid()))
    if kind == "echo":
        return dict(ok=True, result=dict(request=request, pid=os.getpid()))
    if kind == "sleep":
        time.sleep(request)
        return dict(ok=True, result=dict(slept=request, pid=os.getpid()))
    if kind == "refuse":
        return dict(ok=False, status_code=422, detail="Script invalide.")
    if kind == "crash":
        os._exit(3)
    raise RuntimeError("calcul cassé")


def stall_first_worker(connection, target, warm_modules):
    marker = Path(os.environ["STRUCTURA_TEST_WORKER_STARTED"])
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        from backend.app.core.compute.interactive import _worker_main

        _worker_main(connection, target, warm_modules)
    else:
        time.sleep(30)


def stall_worker(connection, target, warm_modules):
    time.sleep(30)


def price_with_slow_shock(payload):
    if payload["spot_shock"] == .1:
        time.sleep(2.)
    return {"price": 1.}


def mtf_reservation_probe(_kind, request):
    """Run a controlled calculation in a real, disposable worker."""
    if request == "hold":
        time.sleep(30)
    if request == "crash":
        os._exit(3)
    if request == "refuse":
        return dict(ok=False, status_code=422, detail="Script invalide.")
    return dict(ok=True, result=dict(request=request, pid=os.getpid()))
