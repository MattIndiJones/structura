"""Exact GBM transitions for contracts that read a finite set of observations."""

import ast
from dataclasses import dataclass
from time import perf_counter

import numpy as np

from .diffusion import _seed_spot, cholesky
from .local_vol import _build_dividend_step_matrix
from .mtf_diagnostics import PhysicalProjection
from .mtf_execution import scenario_normal_draws
from .rates import _zero_rate_at


_CONTEXTPATH_FIELDS = {"wof_min", "wof_max", "bof_max", "s_min", "s_max", "s_prev", "realvol"}
_POINT_FIELDS = {"spots", "memo", "index", "accum", "done"}
_STATE_FIELDS = {"done", "flows"}
_POINT_CALLS = {"min", "max", "abs", "int", "float", "sqrt", "exp", "log", "floor", "ceil", "round",
                "sum", "len", "_sidx", "_basket", "_pobs", "_asset_values", "_average"}
_POINT_NAMES = _POINT_CALLS | {"_c", "_st"}
_AST_TYPES = (ast.Assign, ast.AugAssign, ast.If, ast.Expr, ast.Return, ast.Pass, ast.Dict,
              ast.Subscript, ast.Call, ast.Attribute, ast.Constant, ast.Name, ast.BinOp, ast.UnaryOp,
              ast.BoolOp, ast.Compare, ast.Load, ast.Store, ast.operator, ast.unaryop, ast.boolop, ast.cmpop)


def _pointwise_body(function):
    body = getattr(function, "payoff_ast", None)
    if body is None:
        return "Dépendances PayScript non déterminées."
    for statement in body:
        for node in ast.walk(statement):
            if not isinstance(node, _AST_TYPES):
                return "Instruction PayScript hors du périmètre événementiel."
            if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
                fields = _POINT_FIELDS if node.value.id == "_c" else _STATE_FIELDS if node.value.id == "_st" else ()
                key = node.slice.value if isinstance(node.slice, ast.Constant) else None
                if key not in fields:
                    if key in _CONTEXTPATH_FIELDS:
                        return "Le payoff lit un extrémum, un spot précédent ou la volatilité réalisée."
                    if key == "t":
                        return "La variable PayScript T n’est pas qualifiée sur l’horloge du contrat résiduel."
                    return "Lecture PayScript non qualifiée sur la grille événementielle."
            if isinstance(node, ast.Name) and node.id not in _POINT_NAMES:
                return "Variable PayScript non qualifiée sur la grille événementielle."
            if isinstance(node, ast.Attribute) and node.attr not in {"get", "append"}:
                return "Accès PayScript non qualifié sur la grille événementielle."
    return None


def _has_unqualified_fx(underlyings):
    return any(u.get("fx_mode") not in (None, "", "none") or u.get("ccyh")
               or u.get("sigma_fx", 0.) * u.get("rho_sfx", 0.) for u in underlyings)


def exact_event_rejection(script, model, underlyings, *, barrier_monitoring="weekly", sigma_r=0.0):
    """Return a reason for full-grid execution, or prove that all reads are pointwise."""
    if model != "constant":
        return "La diffusion événementielle est réservée au GBM à variance déterministe."
    if barrier_monitoring != "weekly":
        return "Le monitoring continu nécessite la grille de diffusion complète."
    if sigma_r:
        return "Les taux stochastiques nécessitent la grille de diffusion complète."
    if _has_unqualified_fx(underlyings):
        return "Configuration de change non qualifiée pour la diffusion événementielle."
    reductions = {None, "AVG", "MIN", "MAX"}
    if script.strike_fix_reduction not in reductions:
        return "Réduction du fixing initial hors du périmètre événementiel."
    functions = ([script.init_fn] if script.init_fn is not None else []) + [event.fn for event in script.events]
    for event in script.events:
        if event.type not in {"AT", "AT_MATURITY"} or event.reduction not in reductions:
            return "Constatation hors du périmètre événementiel."
        if event.type != "AT_MATURITY" and not event.dates:
            return "Calendrier PayScript non résolu."
    return next((reason for fn in functions if (reason := _pointwise_body(fn))), None)


