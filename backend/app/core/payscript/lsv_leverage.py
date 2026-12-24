"""Frozen leverage on a Dupire target, trained independently of pricing paths."""
from functools import lru_cache
import hashlib
import math

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.special import ndtr


TRAINING_PATHS = 65_536
RESIDUAL_TRAINING_PATHS = 131_072
CONTROL_PATHS = 262_144
CONTROL_SEEDS = (19213, 48017)
RESIDUAL_CONTROL_SEEDS = (19213, 48017, 73417, 91691)
LEVERAGE_VERSION = "frozen-lsv-v2-asof"
EFFECTIVE_VOL_CAP = 3.
LEVERAGE_MIN = .2
LEVERAGE_MAX = 5.
VARIANCE_DEFAULTS = (("v0", .04), ("kappa", 2.), ("theta", .04), ("xi", .35), ("rho_h", -.7))


def _variance_parameters(u):
    return tuple(float(u.get(key, default)) for key, default in VARIANCE_DEFAULTS)


def supports_frozen_lsv(underlyings, *, yield_curve=None, sigma_r=0.,
                        barrier_monitoring="weekly", strike_set_t=None, residual=False,
                        allow_deterministic_curves=False):
    return ((allow_deterministic_curves or not yield_curve)
            and not sigma_r and barrier_monitoring == "weekly"
            and not strike_set_t and not residual and bool(underlyings)
            and all(u.get("vol_surface") and (allow_deterministic_curves or not u.get("dividend_curve"))
                    and not u.get("ccyh") and not u.get("fx_mode") and not u.get("sigma_fx", 0.) * u.get("rho_sfx", 0.)
                    for u in underlyings))


def _carry_input(values, steps):
    """Keep scalar arithmetic on flat inputs and key curves by their step values."""
    if np.ndim(values) == 0:
        return float(values)
    if len(values) != steps:
        raise ValueError("Le carry LSV ne correspond pas à la grille de diffusion.")
    return tuple(float(value) for value in values)


def _step_carry(r, q, step):
    return (r[step] if isinstance(r, tuple) else r) - (q[step] if isinstance(q, tuple) else q)


def _integrated(values, intervals, times):
    if isinstance(values, tuple):
        return np.cumsum(np.asarray(values) * intervals)
    return values * times


def _conditional_mean(indices, values, counts):
    sums = np.bincount(indices, weights=values, minlength=len(counts))
    return gaussian_filter1d(sums, 1., mode="constant") / np.maximum(counts, 1e-12)


