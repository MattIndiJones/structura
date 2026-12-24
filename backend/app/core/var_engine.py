"""VaR/ES engine — the business logic layer on top of core/compute/. Owns
everything specific to "what is a market scenario" and "what does a VaR
study's results mean"; core/compute/ itself stays product-agnostic (see its
own docstring) and never imports anything from this module.

Three responsibilities:
  1. build_deal_scenario_base() — extracts the pure-data equivalent of
     core/deal_valuation.py:mtm_core's ctx for one active deal, ONCE, so every
     scenario job for that deal can share it (the replay itself is cheap —
     no Monte Carlo — recomputing it per scenario would be wasted work, and
     more importantly the compiled objects in _mtm_core's ctx can't cross a
     process boundary anyway — see pricers/var_scenario.py).
  2. Scenario generators — historical (real day-over-day moves replayed) and
     parametric (correlated draws calibrated on the same historical data),
     per the VaR chantier discussion: both run in the same study, side by
     side, never blended into one number.
  3. aggregate_var() — turns a list of per-scenario book ΔMtM (EUR) into
     VaR/ES/percentiles/worst-scenarios.

Both scenario methods deliberately return the SAME shape (spot_pct per
ticker, vol_pts per ticker, a single global corr_delta) so
apply_scenario_to_deal_base() and the compute job payload never need to know
which method produced a given scenario.

Data contract this whole module leans on: `prices` is always
market_data.load_hist_prices()'s own {ticker: [close, ...]} shape, where
EVERY requested ticker's list is exactly as long as the shared `dates` list
(load_hist_prices already reindexes/ffills/bfills to one common DataFrame) —
so no per-ticker ragged-length handling is needed, only "this ticker
couldn't be fetched at all" needs a guard."""
from __future__ import annotations
from .product.calendar import freeze_calendar
from collections.abc import Sequence
import json
import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from sqlmodel import Session

from .calibration import realized_market


VAR_VOL_WINDOW = 20
PARAMETRIC_VOL_MODEL = "rolling-realized-vol-per-underlying-v1"
FX_SCENARIO_MODEL = "joint-spot-fx-translation-v1"


# ── 1. Pure-data deal context (residual leg) ─────────────────────────