def event_axis(script, maturity, *, marks=(), strike_set_t=None, start=0.0):
    """Absolute clock with all contract reads, without pure payment dates."""
    if not np.isfinite([start, maturity]).all() or start < 0. or maturity < start:
        raise ValueError("Origine ou maturité invalide pour la grille événementielle.")
    if start == maturity:
        return np.asarray([start], dtype=np.float64)
    dates = [strike_set_t, *(script.strike_fix_dates or ()), *marks]
    for event in script.events:
        dates.extend(event.dates or ())
        for window in event.window_dates or ():
            dates.extend(window)
    dates = [float(date) for date in dates if date is not None]
    if not np.isfinite(dates).all():
        raise ValueError("Date de constatation ou de marque non finie.")
    # Keep the actual checkpoint even when a close is nearly simultaneous.
    # The past replay and future payoff filter must split on the same clock.
    axis = sorted({start, maturity, *(date for date in dates if start < date < maturity)})
    return np.asarray(axis, dtype=np.float64)


def _variance_profile(underlying, maturity):
    surface = underlying.get("vol_surface")
    if not surface or maturity > surface["max_expiry"] + 1e-8:
        raise ValueError("La courbe ATM doit couvrir tout l’horizon du GBM.")
    nodes = np.asarray(surface["atm_nodes"], dtype=float)
    if (nodes.ndim != 2 or nodes.shape[0] == 0 or nodes.shape[1] != 2
            or not np.isfinite(nodes).all() or (nodes[:, 0] <= 0.).any()
            or (np.diff(nodes[:, 0]) <= 0.).any() or (nodes[:, 1] < 0.).any()):
        raise ValueError("Structure ATM invalide pour le GBM événementiel.")
    ends, vols = nodes.T
    variances = ends * vols**2
    changes = np.diff(np.r_[0., variances])
    tolerance = 64 * np.finfo(float).eps * max(1., float(np.max(variances)))
    if (changes < -tolerance).any():
        raise ValueError("Variance forward négative dans la structure ATM.")
    slopes = np.maximum(changes, 0.) / np.diff(np.r_[0., ends])
    return ends, np.sqrt(np.r_[slopes, vols[-1]**2])


def _integrated_covariances(underlyings, correlation, axis, gbm_atm_curve):
    assets = len(underlyings)
    intervals = np.diff(axis)
    if not gbm_atm_curve:
        sigma = np.asarray([u.get("sigma", .20) for u in underlyings], dtype=np.float64)
        if not np.isfinite(sigma).all() or (sigma < 0.).any():
            raise ValueError("Volatilité GBM invalide.")
        return intervals[:, None, None] * (correlation * np.outer(sigma, sigma))
    profiles = [_variance_profile(u, axis[-1]) for u in underlyings]
    knots = {float(knot) for ends, _ in profiles for knot in ends if axis[0] < knot < axis[-1]}
    full_axis = np.asarray(sorted({*axis, *knots}), dtype=np.float64)
    left = full_axis[:-1]
    sigma = np.column_stack([vols[np.searchsorted(ends, left, side="right")] for ends, vols in profiles])
    # Constant instantaneous correlation does not generally imply the same
    # correlation between finite increments with different volatility profiles.
    instantaneous = sigma[:, :, None] * sigma[:, None, :] * correlation
    variances = np.diff(full_axis)[:, None, None] * instantaneous
    indexes = np.searchsorted(full_axis, axis[:-1])
    return np.add.reduceat(variances.reshape(len(left), assets * assets), indexes).reshape(-1, assets, assets)


def _covariance_factor(covariance):
    tolerance = 64 * np.finfo(float).eps * np.max(np.abs(covariance))
    try:
        factor = np.linalg.cholesky(covariance)
    except np.linalg.LinAlgError:
        factor = None
    if factor is not None and np.min(np.diag(factor)**2) > tolerance:
        return factor
    eigenvalues, vectors = np.linalg.eigh(covariance)
    if eigenvalues.min() < -tolerance:
        raise ValueError("Covariance intégrée non positive semi-définie.")
    factor = vectors * np.sqrt(np.where(eigenvalues > tolerance, eigenvalues, 0.))
    for row in range(len(factor)):
        for other in range(row):
            if np.array_equal(covariance[row], covariance[other]):
                factor[row] = factor[other]
                break
    return factor


