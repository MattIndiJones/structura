"""Synthetic native receipt scenarios for fund stress."""

from datetime import datetime
from math import fsum, isclose

from ..core.product.credit_pricing import CreditCoupon, CreditQuote, calibrate_survival, value_cds, value_cln
from ..core.product.credit_results import CreditContext
from ..core.product.models import CDSTerms, CLNTerms, FRNTerms, IRSTerms
from ..core.product.native_market import NativeValuationContext
from ..core.product.rates_payscript import rates_payoff
from ..core.product.rates_pricing import _check_binding, _template_amount, _value
from . import native_template_deal_valuation as native
from .fund_marks import number
from .product_repository import ProductError


NATIVE_BPS_RANGE = (-500, 500)
_INSTRUMENTS = {"FRN": "rates", "IRS": "rates", "CDS": "credit", "CLN": "credit"}
_TERMS = {"rates": (FRNTerms, IRSTerms), "credit": (CDSTerms, CLNTerms)}


def native_family(position: dict) -> str | None:
    if position.get("kind") != "DEAL":
        return None
    return _INSTRUMENTS.get(str(position.get("instrument") or "").upper())


def native_archive_ids(position: dict) -> tuple[int, ...]:
    evidence = position.get("internal_evidence") or {}
    return tuple(value for value in evidence.get("native_archive_ids", ()) if type(value) is int and value > 0)


def native_capabilities(positions: list) -> dict:
    coverage = {family: {"positions": 0, "archived_positions": 0,
                         "bounds": {"min": NATIVE_BPS_RANGE[0], "max": NATIVE_BPS_RANGE[1]}}
                for family in _TERMS}
    for position in positions:
        family = native_family(position)
        if family is not None:
            coverage[family]["positions"] += 1
            coverage[family]["archived_positions"] += bool(native_archive_ids(position))
    return {"market_quality": "synthetic", **coverage}


def _rates_pv(product, context: NativeValuationContext, bps: float) -> float:
    if not isinstance(context, NativeValuationContext):
        raise ValueError("Courbes OIS et de projection absentes de l’archive.")
    terms, schedule, market = _check_binding(product, context)
    payoff = rates_payoff(product)[0] if terms.payoff_mode == "scripted" else _template_amount
    direction = 1 if context.side == "BUY" else -1
    value = _value(terms, schedule, market, context.nominal, direction, payoff,
                   discount_bump=bps / 10_000, projection_bump=bps / 10_000)
    return fsum(flow.pv_eur for flow in value.flows)


def _credit_pv(product, output, bps: float) -> float:
    context = output.context
    if not isinstance(context, CreditContext) or output.result.state != "alive":
        raise ValueError("Le choc de spread couvre le crédit vivant muni de cotations au pair.")
    market = context.market.to_dict()
    quotes = tuple(CreditQuote.model_validate(quote) for quote in market.get("source_quotes", ()))
    if not quotes or any(quote.kind != "par_spread" for quote in quotes):
        raise ValueError("Courbe de spreads CDS au pair absente de l’archive.")
    if any(not 0 <= quote.value + bps <= 10_000 for quote in quotes):
        raise ValueError("Le choc sort les cotations de spreads de leur domaine de calibration.")
    shifted = tuple(quote.model_copy(update={"value": quote.value + bps}) for quote in quotes)
    ois = market["ois_rate"]
    curve = calibrate_survival(shifted, discount=ois, recovery=market["calibration_recovery_fraction"]).curve
    terms = product.terms
    cds = isinstance(terms, CDSTerms)
    day = context.valuation_date
    leg = next(leg for leg in product.native_schedule.legs if leg.kind == ("premium" if cds else "fixed_coupon"))
    periods = tuple(period for period in leg.periods if period.credit_observation_date > day and period.payment_date >= day)
    if not periods:
        raise ValueError("Aucun flux contingent futur à cet arrêté.")

    def years(value):
        return (value - day).days / 365

    coupons = tuple(CreditCoupon(start=years(period.accrual_start), end=years(period.accrual_end),
                                 payment=years(period.payment_date), observation=years(period.credit_observation_date),
                                 year_fraction=period.year_fraction) for period in periods)
    maturity = years(periods[-1].credit_observation_date)
    accrued = max(0, (day - periods[0].accrual_start).days) / 360
    common = {"nominal": context.nominal, "recovery": market["pricing_recovery_fraction"], "coupons": coupons}
    if cds:
        value = value_cds(curve, ois, maturity + 1 / 365, coupon_bps=terms.premium_leg.coupon_bps,
                          protected_from=max(0.0, years(terms.effective_date)), initial_accrued_fraction=accrued, **common)
    else:
        principal = next(event.date for leg in product.native_schedule.legs if leg.kind == "principal" for event in leg.events)
        value = value_cln(curve, ois, maturity, coupon_rate=terms.fixed_leg.coupon_rate, principal_payment=years(principal),
                          settlement_delay=terms.default_settlement_lag_calendar_days / 365,
                          funding_bps=market["funding_bps"], accrued_fraction=accrued, **common)
    detached = next((metric.value for metric in output.result.metrics if metric.key == "detached_pv"), None)
    if detached is None:
        raise ValueError("Valorisation archivée des flux déjà acquis indisponible.")
    return value.dirty_pv_eur * (1 if context.side == "BUY" else -1) + detached