def build_deal_scenario_base(deal, session: Session, n_paths: int = 3000) -> dict:
    """Wraps deal_valuation.mtm_core to get the residual ctx once, then
    strips it down to plain JSON-safe data — see pricers/var_scenario.py's
    docstring for exactly which fields and why.

    Returns {"skipped": True, "reason": ...} instead of raising whenever the
    deal can't be repriced right now (resolved_pending, maturity reached,
    missing market data...).  The API keeps that exclusion explicit: it does
    not publish a VaR for the requested portfolio and automatically computes a
    separately labelled VaR on the fixed calculable subset when one exists."""
    from .deal_valuation import MtmRequest, mtm_core
    from ..services.product_repository import ProductError, load_product
    from fastapi import HTTPException

    if getattr(deal, "product_id", None) is None:
        return {"skipped": True, "reason": {
            "code": "DEAL_PRODUCT_MISSING",
            "message": "Le deal ne possède pas de Product canonique.",
        }}
    try:
        product = load_product(session, deal.product_id)
    except ProductError as exc:
        return {"skipped": True, "reason": {"code": exc.code, "message": str(exc)}}

    try:
        mtm_payload, ctx = mtm_core(deal, session, n_paths, MtmRequest())
    except HTTPException as e:
        return {"skipped": True, "reason": e.detail}
    if ctx is None:
        return {"skipped": True, "reason": mtm_payload.get("message", "résolution en attente")}

    if ctx.get("settlement_claim"):
        return {
            "deal_id": deal.id,
            "reference": deal.reference,
            "devise": deal.devise,
            "nominal": deal.nominal,
            "mtm_before": mtm_payload["mtm"],
            "tickers": [],
            "data_provider": (mtm_payload.get("market_used", {})
                              .get("data", {}).get("provider")),
            "base": {
                **ctx["claim_inputs"],
                "settlement_claim": True,
                "n_paths": 0,
            },
        }

    market = json.loads(deal.market_snapshot_json) if deal.market_snapshot_json else {}
    terms = product.terms

    return {
        "deal_id": deal.id,
        "reference": deal.reference,
        "devise": deal.devise,
        "nominal": deal.nominal,
        "mtm_before": mtm_payload["mtm"],
        "tickers": ctx["tickers"],
        "data_provider": (mtm_payload.get("market_used", {})
                          .get("data", {}).get("provider")),
        "base": {
            "script_text": terms.script,
            "frozen_calendar": freeze_calendar(ctx["compiled"]),
            "constat_values": terms.constats.to_dict(),
            "value_date": terms.value_date.isoformat(),
            # Sans ces deux-la le worker ne peut pas resoudre un calendrier
            # portant une convention ou un decalage de reglement.
            "strike_date": terms.strike_date.isoformat(),
            "settlement_ccy": terms.settlement_ccy.strip().upper(),
            "T_elapsed": ctx["T_elapsed"],
            "contractual_maturity_t": next((event.contract_times[0] for event in ctx["residual_script"].events
                                            if event.type == "AT_MATURITY" and event.contract_times), None),
            # La coupe passé / vie restante du MtM : le worker doit couper le
            # calendrier au même endroit, sinon la jambe choquée reprice un
            # autre produit que celui dont elle mesure le choc.
            "passe_jusqu_a": ctx.get("passe_jusqu_a"),
            "state": ctx["state"],
            "norm_spots": list(ctx["norm_spots"]),
            "engine_uls": ctx["engine_uls"],
            "corr": ctx["corr"],
            "r_frac": ctx["r_frac"],
            "T_remaining": ctx["T_remaining"],
            "model_used": ctx["model_used"],
            "yc": ctx["yc"],
            "sigma_r": ctx["sigma_r"],
            "a_r": ctx["a_r"],
            "antithetic": ctx["antithetic"],
            "user_params": terms.user_params(),
            "barrier_monitoring": market.get("barrierMonitoring", "weekly"),
            "n_paths": n_paths,
            "valuation_context": ctx["valuation_context"],
            "unsettled_pv": ctx.get("unsettled_pv", 0.0),
            "unsettled_cash_flows": ctx.get("unsettled_cash_flows", []),
        },
    }


# ── Shock application (mirrors api/shocks.py's conventions exactly, kept
#    independent to avoid a core -> api dependency) ────────────────────

def _shock_corr_scalar(corr: list, corr_shock_pts: float) -> list:
    if not corr_shock_pts:
        return corr
    delta = corr_shock_pts / 100.0
    n = len(corr)
    return [[1.0 if i == j else max(-0.99, min(0.99, corr[i][j] + delta))
             for j in range(n)] for i in range(n)]


@dataclass
class MarketScenario:
    key: str
    label: str
    method: str                          # "historical" | "parametric"
    spot_pct: dict = field(default_factory=dict)   # ticker -> % move
    vol_pts: dict = field(default_factory=dict)    # ticker -> vol shock, in points
    corr_delta: float = 0.0              # single global corr shock, in points (same convention as ShockRequest)
    dr_frac: float = 0.0                 # additive rate shock, as a fraction
    fx_pct: dict[str, float] = field(default_factory=dict)  # reporting currency per unit of deal currency
    start_date: str | None = None
    end_date: str | None = None


def apply_scenario_to_deal_base(deal_base: dict, scenario: MarketScenario) -> dict:
    """Resolve an explicitly complete scenario; missing is never neutral."""
    if deal_base["base"].get("settlement_claim"):
        return {**deal_base["base"], "dr": scenario.dr_frac}
    tickers = deal_base["tickers"]
    missing = [tk for tk in tickers if any(
        tk not in shocks or not math.isfinite(shocks[tk])
        for shocks in (scenario.spot_pct, scenario.vol_pts))]
    if missing:
        raise ValueError(f"Scénario {scenario.key} incomplet : facteurs absents ou invalides {', '.join(missing)}")
    spot_mult = [1.0 + scenario.spot_pct[tk] / 100.0 for tk in tickers]
    vol_add = [scenario.vol_pts[tk] / 100.0 for tk in tickers]
    context = deal_base["base"].get("valuation_context") or {}
    corr_shocked = _shock_corr_scalar(
        context.get("corr_matrix", deal_base["base"]["corr"]), scenario.corr_delta)

    payload = dict(deal_base["base"])
    payload["spot_mult"] = spot_mult
    payload["vol_add"] = vol_add
    payload["dr"] = scenario.dr_frac
    payload["corr_shocked"] = corr_shocked
    return payload