@dataclass(frozen=True)
class EventGbm:
    integrated_covariance: np.ndarray
    integrated_variance: np.ndarray
    log_drift: np.ndarray
    factors: np.ndarray
    effective_correlation: np.ndarray
    correlation_report: dict

    def paths(self, normals, spot=None, *, consume_normals=False, repeats=1):
        """Transform independent float64 draws to correlated lognormal spot paths."""
        steps, assets = self.log_drift.shape
        normals = np.asarray(normals, dtype=np.float64)
        if normals.ndim != 3 or normals.shape[:2] != (steps, assets):
            raise ValueError("Dimensions des tirages GBM événementiels incompatibles.")
        count = normals.shape[-1]
        result = np.empty((steps + 1, assets, count), dtype=np.float64)
        initial = None if spot is None else _seed_spot(spot)
        if initial is None:
            result[0] = 1.
        else:
            result[0].reshape(assets, -1, repeats)[:] = initial[:, :, None]
        if assets == 1:
            increments = normals if consume_normals else normals.copy()
            increments *= self.factors
        else:
            increments = self.factors @ normals
        increments += self.log_drift[:, :, None]
        np.cumsum(increments, axis=0, out=increments)
        np.exp(increments, out=result[1:])
        result[1:] *= result[0]
        return result


def prepare_event_gbm(underlyings, corr_matrix, r, axis, *, yield_curve=None, gbm_atm_curve=False,
                      physical_projection=None):
    """Precompute drift and integrated covariance on a common absolute date axis."""
    axis = np.asarray(axis, dtype=np.float64)
    intervals = np.diff(axis)
    if len(axis) < 2 or not np.isfinite(axis).all() or axis[0] < 0. or (intervals <= 0.).any():
        raise ValueError("Dates non croissantes pour le GBM événementiel.")
    assets = len(underlyings)
    if not assets or np.shape(corr_matrix) != (assets, assets):
        raise ValueError("Dimensions de la matrice de corrélation incompatibles.")
    if _has_unqualified_fx(underlyings):
        raise ValueError("Configuration de change non qualifiée pour la diffusion événementielle.")
    correlation_report = {}
    correlation_factor = cholesky(corr_matrix, assets, repair_report=correlation_report)
    effective_corr = correlation_factor @ correlation_factor.T
    covariance = _integrated_covariances(underlyings, effective_corr, axis, gbm_atm_curve)
    variance = np.diagonal(covariance, axis1=1, axis2=2).copy()
    factors = np.sqrt(covariance) if assets == 1 else np.asarray([_covariance_factor(c) for c in covariance])

    rate = _zero_rate_at(yield_curve, r)
    integrated_rates = np.diff([rate(t) * t for t in axis])
    complete_axis = np.r_[0., axis] if axis[0] > 0. else axis
    complete_steps = np.diff(complete_axis)
    dividend_steps = _build_dividend_step_matrix(underlyings, len(complete_steps), complete_steps)
    if dividend_steps is None:
        dividend_steps = np.asarray([u.get("q", .02) for u in underlyings])
    else:
        dividend_steps = dividend_steps[-len(intervals):]
    drift = integrated_rates[:, None] - intervals[:, None] * dividend_steps - .5 * variance
    if physical_projection is not None:
        projection = PhysicalProjection.model_validate(physical_projection)
        projection.validate_market("constant", underlyings)
        drift += intervals[:, None] * projection.drift_shift(integrated_rates / intervals)
    if not np.isfinite(drift).all():
        raise ValueError("La dérive GBM événementielle doit être finie.")
    return EventGbm(covariance, variance, drift, factors, effective_corr, correlation_report)


def event_inner_paths(coefficients, spot, n_inner, seed, mark_index, positions, *, profiling=None):
    """Use versioned scenario_v1 draws at each useful future observation."""
    steps, assets = coefficients.log_drift.shape
    started = perf_counter()
    normals = scenario_normal_draws(seed, mark_index, positions, n_inner, steps, assets, family=0)
    drawn = perf_counter()
    paths = coefficients.paths(normals, spot, consume_normals=True, repeats=n_inner)
    if profiling is not None:
        for key, value in (("normals", normals.size), ("rng_s", drawn - started),
                           ("spots_s", perf_counter() - drawn)):
            profiling[key] = profiling.get(key, 0) + value
    return paths
