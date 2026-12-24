"""Booking-style revaluation waterfall on two frozen valuation contexts."""
from dataclasses import replace
from math import fsum, isfinite

from .compute.pricers.var_scenario import residual_script_from_payload
from .valuation_attribution import reprice_with_receivables, with_dividend_inputs
from .valuation_context import ValuationContext, valuation_context_from_dict


_DIFFUSION_FIELDS = (
    "sigma", "vol_surface", "smile_parameter_mode", "v0", "kappa", "theta", "xi", "rho",
    "alpha", "beta", "nu", "rho_h", "vol_corr_share", "skew", "curvature",
)
_RATE_FIELDS = ("r", "yield_curve", "funding_curve", "funding_spread", "sigma_r", "a_r")
_TIME_FIELDS = ("T", "maturity_payment_t", "value_date_t", "strike_set_t")


def _spot_state(state: dict, spots: list[float]) -> dict:
    return {**state, "spot_mult": spots, "spot_base": spots, "wof0_init": min(spots)}


def _apply_underlyings(context: ValuationContext, target: list[dict], selected: frozenset[int]):
    return replace(context, underlyings=[target[i] if i in selected else asset
                                         for i, asset in enumerate(context.underlyings)])


def _diffusion_target(base: list[dict], target: list[dict]) -> list[dict]:
    return [{**{key: value for key, value in old.items() if key not in _DIFFUSION_FIELDS},
             **{key: new[key] for key in _DIFFUSION_FIELDS if key in new}}
            for old, new in zip(base, target)]


def _ordered_asset_effects(indices, value):
    """Average contract and reverse orders, assigning all interactions once."""
    forward = tuple(indices)
    if not forward:
        return {}
    contributions = dict.fromkeys(forward, 0.0)
    initial = value(frozenset())
    for order in (forward, tuple(reversed(forward))):
        selected = frozenset()
        previous = initial
        for index in order:
            selected = selected | {index}
            price = value(selected)
            contributions[index] += (price - previous) / 2
            previous = price
    return contributions


def explain_archived_valuations(before: dict, after: dict) -> dict:
    """Return repriced endpoints and additive effects as fractions of nominal.

    Contractual state and detached receivables move together at the time step.
    Spot, dividend and diffusion effects are revalued per underlying in a
    documented order. Shared factors stay at deal level. Changes of numerical
    settings and model family are repriced last, outside the asset allocations.
    """
    if before.get("settlement_claim") or after.get("settlement_claim"):
        raise ValueError("La position est une créance de remboursement.")
    if any(before.get(key) != after.get(key) for key in (
        "script_text", "frozen_calendar", "constat_values", "strike_date", "value_date", "settlement_ccy",
    )):
        raise ValueError("Les termes contractuels diffèrent entre les deux valorisations.")

    old = valuation_context_from_dict(before["valuation_context"])
    new = valuation_context_from_dict(after["valuation_context"])
    old_spots = before["norm_spots"]
    new_spots = after["norm_spots"]
    size = len(old.underlyings)
    if not size or not (size == len(new.underlyings) == len(old_spots) == len(new_spots)):
        raise ValueError("Les paniers archivés sont incompatibles.")
    if any(not isfinite(spot) or spot <= 0 for spot in [*old_spots, *new_spots]):
        raise ValueError("Un cours normalisé archivé est invalide.")

    old_script = residual_script_from_payload(before)
    new_script = residual_script_from_payload(after)
    price_before = reprice_with_receivables(old_script, old, before)
    effects = {}
    underlyings = [{"index": i, "spot": 0.0, "dividends": 0.0, "volatility": 0.0} for i in range(size)]

    def reprice(context):
        return reprice_with_receivables(new_script, context, after)

    current = replace(old, **{key: getattr(new, key) for key in _TIME_FIELDS},
                      state=_spot_state(new.state, old_spots))
    price = reprice(current)
    effects["time_state"] = price - price_before

    def move(key: str, target: ValuationContext):
        nonlocal current, price
        next_price = reprice(target) if target != current else price
        effects[key] = next_price - price
        current, price = target, next_price

    def move_assets(key: str, indices, context_for):
        nonlocal current, price
        prices = {frozenset(): price}

        def value(selected):
            if selected not in prices:
                prices[selected] = reprice(context_for(selected))
            return prices[selected]

        for index, effect in _ordered_asset_effects(indices, value).items():
            underlyings[index][key] = effect
        selected = frozenset(indices)
        next_price = value(selected)
        effects[key] = next_price - price
        current, price = context_for(selected), next_price

    interpolate_anchors = old.local_vol_anchor is not None and new.local_vol_anchor is not None
    spot_indices = [i for i in range(size) if old_spots[i] != new_spots[i] or (
        interpolate_anchors and old.local_vol_anchor[i] != new.local_vol_anchor[i])]

    def spot_context(selected):
        spots = [new_spots[i] if i in selected else old_spots[i] for i in range(size)]
        anchors = old.local_vol_anchor
        if interpolate_anchors:
            anchors = [new.local_vol_anchor[i] if i in selected else old.local_vol_anchor[i] for i in range(size)]
        return replace(current, state=_spot_state(new.state, spots), local_vol_anchor=anchors)

    move_assets("spot", spot_indices, spot_context)
    dividends = with_dividend_inputs(current.underlyings, new.underlyings)
    move_assets("dividends", [i for i in range(size) if current.underlyings[i] != dividends[i]],
                lambda selected: _apply_underlyings(current, dividends, selected))

    if old.model == new.model:
        diffusion = _diffusion_target(current.underlyings, new.underlyings)
        move_assets("volatility", [i for i in range(size) if current.underlyings[i] != diffusion[i]],
                    lambda selected: _apply_underlyings(current, diffusion, selected))
    else:
        effects["volatility"] = 0.0

    move("correlation", replace(current, corr_matrix=new.corr_matrix))
    move("rates_funding", replace(current, **{key: getattr(new, key) for key in _RATE_FIELDS}))
    move("model_settings", new)
    if not all(isfinite(value) for value in (price_before, price, *effects.values())):
        raise ValueError("La revalorisation archivée contient un résultat non fini.")
    return {"before": price_before, "after": price, "effects": effects, "underlyings": underlyings}
