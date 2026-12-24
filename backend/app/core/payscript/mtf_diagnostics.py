"""Financial checks and projection assumptions for the equity MtF."""

import math
from statistics import NormalDist
from typing import Literal

import numpy as np
from pydantic import BaseModel, FiniteFloat, Field


class PhysicalProjection(BaseModel):
    """Constant annualized instantaneous returns, ordered as the contract basket."""

    convention: Literal["total_return", "risk_premium"]
    values: list[FiniteFloat] = Field(min_length=1)

    def validate_market(self, model, underlyings):
        if len(self.values) != len(underlyings):
            raise ValueError("Renseignez un rendement économique pour chaque sous-jacent du panier.")
        if model not in {"constant", "localvol", "heston", "lsv"}:
            raise ValueError("La projection P/Q n'est pas définie pour ce modèle de volatilité.")
        if any(u.get("fx_mode") in {"quanto", "compo"} or u.get("ccyh")
               or u.get("sigma_fx", 0.) * u.get("rho_sfx", 0.)
               for u in underlyings):
            raise ValueError("La dynamique physique d'un sous-jacent quanto n'est pas définie en P/Q.")

    def drift_shift(self, step_forwards):
        values = np.asarray(self.values, dtype=float)
        if self.convention == "total_return":
            return values - np.asarray(step_forwards, dtype=float)[:, None]
        return np.broadcast_to(values, (len(step_forwards), len(values)))

    def disclosure(self, model, underlyings):
        volatility = {
            "constant": "unchanged",
            "localvol": "frozen_risk_neutral_surface",
            "heston": "risk_neutral_variance_dynamics",
            "lsv": "risk_neutral_variance_dynamics_and_leverage",
        }[model]
        return dict(convention=self.convention, values=list(self.values), volatility=volatility,
                    basket=[u.get("ticker") or u.get("name") for u in underlyings])


_NORMAL_95 = 1.959963984540054
_MIN_NORMAL_SAMPLE = 50


def _roundoff_pct(reference, reconstructed):
    # The reference estimate and reference-level JSON presentation may round
    # separately to four decimals in percentage points of nominal.
    return 0.0001 + 1e-12 * max(1., abs(reference), abs(reconstructed))


def tower_check(mark, marks_pct, settled_flows, discount, reference_pct, reference_ci95=None,
                inner_mean_var_pct2=None):
    """Reconstruct P₀ from path contributions in percentage points of nominal.

    The covariance of realized cash and continuation is retained. Nested path
    means already contain inner MC noise. If conditional sampling variances
    are available, report its contribution separately without adding it twice.
    """
    mark_discount = discount(mark)
    remaining = np.asarray(marks_pct, dtype=float) * mark_discount
    paid = np.fromiter(
        (100 * sum(f["amount"] * discount(f["payment_t"]) for f in row
                   if 0 < f["payment_t"] <= mark + 1e-9) for row in settled_flows),
        dtype=float, count=remaining.size,
    )
    contributions = remaining + paid
    average = float(contributions.mean())
    difference = average - reference_pct
    sampling_se = None
    if contributions.size > 1:
        # Demean relative to an actual observation before forming differences
        # around the mean. Identical contributions then give exactly zero.
        centered = contributions - contributions[0]
        sampling_se = float(centered.std(ddof=1) / math.sqrt(contributions.size))
    reference_se = ((reference_ci95[1] - reference_ci95[0]) / (2 * _NORMAL_95)
                    if reference_ci95 is not None else None)
    total_se = math.hypot(sampling_se, reference_se) if sampling_se is not None and reference_se is not None else None
    inner_se = (float(math.sqrt(np.sum(inner_mean_var_pct2))) * mark_discount / contributions.size
                if inner_mean_var_pct2 is not None else None)
    outer_se = (math.sqrt(max(0., sampling_se**2 - inner_se**2))
                if sampling_se is not None and inner_se is not None else None)
    margin = _NORMAL_95 * total_se if total_se is not None else None
    roundoff_pct = _roundoff_pct(reference_pct, average)
    return dict(
        t=mark, p0_pct=reference_pct, discount_factor=mark_discount,
        discounted_mtm_pct=float(remaining.mean()), discounted_cash_pct=float(paid.mean()),
        reconstructed_pct=average, difference_pct=difference, absolute_error_pct=abs(difference),
        difference_bp=100 * difference, sampling_se_pct=sampling_se, reference_se_pct=reference_se,
        inner_se_pct=inner_se, outer_se_pct=outer_se, combined_se_pct=total_se,
        standardized_score=difference / total_se if total_se is not None and total_se > roundoff_pct else None,
        sample_count=contributions.size,
        difference_ci95_pct=None if margin is None else [difference - margin, difference + margin],
        status=("indeterminate" if margin is None else
                "compatible" if abs(difference) <= margin + roundoff_pct else "outside_interval"),
    )


def simultaneous_tower_check(rows):
    """Approximate normal Bonferroni bands, valid for dependent horizons.

    Every horizon uses its paired mark-plus-cash sample and the common,
    independently simulated P₀. Bonferroni does not require independent
    horizons, and the same P₀ uncertainty is already included in each SE.
    """
    checks = [row["tower_check"] for row in rows]
    stochastic_count = sum(bool(check["combined_se_pct"]) for check in checks)
    critical = (NormalDist().inv_cdf(1. - .05 / (2 * stochastic_count))
                if stochastic_count else None)
    for check in checks:
        se = check["combined_se_pct"]
        difference = check["difference_pct"]
        rounding = _roundoff_pct(check["p0_pct"], check["reconstructed_pct"])
        if se is None or (se > 0 and check["sample_count"] < _MIN_NORMAL_SAMPLE):
            check.update(simultaneous_ci95_pct=None, simultaneous_status="insufficient_samples")
            continue
        margin = se * critical if se else 0.
        check.update(
            simultaneous_ci95_pct=[difference - margin, difference + margin],
            simultaneous_status="outside_interval" if abs(difference) > margin + rounding else "compatible",
        )
    outside = sum(check["simultaneous_status"] == "outside_interval" for check in checks)
    insufficient = sum(check["simultaneous_status"] == "insufficient_samples" for check in checks)
    scores = [abs(check["standardized_score"]) for check in checks if check["standardized_score"] is not None]
    return dict(
        method="bonferroni_normal", confidence_level=.95, n_dates=len(checks), critical_score=critical,
        outside_dates=outside, insufficient_dates=insufficient,
        pointwise_outside_dates=sum(check["status"] == "outside_interval" for check in checks),
        max_abs_score=max(scores, default=None),
        status="outside_interval" if outside else "insufficient_samples" if insufficient else "compatible",
    )
