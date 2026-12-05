"""Realized-market calibration from historical closes.

Feeds the residual-MtM "marché actuel" mode (api/deals.py:deal_mtm): instead
of the σ/corr frozen in the booking snapshot, estimate them from the recent
daily history, loaded over its own window (`calibration_history_start`).

That window used to be the lifecycle replay's — from the strike minus seven
days — to spare one market-data call. The saving made the "1-year" realized
vol a since-strike vol for every deal younger than a year, and left a
forward-start deal with a single week of history: 4 returns, below
MIN_RETURNS, so its MtM was refused. The replay and the calibration answer
different questions and no longer share a window.

Conventions (deliberate, keep in sync with the engine):
- σ_i = sqrt(252 · mean(r²)) on daily log-returns — a quadratic-variation
  (RMS, non-centered) estimator, the SAME convention as the engine's REALVOL
  (engine.py:_eval_paths): internally consistent, and the daily drift term it
  ignores is negligible at this horizon.
- Correlations: Pearson on the same common-day return matrix — PSD by
  construction; a tiny eigenvalue clip (mini-Higham) guards against numerical
  degeneracy (identical series) so the engine's cholesky() never fails.
- Window: the last `window_days` returns (default 252 ≈ 1 year) — long enough
  to be statistically stable, short enough to reflect the current vol regime.
"""
from __future__ import annotations
import math
from datetime import date, timedelta

import numpy as np

MIN_RETURNS = 20


def calibration_history_start(asof: date, window_days: int = 252) -> date:
    """First calendar day to load for a realized calibration ending at `asof`.

    Twice the requested number of returns in calendar days, and never less than
    a year: enough to keep `window_days` common trading returns through
    weekends, holidays and exchange closures. Independent of the product's
    strike — the estimate describes the market at `asof`, not the deal's life.
    Shared by the dated Pricer calibration (services/market_data.load_hist_vol)
    and the residual MtM, so both read the same window."""
    return asof - timedelta(days=max(365, int(window_days) * 2))


def rms_volatility(log_returns, ticker: str) -> float:
    sigma = math.sqrt(252.0 * float(np.mean(log_returns ** 2)))
    if sigma < 1e-6:
        raise ValueError(f"Série plate pour {ticker} — vol réalisée nulle, calibration impossible")
    return sigma


def realized_market(prices: dict, tickers: list[str], window_days: int = 252, *,
                    return_breaks=()) -> dict:
    """Annualized realized vols and correlation matrix from daily closes.

    prices: {ticker: [close, ...]} — aligned series (same trading-day grid),
    as returned by load_hist_prices. Returns are computed only on days where
    EVERY ticker has a positive price, so the correlation estimate uses a
    complete common sample. A return ending at, or reaching across, one of the
    `return_breaks` positions spans a known provider gap and is left out
    (services/calibration_sessions.return_breaks). Raises ValueError on
    unusable data (missing ticker, < MIN_RETURNS common returns, flat series).

    -> {"sigma": {ticker: frac}, "corr": [[...]], "n_returns": int}
    """
    cols = []
    for tk in tickers:
        px = [float(p) if p else 0.0 for p in prices.get(tk, [])]
        if not px:
            raise ValueError(f"Aucun historique de prix pour {tk}")
        cols.append(px)

    n_days = min(len(c) for c in cols)
    common = [i for i in range(n_days) if all(c[i] > 0 for c in cols)]
    breaks = set(return_breaks)
    pairs = [(left, right) for left, right in zip(common, common[1:])
             if not breaks or breaks.isdisjoint(range(left + 1, right + 1))]
    if len(pairs) < MIN_RETURNS:
        raise ValueError(
            f"Historique commun insuffisant pour la calibration réalisée : "
            f"{len(pairs)} rendements (minimum {MIN_RETURNS})"
        )

    rets = np.array([
        [math.log(c[right] / c[left]) for left, right in pairs]
        for c in cols
    ])                                   # (n_tickers, n_returns)
    rets = rets[:, -window_days:]
    m = rets.shape[1]

    sigma = {tk: rms_volatility(r, tk) for tk, r in zip(tickers, rets)}

    n = len(tickers)
    if n == 1:
        corr = [[1.0]]
    else:
        C = np.corrcoef(rets)
        C = np.nan_to_num(C, nan=0.0)
        np.fill_diagonal(C, 1.0)
        # Mini-Higham: clip eigenvalues, rebuild, renormalize the diagonal —
        # keeps the matrix strictly PSD even for degenerate (identical) series.
        w, V = np.linalg.eigh((C + C.T) / 2)
        C = V @ np.diag(np.clip(w, 1e-10, None)) @ V.T
        d = np.sqrt(np.clip(np.diag(C), 1e-12, None))
        C = C / np.outer(d, d)
        np.fill_diagonal(C, 1.0)
        corr = [[float(min(1.0, max(-1.0, C[i, j]))) for j in range(n)] for i in range(n)]

    return {"sigma": sigma, "corr": corr, "n_returns": m}