@lru_cache(maxsize=16)
def _fit_marginal(intervals, r, q, params, lo, hi, nodes, target_bytes, training_paths=TRAINING_PATHS):
    from .engine import _heston_qe_vectorized

    v0, kappa, theta, xi, rho = params
    if not (math.isfinite(v0 + kappa + theta + xi + rho) and v0 > 0
            and kappa > 0 and theta > 0 and xi >= 0 and abs(rho) <= 1):
        raise ValueError("Paramètres de variance invalides pour le levier LSV.")
    target = np.frombuffer(target_bytes, dtype=np.float64).reshape(len(intervals), nodes)
    log_nodes = np.linspace(lo, hi, nodes)
    position_scale = (nodes - 1) / (hi - lo)
    rng = np.random.default_rng(94607)
    spots = np.zeros(training_paths)
    variance = np.full(training_paths, v0)
    grid = np.empty_like(target)
    limited = []
    rho_independent = math.sqrt(max(0., 1 - rho**2))
    time = 0.
    for step, dt in enumerate(intervals):
        bins = np.clip(np.rint((spots - lo) * position_scale).astype(int), 0, nodes - 1)
        counts = gaussian_filter1d(np.bincount(bins, minlength=nodes).astype(float), 1., mode="constant")
        enough = counts >= 24
        if not np.any(enough):
            raise ValueError("Échantillon insuffisant pour estimer le levier LSV.")
        conditional = _conditional_mean(bins, variance, counts)
        # Local linear intercept reduces the bias from uneven spot density in
        # the smoothing window, particularly along the steep downside wing.
        x_mean = _conditional_mean(bins, spots, counts)
        x_var = _conditional_mean(bins, spots**2, counts) - x_mean**2
        cov = _conditional_mean(bins, spots*variance, counts) - x_mean*conditional
        slope = np.divide(cov, x_var, out=np.zeros_like(cov), where=x_var > 1e-8)
        conditional += slope * (log_nodes - x_mean)
        enough &= conditional > 1e-8
        if not np.any(enough):
            raise ValueError("Variance conditionnelle insuffisante pour estimer le levier LSV.")
        mean = np.interp(log_nodes, log_nodes[enough], conditional[enough])
        leverage = np.clip(target[step] / np.sqrt(np.maximum(mean, 1e-8)),
                           LEVERAGE_MIN, LEVERAGE_MAX)
        # Correct the second moment in bins where the effective-vol cap binds.
        root_variance = np.sqrt(np.maximum(variance, 0.))
        attainable = _conditional_mean(
            bins, np.minimum(LEVERAGE_MAX * root_variance, EFFECTIVE_VOL_CAP)**2, counts)
        insufficient = enough & (attainable + 1e-4 < target[step]**2)
        if np.any(insufficient):
            spot_range = np.exp(log_nodes[insufficient])
            limited.append((time + dt / 2, float(spot_range.min()), float(spot_range.max())))
        clipped = root_variance * leverage[bins] > EFFECTIVE_VOL_CAP
        active = enough & (target[step] < EFFECTIVE_VOL_CAP)
        if np.any(clipped) and np.any(active):
            low, high = leverage.copy(), np.full(nodes, LEVERAGE_MAX)
            for _ in range(9):
                trial = (low + high) / 2
                effective = np.clip(trial[bins] * root_variance, .001, EFFECTIVE_VOL_CAP)
                moment = _conditional_mean(bins, effective**2, counts)
                below = moment < target[step]**2
                low = np.where(below, trial, low)
                high = np.where(below, high, trial)
            leverage[active] = ((low + high) / 2)[active]
        grid[step] = leverage
        effective = np.clip(np.interp(spots, log_nodes, leverage) * root_variance, .001, EFFECTIVE_VOL_CAP)
        z_s, z_v = rng.standard_normal((2, training_paths))
        spots += (_step_carry(r, q, step) - .5 * effective**2) * dt + effective * math.sqrt(dt) * z_s
        variance = _heston_qe_vectorized(variance, kappa, theta, xi, dt, rho*z_s + rho_independent*z_v)
        time += dt
    grid.setflags(write=False)
    return grid, tuple(limited)


OWN_MEASURE_TRAINING_PATHS = 131_072
OWN_MEASURE_SEED = 52_711


@lru_cache(maxsize=16)
def _particle_leverage(intervals, rates, q, params, lo, hi, nodes, target_bytes, training_paths):
    """Leverage on the grid nodes from the SAME particle estimator the
    pricing paths use, run on a mono-asset sample under drift rates[step] - q.

    The frozen fit (_fit_marginal) smooths E[V|S] with a Gaussian kernel and is
    qualified on SSVI surfaces; on the parametric Dupire grid it left a
    systematic residual (-0.07 pt on a 3-year 80 % put against local vol),
    where the particle estimator stays within Monte Carlo error.
    """
    from .diffusion import (_heston_qe_vectorized, _lsv_conditional_grid,
                            _lsv_conditional_variance)
    v0, kappa, theta, xi, rho = params
    target = np.frombuffer(target_bytes, dtype=np.float64).reshape(len(intervals), nodes)
    log_nodes = np.linspace(lo, hi, nodes)
    node_step = (hi - lo) / (nodes - 1)
    buckets, bucket_step = _lsv_conditional_grid(lo, hi)
    bucket_centres = lo + (np.arange(buckets) + .5) * bucket_step
    rng = np.random.default_rng(OWN_MEASURE_SEED)
    log_spot = np.zeros(training_paths)
    variance = np.full(training_paths, v0)
    rho_independent = math.sqrt(max(0., 1 - rho**2))
    grid = np.empty_like(target)
    for step, dt in enumerate(intervals):
        position = np.clip((log_spot - lo) / node_step, 0., nodes - 1 - 1e-9)
        k0 = position.astype(int)
        frac = position - k0
        local = target[step, k0] * (1. - frac) + target[step, k0 + 1] * frac
        bucket = np.clip(((log_spot - lo) / bucket_step).astype(int), 0, buckets - 2)
        captured = []
        conditional = _lsv_conditional_variance(bucket, variance, buckets, bucket_means_out=captured)
        occupied, means = captured[0]
        node_mean = np.interp(log_nodes, bucket_centres[occupied], means)
        grid[step] = np.clip(target[step] / np.sqrt(np.maximum(node_mean, 1e-6)), LEVERAGE_MIN, LEVERAGE_MAX)
        leverage = np.clip(local / np.sqrt(np.maximum(conditional, 1e-6)), LEVERAGE_MIN, LEVERAGE_MAX)
        effective = np.clip(leverage * np.sqrt(np.maximum(variance, 0.)), .001, EFFECTIVE_VOL_CAP)
        z_s, z_v = rng.standard_normal((2, training_paths))
        log_spot += (rates[step] - q - .5 * effective**2) * dt + effective * math.sqrt(dt) * z_s
        variance = _heston_qe_vectorized(variance, kappa, theta, xi, dt, rho * z_s + rho_independent * z_v)
    grid.setflags(write=False)
    return grid


