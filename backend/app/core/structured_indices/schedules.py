"""Contractual SX5E fixing dates for the Athena research interface."""

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Literal

from dateutil.relativedelta import relativedelta

from ..calendar_budget import check_dates
from ..calendars import BusinessDayConvention, adjust
from ..schedule import StubConvention, Tenor, generate_observation_schedule


FOLLOWING_PREFIX = "SX5E-FOLLOWING-"
Adjustment = Literal["none", "market_closed"]


@lru_cache(maxsize=1)
def calendar_reference() -> str:
    import exchange_calendars
    import holidays

    return f"{FOLLOWING_PREFIX}V1|XEUR:{exchange_calendars.__version__}|TARGET:{holidays.__version__}"


@dataclass(frozen=True)
class ScheduledObservation:
    theoretical_date: date
    observation_date: date
    payment_date: date
    adjustment: Adjustment


def skipped_observations(first_call_months: int | None, maturity_months: int, interval: int) -> int:
    """Contractual periods accrued before the first eligible call period."""
    if first_call_months is None:
        return 0
    if not interval <= first_call_months <= maturity_months or first_call_months % interval:
        raise ValueError("Le premier rappel doit être un multiple de la fréquence des constats, "
                         "compris entre la première période et la maturité.")
    return first_call_months // interval - 1


@lru_cache(maxsize=256)
def following_schedule(theoretical_strike: date, maturity_months: int, interval: int,
                       settlement_lag: int, first_call_months: int | None = None,
                       ) -> tuple[date, tuple[ScheduledObservation, ...]]:
    """One immutable schedule per candidate, reused when validating live positions."""
    if maturity_months % interval:
        raise ValueError("La fréquence des constats doit diviser la maturité.")
    skipped = skipped_observations(first_call_months, maturity_months, interval)
    check_dates(theoretical_strike)
    convention = BusinessDayConvention.FOLLOWING
    strike = adjust(theoretical_strike, "XEUR", convention)
    first = strike + relativedelta(months=interval)
    last = strike + relativedelta(months=maturity_months)
    check_dates(strike, last)
    grid = generate_observation_schedule(
        first, last, strike, Tenor(interval, "M"), StubConvention.SHORT_LAST,
        observation_calendar="XEUR", convention=convention,
        settlement_calendar="TARGET", settlement_lag=settlement_lag,
    )
    observations = tuple(
        ScheduledObservation(raw, day, payment, "none" if raw == day else "market_closed")
        for raw, day, payment in zip(grid["raw_dates"], grid["dates"], grid["payment_dates"], strict=True)
    )
    if len(observations) != maturity_months // interval:
        raise ValueError(f"Nombre de constats incohérent pour le strike du {strike}.")
    # A scenario can change the tenor and the observation grid independently.
    # Check every anniversary before dropping the initial non-call periods.
    for rank, event in enumerate(observations, start=1):
        expected = strike + relativedelta(months=rank * interval)
        if event.theoretical_date != expected:
            raise ValueError(f"Le constat {rank} du strike du {strike} doit être ancré au {expected}.")
    return strike, observations[skipped:]