# ── 2. Scenario generation ────────────────────────────────────────────

def _usable_tickers(prices: dict, dates: list[str], tickers: list[str]) -> list[str]:
    """load_hist_prices returns every requested ticker's series reindexed to
    the SAME shared `dates` grid (ffill/bfill) — so a ticker is usable here
    iff it's present at all and has that exact length; anything else means
    the fetch failed for it entirely, not a partial-history case to patch
    around."""
    return [tk for tk in tickers if dates and len(prices.get(tk, [])) == len(dates)
            and all(math.isfinite(v) and v > 0 for v in prices[tk])]


def _horizon_returns(prices: list[float], horizon_days: int) -> np.ndarray:
    """returns[k] = the horizon_days move ENDING at raw index k+horizon_days
    — index k of the result lines up with dates[k + horizon_days]."""
    px = np.asarray(prices, dtype=float)
    if len(px) <= horizon_days or np.any(px <= 0):
        return np.array([])
    return np.log(px[horizon_days:] / px[:-horizon_days])


def fx_horizon_returns(fx_prices: dict[str, dict[str, float]], dates: list[str], horizon_days: int) -> dict[str, np.ndarray]:
    """Keep the original session grid. A missing endpoint cannot become a longer or carried return."""
    return {
        currency: _horizon_returns([series.get(day, np.nan) for day in dates], horizon_days)
        for currency, series in fx_prices.items()
    }


def _rolling_vol(returns: np.ndarray, window: int, horizon_days: int) -> np.ndarray:
    """Annualized realized vol, RMS convention (matches calibration.py /
    the engine's REALVOL) — one value per return, NaN until `window` returns
    have accumulated."""
    out = np.full(len(returns), np.nan)
    if len(returns) < window:
        return out
    ann = 252.0 / horizon_days
    for i in range(window - 1, len(returns)):
        seg = returns[i - window + 1: i + 1]
        out[i] = math.sqrt(ann * float(np.mean(seg ** 2)))
    return out


def _rolling_avg_corr(returns_matrix: np.ndarray, window: int) -> np.ndarray:
    """Book-wide average pairwise correlation, rolling — returns_matrix is
    (n_tickers, n_returns). Needs >= 2 tickers; caller guards that."""
    n_tk, n_ret = returns_matrix.shape
    out = np.full(n_ret, np.nan)
    iu = np.triu_indices(n_tk, k=1)
    for i in range(window - 1, n_ret):
        seg = returns_matrix[:, i - window + 1: i + 1]
        with np.errstate(invalid="ignore"):
            C = np.corrcoef(seg)
        vals = C[iu]
        vals = vals[~np.isnan(vals)]
        out[i] = float(np.mean(vals)) if len(vals) else np.nan
    return out