def own_measure_leverage(underlyings, r, intervals, local_grid, *, diagnostics=None,
                         training_paths=OWN_MEASURE_TRAINING_PATHS):
    """Leverage of each asset fitted under ITS OWN measure.

    A quanto or compo asset's surface is quoted in its currency: the Gyöngy
    condition L^2 E[V|S] = sigma_loc^2 holds under that measure, with drift
    r_ccy - q and no quanto term. L is a diffusion coefficient, so the
    deal-measure paths reuse it unchanged; only their drifts move (spot and
    variance, see fx_overlay). A deal-currency asset in the same basket is fitted
    at the deal rate, as before.
    """
    from .fx_overlay import asset_carry_rate
    grids, nodes, lo, hi = local_grid
    deal = np.broadcast_to(np.asarray(r, dtype=float), (len(intervals),))

    def per_step(u):
        # Hashable per-step carry: the asset's own curve (or flat r_ccy), or the deal's.
        return tuple(float(asset_carry_rate(u, deal[k], k)) for k in range(len(intervals)))
    return tuple(_particle_leverage(
        tuple(float(t) for t in intervals), per_step(u), float(u.get("q", .02)),
        _variance_parameters(u), lo, hi, nodes,
        np.ascontiguousarray(grid, dtype=np.float64).tobytes(), training_paths,
    ) for u, grid in zip(underlyings, grids))


def frozen_leverage(underlyings, r, intervals, local_grid, *, diagnostics=None, training_paths=TRAINING_PATHS,
                    dividend_steps=None):
    grids, nodes, lo, hi = local_grid
    r = _carry_input(r, len(intervals))
    fits = tuple(_fit_marginal(
        tuple(float(t) for t in intervals), r,
        _carry_input(u.get("q", .02) if dividend_steps is None else dividend_steps[:, i], len(intervals)),
        _variance_parameters(u),
        lo, hi, nodes, grid.tobytes(), training_paths,
    ) for i, (u, grid) in enumerate(zip(underlyings, grids)))
    if diagnostics is not None:
        for i, (u, (_, limited)) in enumerate(zip(underlyings, fits)):
            if limited:
                diagnostics.append(dict(underlying=u.get("name") or f"S{i+1}",
                                        steps=[dict(t=t, min_spot=lo, max_spot=hi)
                                               for t, lo, hi in limited]))
    return tuple(grid for grid, _ in fits)


