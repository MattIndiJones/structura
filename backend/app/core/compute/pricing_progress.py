"""Optional progress reporting for prices executed by an interactive worker."""
from contextvars import ContextVar
from typing import Callable


progress_sink: ContextVar[Callable[[str], None] | None] = ContextVar("pricing_progress", default=None)
scenario_progress_sink: ContextVar[Callable[[dict], None] | None] = ContextVar("scenario_progress", default=None)


def report_pricing_progress(phase: str) -> None:
    sink = progress_sink.get()
    if sink is not None:
        sink(phase)