def generate_historical_scenarios(
    prices: dict, dates: list[str], tickers: list[str], lookback_years: float = 5.0,
    horizon_days: int = 1, vol_window: int = VAR_VOL_WINDOW, *,
    fx_returns: dict[str, np.ndarray] | None = None,
) -> list[MarketScenario]:
    """One scenario per historical trading day in the lookback window — the
    REAL day-over-day (or horizon_days-over-horizon_days, overlapping) move
    actually observed for each ticker. vol_pts/corr_delta are a PROXY (see
    module docstring and the VaR chantier discussion): realized vol/corr
    over a short rolling window at that historical date, relative to the
    same rolling window ending today — not a true implied-vol replay, which
    would need a vendor feed most family offices/small brokers don't have."""
    usable = _usable_tickers(prices, dates, tickers)
    fx_returns = fx_returns or {}
    if not usable and not fx_returns:
        return []

    returns = {tk: _horizon_returns(prices[tk], horizon_days) for tk in usable}
    n_ret = len(dates) - horizon_days
    if n_ret < 1 or (usable and n_ret < vol_window + 2):
        return []

    vols = {tk: _rolling_vol(returns[tk][:n_ret], vol_window, horizon_days) for tk in usable}

    corr_roll = None
    if len(usable) >= 2:
        mat = np.array([returns[tk][:n_ret] for tk in usable])
        corr_roll = _rolling_avg_corr(mat, vol_window)

    # Overlapping h-day returns still produce one observation per trading
    # day.  Dividing the requested calendar lookback by the horizon silently
    # reduced a five-year 10-day VaR history to roughly six months.
    lookback_n = min(n_ret, round(lookback_years * 252))
    start = max(vol_window - 1 if usable else 0, n_ret - lookback_n)
    baseline_corr = corr_roll[-1] if corr_roll is not None and not np.isnan(corr_roll[-1]) else None

    scenarios = []
    for i in range(start, n_ret):
        if any(not np.isfinite(values[i]) for values in fx_returns.values()):
            continue
        spot_pct = {tk: float((math.exp(returns[tk][i]) - 1.0) * 100.0) for tk in usable}
        vol_pts = {}
        for tk in usable:
            v = vols[tk]
            if not np.isnan(v[i]) and not np.isnan(v[-1]):
                vol_pts[tk] = float((v[i] - v[-1]) * 100.0)
        corr_delta = 0.0
        if corr_roll is not None and baseline_corr is not None and not np.isnan(corr_roll[i]):
            corr_delta = float((corr_roll[i] - baseline_corr) * 100.0)

        date_label = dates[i + horizon_days]
        scenarios.append(MarketScenario(
            key=f"hist:{date_label}", label=date_label, method="historical",
            spot_pct=spot_pct, vol_pts=vol_pts, corr_delta=corr_delta,
            fx_pct={currency: float(math.expm1(values[i]) * 100.0) for currency, values in fx_returns.items()},
            start_date=dates[i], end_date=date_label,
        ))
    return scenarios


@dataclass(frozen=True)
class ParametricComovement:
    vol_betas: np.ndarray
    vol_residual_covariance: np.ndarray
    corr_beta: float


def calibrate_comovement(
    prices: dict, tickers: list[str], horizon_days: int, lookback_years: float | None = None,
) -> ParametricComovement | None:
    """Fit each realized-vol level to its own spot return, in ticker order.

    The centered residual covariance keeps volatility risk that is not
    explained by the spot move and preserves cross-ticker vol dependence.
    The 20-observation levels are the same proxy used for historical shocks.
    """
    returns = np.array([_horizon_returns(prices[tk], horizon_days) for tk in tickers])
    n_returns = returns.shape[1]
    lookback_n = round(lookback_years * 252) if lookback_years is not None else n_returns
    start = max(VAR_VOL_WINDOW - 1, n_returns - lookback_n)
    if n_returns - start < 5 or not np.isfinite(returns).all():
        return None

    vols = np.column_stack([_rolling_vol(row, VAR_VOL_WINDOW, horizon_days) for row in returns])[start:]
    spot = returns[:, start:].T
    x = spot - spot.mean(axis=0)
    y = vols - vols.mean(axis=0)
    spot_variation = np.sum(x * x, axis=0)
    vol_betas = np.divide(np.sum(x * y, axis=0), spot_variation,
                          out=np.zeros(len(tickers)), where=spot_variation > 0)
    residuals = y - x * vol_betas
    vol_residual_covariance = residuals.T @ residuals / (len(spot) - 1)

    # Keep the existing book-wide correlation shock calibrated on the market factor.
    corr_beta = 0.0
    if len(tickers) >= 2:
        market_factor = returns.mean(axis=0)
        corr_roll = _rolling_avg_corr(returns, VAR_VOL_WINDOW)
        valid_c = ~np.isnan(corr_roll)
        if valid_c.sum() >= 5 and np.std(market_factor[valid_c]) > 1e-12:
            y = corr_roll[valid_c] - corr_roll[valid_c][-1]
            corr_beta = float(np.polyfit(market_factor[valid_c], y, 1)[0])

    return ParametricComovement(vol_betas, vol_residual_covariance, corr_beta)