def leverage_controls(u, r, intervals, target, leverage, lo, hi, checkpoints,
                      paths=CONTROL_PATHS, seeds=CONTROL_SEEDS, strikes=(.60, 1., 1.20),
                      martingale_control=False, dividend_steps=None):
    """Out-of-sample paired premiums against the Dupire grid used in pricing."""
    from .engine import _heston_qe_vectorized

    r = _carry_input(r, len(intervals))
    q = _carry_input(u.get("q", .02) if dividend_steps is None else dividend_steps, len(intervals))
    v0, kappa, theta, xi, rho = _variance_parameters(u)
    orthogonal = math.sqrt(max(0., 1. - rho**2))
    nodes = np.linspace(lo, hi, target.shape[1])
    strikes = np.asarray(strikes, dtype=float)
    log_strikes = np.log(strikes)
    times = np.cumsum(intervals)
    rate_integral = _integrated(r, intervals, times)
    carry_integral = (_integrated(r-q, intervals, times)
                      if not isinstance(r, tuple) and not isinstance(q, tuple)
                      else rate_integral - _integrated(q, intervals, times))
    sums = np.zeros((len(checkpoints), 2, len(strikes)))
    squares = np.zeros_like(sums)
    model_sums=np.zeros((2,*sums.shape)); model_squares=np.zeros_like(model_sums)
    checkpoint_index = {step: i for i, step in enumerate(checkpoints)}
    for seed in seeds:
        rng = np.random.default_rng(seed)
        s_lsv, s_lv = np.zeros(paths), np.zeros(paths)
        variance = np.full(paths, v0)
        for step, dt in enumerate(intervals):
            lv = np.interp(s_lv, nodes, target[step])
            lsv = np.clip(np.interp(s_lsv, nodes, leverage[step]) *
                          np.sqrt(np.maximum(variance, 0.)), .001, EFFECTIVE_VOL_CAP)
            carry = _step_carry(r, q, step)
            mu_lsv = s_lsv + (carry-.5*lsv**2)*dt
            mu_lv = s_lv + (carry-.5*lv**2)*dt
            if step in checkpoint_index:
                # Integrate the final Gaussian exactly, reducing digital noise.
                def values(mu, vol):
                    sd = vol[:, None] * math.sqrt(dt)
                    d2 = (mu[:, None] - log_strikes) / sd
                    put = strikes*ndtr(-d2) - np.exp(mu[:, None]+.5*sd**2)*ndtr(-d2-sd)
                    return np.stack((put, ndtr(-d2)))
                discount=math.exp(-rate_integral[step])
                premiums=np.stack([values(mu_lsv,lsv),values(mu_lv,lv)])*discount
                diff = premiums[0]-premiums[1]
                if martingale_control:
                    # Both discounted spots have exactly the same expectation.
                    # A fixed analytic coefficient (not fitted on validation
                    # draws) reduces premium noise without changing its mean.
                    terminal_spread=discount*(np.exp(mu_lsv+.5*lsv**2*dt)-np.exp(mu_lv+.5*lv**2*dt))
                    sd0=math.sqrt(max(v0*times[step],1e-12))
                    d1=(-log_strikes+carry_integral[step]+.5*sd0**2)/sd0
                    diff[0]-=(-ndtr(-d1))[None,:]*terminal_spread[:,None]
                    d2=d1-sd0
                    digital_delta=-np.exp(-.5*d2**2)/math.sqrt(2*math.pi)/(math.exp(carry_integral[step])*sd0)
                    diff[1]-=digital_delta[None,:]*terminal_spread[:,None]
                i = checkpoint_index[step]
                model_sums[:,i]+=premiums.sum(axis=2)
                model_squares[:,i]+=(premiums**2).sum(axis=2)
                sums[i] += diff.sum(axis=1)
                squares[i] += np.square(diff).sum(axis=1)
            if step == checkpoints[-1]:
                break
            z_s, z_v = rng.standard_normal((2, paths))
            s_lsv = mu_lsv + lsv*math.sqrt(dt)*z_s
            s_lv = mu_lv + lv*math.sqrt(dt)*z_s
            variance = _heston_qe_vectorized(variance, kappa, theta, xi, dt, rho*z_s + orthogonal*z_v)
    n = paths * len(seeds)
    model_mean=model_sums/n
    model_half=1.96*np.sqrt(np.maximum(model_squares/n-model_mean**2,0.)/(n-1))
    mean = sums/n
    half = 1.96*np.sqrt(np.maximum(squares/n-mean**2, 0.)/(n-1))
    return [dict(expiry=float(times[step]), kind=kind, strike=float(strike),
                 error_bp=float(1e4*mean[i, j, k]), half_ci95_bp=float(1e4*half[i, j, k]),
                 limit_bp=limit,
                 lsv_premium=float(model_mean[0,i,j,k]),dupire_premium=float(model_mean[1,i,j,k]),
                 lsv_half_ci95_bp=float(1e4*model_half[0,i,j,k]),
                 dupire_half_ci95_bp=float(1e4*model_half[1,i,j,k]))
            for i, step in enumerate(checkpoints)
            for j, (kind, limit) in enumerate((("vanille", 5.), ("digitale", 10.)))
            for k, strike in enumerate(strikes)]


@lru_cache(maxsize=24)
def _qualification_rows(intervals, r, q, params, lo, hi, nodes, target_bytes, checkpoints, strikes=(.60, 1., 1.20), training_paths=TRAINING_PATHS, martingale_control=False, control_seeds=CONTROL_SEEDS):
    leverage, _ = _fit_marginal(intervals, r, q, params, lo, hi, nodes, target_bytes, training_paths)
    target = np.frombuffer(target_bytes, dtype=np.float64).reshape(len(intervals), nodes)
    u = dict(zip((key for key, _ in VARIANCE_DEFAULTS), params))
    return leverage_controls(u, r, intervals, target, leverage, lo, hi, checkpoints, seeds=control_seeds,
                             strikes=strikes, martingale_control=martingale_control, dividend_steps=q)


