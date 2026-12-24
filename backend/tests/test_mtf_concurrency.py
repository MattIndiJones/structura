"""MtF reserves one calculation across the service's direct and queued routes."""

import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.app.api import pricing
from backend.app.core.compute.interactive import InteractiveRunner, Job, with_mtf_reservation
from backend.tests.pricing_job_targets import mtf_reservation_probe
from backend.tests.test_pricing_jobs import _running


USER = 1


@with_mtf_reservation
def direct_probe():
    return "available"


def test_fan_and_comparison_reserve_until_the_worker_or_pool_has_stopped():
    pool_started = threading.Event()
    pool_finished = threading.Event()

    def comparison(_kind, _request):
        pool_started.set()
        pool_finished.wait(20)
        return dict(ok=True, result=None)

    runner = InteractiveRunner(workers=2, warm_modules=(), target=mtf_reservation_probe, pool_target=comparison)
    try:
        first = runner.submit("mtf", "hold", USER)["job_id"]
        assert _running(runner, first, USER)["status"] == "running"
        compare = runner.submit("mtf_compare", None, USER)["job_id"]
        drill = runner.submit("mtf_drilldown", "detail", USER)["job_id"]
        price = runner.submit("price", "ordinary", USER)["job_id"]
        assert runner.wait(price, USER, 30)["result"]["request"] == "ordinary"
        assert runner.status(compare, USER)["status"] == "queued"
        assert runner.status(drill, USER)["status"] == "queued"
        for endpoint in (pricing.mtf_endpoint, pricing.mtf_comparison_endpoint, pricing.mtf_drilldown_endpoint):
            with pytest.raises(HTTPException) as busy:
                endpoint(None)
            assert busy.value.status_code == 429

        runner.cancel(first, USER)
        assert pool_started.wait(20)
        assert runner.status(first, USER)["status"] == "cancelled"
        runner.cancel(compare, USER)
        assert runner.wait(compare, USER, 20)["status"] == "cancelled"
        assert runner.status(drill, USER)["status"] == "queued"
        with pytest.raises(HTTPException) as busy:
            direct_probe()
        assert busy.value.status_code == 429
        pool_finished.set()
        assert runner.wait(drill, USER, 30)["result"]["request"] == "detail"
        assert direct_probe() == "available"
    finally:
        pool_finished.set()
        runner.shutdown()


@pytest.mark.parametrize(("fault", "status_code"), [("crash", 500), ("refuse", 422)])
def test_mtf_slot_is_reusable_after_a_worker_failure(fault, status_code):
    runner = InteractiveRunner(workers=2, warm_modules=(), target=mtf_reservation_probe)
    try:
        job = runner.submit("mtf", fault, USER)["job_id"]
        next_job = runner.submit("mtf", "next", USER)["job_id"]
        failed = runner.wait(job, USER, 30)
        assert (failed["status"], failed["status_code"]) == ("failed", status_code)
        assert runner.wait(next_job, USER, 30)["result"]["request"] == "next"
        assert direct_probe() == "available"
    finally:
        runner.shutdown()


def test_direct_mtf_blocks_the_queue_until_its_error_and_shutdown_releases_the_next_job():
    runner = InteractiveRunner(workers=2, warm_modules=(), target=mtf_reservation_probe)
    jobs = []

    @with_mtf_reservation
    def direct_failure():
        jobs.append(runner.submit("mtf", "hold", USER)["job_id"])
        price = runner.submit("price", "ordinary", USER)["job_id"]
        assert runner.wait(price, USER, 30)["status"] == "done"
        assert runner.status(jobs[0], USER)["status"] == "queued"
        raise ValueError("invalid calculation")

    try:
        with pytest.raises(ValueError, match="invalid calculation"):
            direct_failure()
        assert _running(runner, jobs[0], USER)["status"] == "running"
    finally:
        runner.shutdown()
    assert runner.status(jobs[0], USER)["status"] == "cancelled"
    assert direct_probe() == "available"


def test_failed_dispatch_keeps_the_reservation_until_the_worker_is_reaped():
    class BrokenConnection:
        closed = False

        def send(self, _message):
            raise OSError("pipe unavailable")

        def close(self):
            self.closed = True

    alive = True

    def stop(*, kill):
        nonlocal alive
        assert kill
        alive = False

    runner = InteractiveRunner()
    slot = SimpleNamespace(ready=True, job=None, connection=BrokenConnection(), stop=stop,
                           process=SimpleNamespace(is_alive=lambda: alive))
    job = Job("dispatch", USER, "mtf", None)
    runner._slots.append(slot)
    runner._queue.append(job.id)
    runner._jobs[job.id] = job
    try:
        runner._dispatch()
        assert runner.status(job.id, USER)["status"] == "failed"
        with pytest.raises(HTTPException) as busy:
            direct_probe()
        assert busy.value.status_code == 429
        assert not runner._alive(slot)
        assert direct_probe() == "available"
    finally:
        job.release_mtf()