def generate_parametric_scenarios(
    prices: dict, dates: list[str], tickers: list[str], n_scenarios: int = 2000,
    horizon_days: int = 1, seed: int = 42, *, lookback_years: float | None = None,
    fx_returns: dict[str, np.ndarray] | None = None,
) -> list[MarketScenario]:
    """Draw correlated spot returns, then ticker-specific volatility shocks.

    Vol shocks add each ticker's spot sensitivity to a centered,
    cross-correlated residual drawn in annualized volatility units.
    """
    usable = _usable_tickers(prices, dates, tickers)
    fx_returns = fx_returns or {}
    currencies = sorted(fx_returns)
    if not usable and not currencies:
        return []

    comove = calibrate_comovement(prices, usable, horizon_days, lookback_years) if usable else None
    if usable and comove is None:
        return []
    if currencies:
        joint = np.column_stack(
            [_horizon_returns(prices[tk], horizon_days) for tk in usable] +
            [fx_returns[currency] for currency in currencies]
        )
        # All factors use the same return horizon and calibration dates.
        joint = joint[-parametric_return_window(lookback_years):]
        joint = joint[np.isfinite(joint).all(axis=1)]
        if len(joint) < 5:
            return []
        cov = np.atleast_2d(np.cov(joint, rowvar=False))
    else:
        try:
            rm = realized_market(prices, usable, window_days=252)
        except ValueError:
            return []
        sigma = np.array([rm["sigma"][tk] for tk in usable]) / math.sqrt(252.0 / horizon_days)
        corr = np.array(rm["corr"])
        cov = np.outer(sigma, sigma) * corr

    rng = np.random.default_rng(seed)
    draws = rng.multivariate_normal(mean=np.zeros(len(usable) + len(currencies)), cov=cov, size=n_scenarios)
    # Keep the spot stream and the prefixes of both streams stable as the sample grows.
    if comove is not None:
        vol_rng = np.random.default_rng(np.random.SeedSequence(seed).spawn(1)[0])
        vol_residuals = vol_rng.multivariate_normal(
            mean=np.zeros(len(usable)), cov=comove.vol_residual_covariance, size=n_scenarios,
            check_valid="raise",
        )
        vol_shocks = (draws[:, :len(usable)] * comove.vol_betas + vol_residuals) * 100.0

    scenarios = []
    for i, row in enumerate(draws):
        spot_pct = {tk: float((math.exp(row[j]) - 1.0) * 100.0) for j, tk in enumerate(usable)}
        corr_shock_pts = comove.corr_beta * float(row[:len(usable)].mean()) * 100.0 if comove is not None else 0.0
        scenarios.append(MarketScenario(
            key=f"param:{i:05d}", label=f"tirage #{i + 1}", method="parametric",
            spot_pct=spot_pct,
            vol_pts={tk: float(vol_shocks[i, j]) for j, tk in enumerate(usable)},
            corr_delta=corr_shock_pts,
            fx_pct={currency: float(math.expm1(row[len(usable) + j]) * 100.0)
                    for j, currency in enumerate(currencies)},
        ))
    return scenarios


def parametric_return_window(lookback_years: float | None) -> int:
    return min(252, max(1, round(lookback_years * 252))) if lookback_years is not None else 252


# ── 3. Aggregation ─────────────────────────────────────────────────────

def _tail_parameters(n: int, confidence: float) -> tuple[float, int, int]:
    size = (1.0 - confidence) * n
    whole = max(0, min(n, math.floor(size + 1e-9)))
    cutoff = max(1, min(n, math.ceil(size - 1e-9)))
    return size, whole, cutoff