def leverage_digest(grids):
    digest = hashlib.sha256(LEVERAGE_VERSION.encode())
    for grid in grids:
        digest.update(grid.tobytes())
    return digest.hexdigest()


def prepare_mtf_leverage(script, context, dates, *, qualify, diffusion_knots=()):
    from .engine import (_build_lv_grid, _build_rate_term, _durations, _step_at,
                         mtf_simulation_axis, validate_model)
    from .local_vol import _build_dividend_step_matrix

    validate_model("lsv", context.underlyings)
    steps, dt = mtf_simulation_axis(script, context.T, dates, True, steps_per_year=context.steps_per_year,
                                    underlyings=context.underlyings, diffusion_knots=diffusion_knots)
    intervals = tuple(float(t) for t in _durations(dt, steps))
    rates = _build_rate_term(context.yield_curve or [], steps, dt, context.r)
    rate_steps = context.r if rates.step_fwd is None else rates.step_fwd
    dividend_steps = _build_dividend_step_matrix(context.underlyings, steps, dt)
    grids, nodes, lo, hi = _build_lv_grid(
        context.underlyings, rates, steps, dt,
        allow_ssvi_wings=True)
    residual = context.local_vol_anchor is not None
    training_paths = RESIDUAL_TRAINING_PATHS if residual else TRAINING_PATHS
    leverage = frozen_leverage(context.underlyings, rate_steps, intervals, (grids, nodes, lo, hi),
        training_paths=training_paths, dividend_steps=dividend_steps)
    if not qualify:
        return leverage
    if residual or context.yield_curve or dividend_steps is not None:
        anchors = context.local_vol_anchor if residual else [1.] * len(context.underlyings)
        qualify_residual_leverage(script, context.user_params, context.underlyings,
            rate_steps, intervals, (grids,nodes,lo,hi), leverage, anchors, dividend_steps=dividend_steps,
            training_paths=training_paths, control_seeds=RESIDUAL_CONTROL_SEEDS if residual else CONTROL_SEEDS)
        return leverage
    times = np.cumsum(intervals)
    # The MTF grid may not contain exactly six months. Use the nearest
    # simulation date and publish its actual expiry in the control.
    required = {steps - 1, int(np.argmin(abs(times - .5)))}
    required.update(_step_at(dt, t)-1 for event in script.events
                    for t in (event.dates or []) if 0 < t <= context.T)
    checkpoints = tuple(sorted(i for i in required if 0 <= i < steps))
    failures = []
    for i, (u, target) in enumerate(zip(context.underlyings, grids)):
        params = _variance_parameters(u)
        args = intervals, float(context.r), float(u.get("q", .02)), params, lo, hi, nodes, target.tobytes()
        rows = _qualification_rows(*args, checkpoints)
        worst = max(rows, key=lambda row: (abs(row["error_bp"])+row["half_ci95_bp"])/row["limit_bp"])
        if abs(worst["error_bp"])+worst["half_ci95_bp"] > worst["limit_bp"]:
            failures.append((u.get("name") or f"S{i+1}", worst))
    if failures:
        name, worst = max(failures, key=lambda item:
            (abs(item[1]["error_bp"])+item[1]["half_ci95_bp"])/item[1]["limit_bp"])
        raise ValueError(
            f"Levier LSV non qualifié pour {name} · {worst['kind']} à {worst['expiry']:.3f} an, "
            f"strike {100*worst['strike']:.0f} % du spot. Écart {worst['error_bp']:+.2f} pb "
            f"± {worst['half_ci95_bp']:.2f} pb (IC 95 %), seuil ± {worst['limit_bp']:.0f} pb.")
    return leverage


