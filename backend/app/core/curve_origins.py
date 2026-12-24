"""Versioned provenance for the deterministic rates and dividend inputs."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CurveOrigin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    origin: Literal["legacy", "valuation_market", "issuance_market"]
    reference_date: date | None = None
    market_as_of: date | None = None
    source: str | None = Field(default=None, max_length=160)
    snapshot_id: str | None = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def check_dates(self):
        if self.origin != "legacy" and self.reference_date is None:
            raise ValueError("La date de référence des courbes de marché est obligatoire.")
        if self.market_as_of and self.reference_date and self.market_as_of > self.reference_date:
            raise ValueError("La date de marché des courbes ne peut pas suivre leur date de référence.")
        return self


def describe_curve_origin(
    origin: CurveOrigin | None, valuation: date, *, has_rates: bool, has_dividends: bool,
) -> dict:
    """Resolve the time basis at the boundary, before replay or market access."""
    origin = origin if origin is not None else CurveOrigin(origin="legacy")
    if origin.origin != "legacy" and origin.reference_date != valuation:
        raise ValueError(
            f"La date de référence des courbes ({origin.reference_date}) doit correspondre à "
            f"l’origine de valorisation ({valuation}). Renseignez les courbes de cette date."
        )
    warning = None
    if origin.origin == "legacy" and (has_rates or has_dividends):
        warning = (
            "Origine historique des courbes. En cours de vie, les taux zéro restent décalés "
            "selon la convention Legacy du Pricer et les tranches de dividendes restantes "
            "sont reprises. Renseignez une origine datée pour des courbes de marché résiduelles."
        )
    return {
        **origin.model_dump(mode="json"),
        "valuation_date": valuation.isoformat(),
        "interest_rate": "continuous_zero_rates" if has_rates else "flat_continuous_rate",
        "dividend": "piecewise_constant_forward_yield" if has_dividends else "flat_continuous_yield",
        "tenor": "legacy_pricer_axis" if origin.origin == "legacy" else "years_from_curve_reference",
        "day_count": "calendar_days_over_365.25",
        "compounding": "continuous",
        "interpolation": "linear_zero_rates",
        "extrapolation": "constant_endpoint",
        "projection": "deterministic_forward_from_valuation",
        "warning": warning,
    }


def describe_request_curves(request, valuation: date) -> dict | None:
    origin = getattr(request, "curve_origin", None)
    has_rates = bool(getattr(request, "yield_curve", []))
    has_dividends = any(getattr(underlying, "dividend_curve", ()) for underlying in request.underlyings)
    if origin is None and not has_rates and not has_dividends:
        return None
    convention = describe_curve_origin(origin, valuation, has_rates=has_rates, has_dividends=has_dividends)
    if (origin is not None and origin.origin == "issuance_market"
            and getattr(request, "strike_date", None) is not None and valuation > request.strike_date):
        raise ValueError("Pour une valorisation après le fixing initial, renseignez des courbes de marché résiduelles.")
    return convention


def describe_booked_mtm_curves(
    market: dict, valuation: date, *, manual_rate: bool, dividend_sources: dict | None = None,
) -> dict:
    """Expose the frozen-input convention of the legacy deal valuation route."""
    snapshot_origin = market.get("curve_origin")
    booked_pillars = bool(market.get("yieldCurve")) and not manual_rate
    return {
        "version": 1,
        "origin": "legacy",
        "valuation_date": valuation.isoformat(),
        "snapshot_curve_origin": snapshot_origin if isinstance(snapshot_origin, dict) else None,
        "interest_rate": ("booked_zero_pillars_on_residual_clock" if booked_pillars
                          else "manual_flat_rate" if manual_rate else "booked_flat_rate"),
        "dividend_sources": dividend_sources,
        "warning": (
            "La courbe de taux du booking est réutilisée sur l’axe résiduel. Cette convention "
            "historique du deal ne représente pas une nouvelle courbe de marché ni une "
            "courbe forward issue du booking."
        ) if booked_pillars else None,
    }