def average_var_tail(ranked_values: Sequence[float] | np.ndarray, confidence: float) -> float:
    """Average values in portfolio-loss order, weighting the boundary scenario."""
    size, whole, _ = _tail_parameters(len(ranked_values), confidence)
    if whole == 0:
        return float(ranked_values[0])
    total = float(np.sum(ranked_values[:whole]))
    if whole < len(ranked_values):
        total += (size - whole) * float(ranked_values[whole])
    return total / size


def var_tail_weights(n: int, confidence: float) -> list[float]:
    """Normalized ES weights in portfolio-loss order, up to the boundary."""
    size, whole, cutoff = _tail_parameters(n, confidence)
    if whole == 0:
        return [1.0]
    weights = [1.0 / size] * whole
    if cutoff > whole:
        weights.append((size - whole) / size)
    return weights


def aggregate_var(deltas_eur: list[float], confidence: float = 0.95) -> dict:
    """deltas_eur: one entry per scenario — the WHOLE BOOK's ΔMtM (EUR) under
    that scenario (already summed across every deal). VaR/ES are read on the
    LOSS side (negative deltas), reported as positive numbers (a loss of
    480k€ is reported as var_eur=480000, not -480000) — the desk convention."""
    if not deltas_eur:
        return {"var_eur": None, "es_eur": None, "n_scenarios": 0, "distribution_summary": {}}
    arr = np.array(sorted(deltas_eur))   # ascending: worst losses first
    n = len(arr)
    # The loss tail holds alpha*n scenarios — not floor(alpha*n)+1, which is
    # what averaging arr[:cut+1] used to do. That extra, less-bad scenario
    # diluted the tail: on 100 scenarios at 95% it averaged the 6 worst instead
    # of the 5 worst, so the reported Expected Shortfall was systematically
    # softer than the measure it claimed to be. The effect grows as the
    # scenario count falls, which is exactly when a risk figure is read most
    # literally.
    #
    # w is the (generally fractional) tail size, m the whole scenarios strictly
    # inside it. ES follows the coherent definition ES = (1/alpha)*integral of
    # VaR over [0, alpha], which on an empirical distribution weights the
    # boundary scenario by the fractional remainder. VaR is the boundary of
    # that same tail, so ES >= VaR holds by construction and both figures come
    # from one definition rather than two.
    w, _, cutoff = _tail_parameters(n, confidence)
    var_value = -arr[cutoff - 1]
    es_value = -average_var_tail(arr, confidence)

    def pctl(p: float) -> float:
        """Empirical quantile, inverse-CDF convention: the worst scenario that
        was actually observed at or below level p — arr[ceil(p*n) - 1].

        This used to be np.percentile, which interpolates linearly between the
        two neighbouring scenarios. Both estimate the same quantile of the same
        sample, so the payload carried two different answers to one question:
        on 100 scenarios of 1..100 EUR of loss, var_eur read 96.00 while p5 read
        -95.05. Nothing on screen said which was the 5% quantile, and a reader
        comparing the tile to the chart had no way to reconcile them.

        The VaR convention wins because it is the one a risk figure should use:
        no value is invented between scenarios that were run, and the number
        reported is a loss that actually occurred in the simulation. It also
        makes the relation exact and checkable — var_eur == -p5 whenever the
        confidence level is 95%, by construction rather than by luck."""
        idx = int(math.ceil(p / 100.0 * n - 1e-9)) - 1
        return float(arr[max(0, min(n - 1, idx))])

    return {
        "var_eur": round(float(var_value), 2),
        "es_eur": round(float(es_value), 2),
        "n_scenarios": n,
        # Size of the loss tail both figures are read on, in scenarios. Makes
        # explicit how thin the estimate is: a 95% VaR on 20 scenarios rests on
        # a single observation, and nothing else on screen says so.
        "n_tail": round(w, 2),
        # One convention for every quantile in this payload, named so a reader
        # never has to guess which estimator produced a number.
        "quantile_convention": "empirique_inverse_cdf",
        "distribution_summary": {
            "p1": round(pctl(1), 2), "p5": round(pctl(5), 2), "p50": round(pctl(50), 2),
            "p95": round(pctl(95), 2), "p99": round(pctl(99), 2),
        },
    }