def qualify_residual_leverage(script, user_params, underlyings, r, intervals, local_grid, leverage, anchors, *,
                               dividend_steps=None, training_paths=RESIDUAL_TRAINING_PATHS,
                               control_seeds=RESIDUAL_CONTROL_SEEDS):
    """Out-of-sample qualification at the market anchor and contractual barriers.

    Strikes in controls are relative to the current market anchor; the payoff
    and official fixings remain relative to their contractual initial fixing.
    """
    from .engine import _step_at
    times = np.cumsum(intervals)
    r = _carry_input(r, len(intervals))
    required = {len(intervals)-1, int(np.argmin(abs(times-.5)))}
    required.update(_step_at(intervals,t)-1 for ev in script.events for t in ev.dates or [] if 0<t<=times[-1]+1e-9)
    checkpoints = tuple(sorted(i for i in required if 0<=i<len(intervals)))
    levels = []
    params = {p.name:p.stored_val for p in script.params}
    params.update(user_params or {})
    for monitor in script.monitors or []:
        if monitor.get('observable'):
            value=params.get(monitor['name'])
            if isinstance(value,(float,int)) and value>0:
                levels.append(float(value))
    grids,nodes,lo,hi=local_grid
    reports=[]
    for i,(u,target,anchor) in enumerate(zip(underlyings,grids,anchors)):
        strikes=tuple(sorted(set([.6,1.,1.2]+[round(level/anchor,12) for level in levels])))
        if len(strikes)>16:
            raise ValueError('LSV résiduel : plus de 16 niveaux distincts à qualifier pour un sous-jacent.')
        if any(not math.exp(lo)<strike<math.exp(hi) for strike in strikes):
            raise ValueError('LSV résiduel : une barrière contractuelle sort du domaine de qualification du levier.')
        q = _carry_input(u.get('q',.02) if dividend_steps is None else dividend_steps[:, i], len(intervals))
        args=tuple(float(t) for t in intervals),r,q,_variance_parameters(u),lo,hi,nodes,target.tobytes()
        fitted,_=_fit_marginal(*args,training_paths)
        if not np.array_equal(fitted,leverage[i]):
            raise ValueError('Le levier LSV fourni ne correspond pas à la calibration résiduelle.')
        rows=_qualification_rows(*args,checkpoints,strikes,training_paths,True,control_seeds)
        worst=max(rows,key=lambda row:(abs(row['error_bp'])+row['half_ci95_bp'])/row['limit_bp'])
        if abs(worst['error_bp'])+worst['half_ci95_bp']>worst['limit_bp']:
            raise ValueError(f"Levier LSV résiduel non qualifié pour {u.get('name',i+1)} : {worst['kind']} "
                f"à {worst['expiry']:.3f} an, strike {100*worst['strike']:.2f} % du spot courant. "
                f"Écart {worst['error_bp']:+.2f} pb ± {worst['half_ci95_bp']:.2f} pb (IC 95 %), "
                f"seuil ± {worst['limit_bp']:.0f} pb.")
        from ..volatility_surface import surface_from_underlying
        surface=surface_from_underlying(u,float(times[-1]))
        rate_integral = _integrated(r, intervals, times)
        dividend_integral = _integrated(q, intervals, times)

        def surface_put(strike, expiry, step):
            carry = (r - q) * expiry if not isinstance(r, tuple) and not isinstance(q, tuple) else (
                rate_integral[step] - dividend_integral[step])
            forward=math.exp(carry)
            sigma=float(surface.implied_vol(strike/forward,expiry))
            sd=sigma*math.sqrt(expiry)
            d1=(math.log(forward/strike)+.5*sd**2)/sd
            return math.exp(-rate_integral[step])*(strike*ndtr(-d1+sd)-forward*ndtr(-d1))
        # Copy cached rows before enriching; shared cache entries are immutable inputs.
        rows=[dict(row) for row in rows]
        for row in rows:
            k,t=row['strike'],row['expiry']
            step = int(np.searchsorted(times, t))
            h=1e-4*min(1.,k)
            target_price=(surface_put(k,t,step) if row['kind']=='vanille'
                          else (surface_put(k+h,t,step)-surface_put(k-h,t,step))/(2*h))
            row.update(surface_premium=target_price,
                lsv_vs_surface_bp=1e4*(row['lsv_premium']-target_price),
                dupire_vs_surface_bp=1e4*(row['dupire_premium']-target_price))
        reports.append(dict(underlying=u.get('name') or str(i+1),controls=rows,
                            worst_vanilla_bp=max(abs(x['error_bp'])+x['half_ci95_bp'] for x in rows if x['kind']=='vanille'),
                            worst_digital_bp=max(abs(x['error_bp'])+x['half_ci95_bp'] for x in rows if x['kind']=='digitale'),
                            anchor_spot_over_contract_strike=anchor,initial_variance=_variance_parameters(u)[0]))
    return dict(status='QUALIFIED',version=LEVERAGE_VERSION,digest=leverage_digest(leverage),
                control_method='CONDITIONAL_LAST_STEP_AND_MARTINGALE_CV',
                variance_policy='CONTEXT_V0_ASSUMPTION',training_paths=training_paths,
                control_paths=CONTROL_PATHS*len(control_seeds),effective_vol_cap=EFFECTIVE_VOL_CAP,
                underlyings=reports)
