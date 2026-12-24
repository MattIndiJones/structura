"""Comparable pricing samples and their origin-anchored difference."""
from dataclasses import fields
import math

from .payscript.rates import build_payment_discount
from .valuation_context import json_transport_fingerprint


_NORMAL_95 = 1.96  # Same multiplier as run_mc's published IC.
_PRICE_ROUNDING = .00005  # Half the displayed price tick, in % of nominal.


def pricing_provenance(context, script, result, cashflows=()):
    """Signed with the Pricer result and independently recomputed for the MtF."""
    times = (result.get('time_axis') or {}).get('grid_times')
    if not times:
        return None
    events = []
    for event in script.events:
        row = {field.name: getattr(event, field.name) for field in fields(event)
               if field.name not in {"fn", "contract_times"}}
        if event.contract_times and event.reads_payoff_time and context.contractual_payoff_time:
            row["contract_times"] = event.contract_times
        events.append(row)
    contract = dict(source=context.script_text, events=events, strike_dates=script.strike_fix_dates,
                    strike_reduction=script.strike_fix_reduction,
                    realized_windows=script.releves_realises, maturity=context.T,
                    payment_t=context.maturity_payment_t, strike_t=context.strike_set_t,
                    params=context.user_params)
    state = dict(replay=context.state, unpaid=[flow for flow in cashflows
                 if flow['payment_t'] > 1e-9 and flow['amount'] != 0.])
    market = dict(underlyings=context.underlyings, correlation=context.corr_matrix, r=context.r,
                  rate_curve=context.yield_curve, funding_curve=context.funding_curve,
                  funding_spread=context.funding_spread, sigma_r=context.sigma_r, a_r=context.a_r)
    curve_conventions = getattr(context, 'curve_conventions', None)
    if curve_conventions and curve_conventions.get('origin') != 'legacy':
        market['curve_origin'] = {key: curve_conventions.get(key) for key in
                                  ('version', 'origin', 'reference_date', 'market_as_of', 'source', 'snapshot_id')}
    model = dict(model=context.model, monitoring=context.barrier_monitoring, atm_curve=context.gbm_atm_curve,
                 surface_anchor=context.local_vol_anchor, antithetic=context.antithetic)
    discount = build_payment_discount(context.r, context.yield_curve, funding_curve=context.funding_curve,
                                      funding_spread=context.funding_spread)
    return dict(convention='EXACT_ZERO_PILLARS_V1', measure='Q',
                context={name: json_transport_fingerprint(payload) for name, payload in
                         dict(contract=contract, state=state, market_and_calibration=market, model=model).items()},
                grid=json_transport_fingerprint(times), grid_steps=len(times) - 1,
                discount_factor=discount(context.value_date_t),
                seed=context.seed, paths=context.N, steps_per_year=context.steps_per_year)


def compare_observed_pricer(observed, provenance, origin_price_pct, origin_ci95_pct):
    """Check only verified matching prices. Independent samples may differ."""
    if not observed:
        return None
    if observed.get('status') is not None:
        return observed
    if not provenance:
        return dict(status='different_context', differences=['contract_state'])

    chart = observed['provenance']
    factor = chart['discount_factor']
    quote = observed['price_pct']
    price = quote * factor
    difference = origin_price_pct - price
    summary = dict(quote_price_pct=quote, origin_price_pct=price, difference_bp=100 * difference,
                   seed=chart['seed'], paths=chart['paths'], steps_per_year=chart['steps_per_year'],
                   grid_fingerprint=chart['grid'], grid_steps=chart.get('grid_steps'))
    differences = [name for name, value in provenance['context'].items()
                   if chart['context'].get(name) != value]
    differences.extend(name for name in ('convention', 'measure') if chart.get(name) != provenance[name])
    if differences:
        return {**summary, 'status': 'different_context', 'differences': differences}
    if chart['grid'] != provenance['grid']:
        return {**summary, 'status': 'different_grid', 'differences': ['diffusion_grid']}

    # Each source rounds independently to its reporting grid. Discounting the
    # Pricer quote scales the size of its rounding interval to origin units.
    rounding = _PRICE_ROUNDING * (1. + factor) + 1e-12
    if chart['seed'] == provenance['seed']:
        if chart['paths'] != provenance['paths']:
            return {**summary, 'status': 'non_independent_samples', 'differences': ['sample_size']}
        status = 'same_sample' if abs(difference) <= rounding else 'same_sample_difference'
        return {**summary, 'status': status, 'differences': []}

    quote_ci = observed['ci95_pct']
    monte_carlo_se = math.hypot(
        (origin_ci95_pct[1] - origin_ci95_pct[0]) / (2 * _NORMAL_95),
        (quote_ci[1] - quote_ci[0]) * factor / (2 * _NORMAL_95))
    margin = _NORMAL_95 * monte_carlo_se
    if monte_carlo_se == 0.:
        # An observed sample can be constant even for a non-constant payoff.
        status = 'equal_at_reporting_precision' if abs(difference) <= rounding else 'no_observed_sampling_variance'
    else:
        status = 'within_sampling_interval' if abs(difference) <= margin + rounding else 'outside_sampling_interval'
    return {**summary, 'status': status, 'differences': [], 'combined_se_pct': monte_carlo_se,
            'difference_ci95_bp': [100 * (difference - margin), 100 * (difference + margin)],
            'z_score': difference / monte_carlo_se if monte_carlo_se else None}