def _position_stress(position, archives, as_of, cutoff, family, bps):
    evidence = position.get("internal_evidence") or {}
    reason = "Archive native de recette du jour indisponible pour cette position."
    for archive_id in native_archive_ids(position):
        archive = archives.get(archive_id)
        if (archive is None or archive.run_type != native.RUN_TYPE or archive.deal_id != position.get("deal_id")
                or archive.contract_version != evidence.get("contract_version")):
            continue
        try:
            inputs, output = native._read(archive)
            if output.context.valuation_date.isoformat() != as_of:
                continue
            if inputs.cutoff > cutoff:
                reason = "L’heure du reçu natif est postérieure à la coupure du fonds."
                continue
            if not isinstance(inputs.product.terms, _TERMS[family]):
                continue
            if archive.engine_fingerprint != native._engine(family):
                raise ValueError("Le moteur de l’archive native ne correspond pas au moteur de rejeu.")
            if (output.context.product_id, output.context.terms_version, output.context.terms_fingerprint,
                    output.context.schedule_fingerprint, output.context.cutoff) != (
                inputs.product.product_id, inputs.product.terms_version, inputs.product.terms_fingerprint,
                inputs.product.native_schedule.fingerprint, inputs.cutoff,
            ):
                raise ValueError("Le contexte de marché du reçu contredit le contrat ou l’arrêté archivé.")
            nominal = number(position.get("quantity"))
            signed_nominal = output.context.nominal * (1 if output.context.side == "BUY" else -1)
            if (position.get("currency") != "EUR" or nominal is None
                    or not isclose(nominal, signed_nominal, abs_tol=0.005, rel_tol=0)):
                raise ValueError("Nominal signé ou devise de l’archive incompatible avec la position.")
            base = output.economic_dirty_pv_eur
            if family == "rates":
                replay = _rates_pv(inputs.product, output.context, 0)
                market = output.context.market
                source = {"id": market.market_id, "version": market.market_version,
                          "fingerprint": market.market_fingerprint,
                          "method": "PARALLEL_OIS_AND_PROJECTION_ZERO_RATES"}
            else:
                replay = _credit_pv(inputs.product, output, 0)
                market = output.context.market.to_dict()
                source = {"id": market["provenance"]["reference"], "fingerprint": output.context.fingerprint,
                          "method": "PARALLEL_PAR_SPREADS_REBOOTSTRAPPED"}
            if base is None or not isclose(base, replay, abs_tol=0.005, rel_tol=0):
                raise ValueError("Le rejeu sans choc diverge de la valeur archivée.")
            stressed = (_rates_pv(inputs.product, output.context, bps) if family == "rates"
                        else _credit_pv(inputs.product, output, bps))
            if number(stressed) is None:
                raise ValueError("La valorisation sous choc n’est pas finie.")
            pnl = stressed - replay
            return {"status": "REPRICED", "archive_id": archive.id,
                    "base_mtm": base, "stressed_mtm": base + pnl, "pnl": pnl,
                    "evidence": {**source, "market_cutoff": inputs.cutoff.isoformat(), "context_hash": archive.context_hash,
                                 "replay_difference": replay - base}}
        except (ArithmeticError, KeyError, TypeError, ValueError, ProductError, StopIteration) as error:
            reason = str(error) or "Le contexte natif n’est pas exploitable pour ce choc."
    return {"status": "UNAVAILABLE", "reason": reason, "archive_id": None, "base_mtm": None,
            "stressed_mtm": None, "pnl": None, "evidence": None}


def native_position_stress(position: dict, archives: dict, as_of: str, cutoff: datetime | None,
                           family: str, bps: float) -> dict:
    if cutoff is None:
        return {"family": family, "market_quality": "synthetic", "currency": "EUR", "shock_bps": bps,
                "status": "UNAVAILABLE", "reason": "La coupure effective de l’arrêté n’est pas archivée.",
                "archive_id": None, "base_mtm": None, "stressed_mtm": None, "pnl": None, "evidence": None}
    result = _position_stress(position, archives, as_of, cutoff, family, bps)
    return {"family": family, "market_quality": "synthetic", "currency": "EUR", "shock_bps": bps, **result}
