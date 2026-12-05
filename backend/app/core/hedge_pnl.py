"""Sequential close-to-close attribution of a hedge study's held positions."""

from dataclasses import dataclass, field
from datetime import date, timedelta
from math import fsum


@dataclass(frozen=True)
class MarketEffects:
    theta: float = 0.
    spot: float = 0.
    volatility: float = 0.
    fixing: float = 0.
    quote_basis: float = 0.
    # Dated rate curve and dividend yield moving between two closes (zero under flat manual inputs).
    rates: float = 0.

    def __add__(self, other):
        return MarketEffects(self.theta + other.theta, self.spot + other.spot,
                             self.volatility + other.volatility, self.fixing + other.fixing,
                             self.quote_basis + other.quote_basis, self.rates + other.rates)


@dataclass
class OptionAttribution:
    delta: float = 0.
    spot_remainder: float = 0.
    volatility: float = 0.
    theta: float = 0.
    expiry: float = 0.
    quote_basis: float = 0.
    rates: float = 0.
    contracts: dict = field(default_factory=dict)

    def add(self, effects: MarketEffects, linear_delta: float):
        self.delta += linear_delta
        self.spot_remainder += effects.spot - linear_delta
        self.volatility += effects.volatility
        self.theta += effects.theta
        self.expiry += effects.fixing
        self.quote_basis += effects.quote_basis
        self.rates += effects.rates

    def record_trade(self, option, day):
        key = (option["kind"], option["strike"], option["expiry"], option.get("multiplier", 1.))
        if key not in self.contracts:
            tenor = (date.fromisoformat(option["expiry"]) - date.fromisoformat(day)).days
            self.contracts[key] = {**option, "first_trade": day, "tenor_days": tenor}

    def summary(self, gross, costs, *, complete, reconstructed=False):
        components = None
        if complete:
            components = {
                "delta": self.delta, "spot_remainder": self.spot_remainder,
                "volatility": self.volatility, "theta": self.theta,
                "expiry": self.expiry, "quote_basis": self.quote_basis,
            }
            if self.rates:
                components["rates"] = self.rates
            components["residual"] = gross - fsum(components.values())
        return {
            "gross": gross, "costs": costs, "net": gross + costs if costs is not None else None,
            "components": components, "contracts": list(self.contracts.values()),
            "reconstructed": reconstructed and complete,
        }


@dataclass(frozen=True)
class ExplainPeriod:
    previous_day: date
    day: date
    previous_spot: float
    spot: float

    def product(self, pricer, issuance, ticker, history, previous_history, *,
                previous_price, price, previous_flows, flows, was_active, at_fixing):
        nominal = pricer.request.terms.nominal
        carry_changed = pricer.carry_changed(ticker, self.previous_day, self.day)

        def signed_pv(entries, asof, carry=None):
            return -nominal * fsum(
                pricer.cashflow_pv(flow["cf"], asof, payment, carry_asof=carry)
                for flow in entries
                if (payment := date.fromisoformat(flow["payment_date"])) > self.previous_day
            )

        debt_theta = (signed_pv(previous_flows, self.day, self.previous_day)
                      - signed_pv(previous_flows, self.previous_day))
        debt_rates = (signed_pv(previous_flows, self.day) - signed_pv(previous_flows, self.day, self.previous_day)
                      if carry_changed else 0.)
        if not was_active:
            return MarketEffects(theta=debt_theta, rates=debt_rates)

        clock = self.day - timedelta(days=1) if at_fixing else self.day
        clock_history = previous_history if at_fixing else history

        def revalue(spot, vol_date, carry_date):
            return -nominal * pricer.exotic(issuance, ticker, clock, spot, *clock_history, (),
                                           pricing_spot=spot, volatility_asof=vol_date,
                                           carry_asof=carry_date)["price"]

        # Sequence: time, spot, volatility, then the dated curve and dividend; the fixing closes the day.
        initial = -nominal * previous_price
        before = self.previous_day
        after_time = initial if clock == before else revalue(self.previous_spot, before, before)
        after_spot = after_time if self.spot == self.previous_spot else revalue(self.spot, before, before)
        current = -nominal * price
        vol_changed = pricer.volatility_changed(ticker, before, self.day)
        after_vol = after_spot
        if vol_changed:
            after_vol = revalue(self.spot, self.day, before) if at_fixing or carry_changed else current
        after_rates = after_vol
        if carry_changed:
            after_rates = revalue(self.spot, self.day, self.day) if at_fixing else current
        # A newly fixed debt is valued at the fixing close, including any same-day settlement.
        new_flows = (flow for flow in flows if date.fromisoformat(flow["date"]) > self.previous_day)
        fixing = current - after_rates + signed_pv(new_flows, self.day) if at_fixing else 0.
        return MarketEffects(after_time - initial + debt_theta, after_spot - after_time, after_vol - after_spot, fixing,
                             rates=after_rates - after_vol + debt_rates)

    def option(self, pricer, ticker, contract, position, previous_mark, quote, expiry_spot):
        at_expiry = expiry_spot is not None
        mark_day = contract.expiry if at_expiry else self.day
        mark_spot = expiry_spot if at_expiry else self.spot
        clock = mark_day - timedelta(days=1) if at_expiry else mark_day

        def revalue(asof, spot, vol_date, carry_date):
            return position * pricer.vanilla(contract, ticker, asof, spot, volatility_asof=vol_date,
                                             carry_asof=carry_date)["price"]

        before = self.previous_day
        initial = revalue(before, self.previous_spot, before, before)
        after_time = initial if clock == before else revalue(clock, self.previous_spot, before, before)
        after_spot = after_time if mark_spot == self.previous_spot else revalue(clock, mark_spot, before, before)
        after_vol = revalue(clock, mark_spot, mark_day, before)
        after_rates = (revalue(clock, mark_spot, mark_day, mark_day)
                       if pricer.carry_changed(ticker, before, mark_day) else after_vol)
        final = revalue(mark_day, mark_spot, mark_day, mark_day) if at_expiry else after_rates
        observed = position * (quote.bid + quote.ask) / 2 if quote and not at_expiry else final
        return MarketEffects(after_time - initial, after_spot - after_time, after_vol - after_spot,
                             final - after_rates, (observed - final) - (previous_mark - initial),
                             rates=after_rates - after_vol)


def reconcile_pnl(change, product, option, spot_pnl, costs, funding, dividends):
    factors = {
        "spot": product.spot + spot_pnl + option.spot,
        "volatility": product.volatility + option.volatility,
        "theta": product.theta + option.theta,
        "fixings": product.fixing + option.fixing,
        "costs": costs,
        "funding": funding,
        "dividends": dividends,
        "quote_basis": option.quote_basis,
        "rates": product.rates + option.rates,
    }
    factors["residual"] = change - fsum(factors.values())
    return {**factors, "theta_product": product.theta, "theta_options": option.theta}


def _read_legacy_components(attribution, rows, reference):
    if not reference or len(rows) < 2 or [row["date"] for row in rows] != [row["date"] for row in reference]:
        return False
    for previous, row, ref_previous, ref_row in zip(rows, rows[1:], reference, reference[1:]):
        mark, benchmark = row.get("pnl_explain"), ref_row.get("pnl_explain")
        prior_delta = previous.get("delta_options_units")
        shares, ref_shares = previous.get("shares"), ref_previous.get("shares")
        if not mark or not benchmark or shares is None or ref_shares is None or (
                previous.get("options") and prior_delta is None):
            return False
        move = row["spot"] - previous["spot"]
        effect = MarketEffects(
            spot=mark["spot"] - benchmark["spot"] - (shares - ref_shares) * move,
            volatility=mark["volatility"] - benchmark["volatility"],
            theta=mark["theta_options"], fixing=mark["fixings"] - benchmark["fixings"],
            quote_basis=mark["quote_basis"],
        )
        attribution.add(effect, (prior_delta or 0.) * move)
    return True


def add_archived_option_attribution(result):
    """Expose the same summary when the saved journals support a reconciliation."""
    for case in result["cases"]:
        strategies = case["strategies"]
        reference = next((s["rows"] for s in strategies if s.get("option_orders") == 0 and s.get("rows")), [])
        for strategy in strategies:
            if "option_attribution" in strategy:
                continue
            attribution = OptionAttribution()
            gross = strategy["bridge"]["option"]
            count = strategy.get("option_orders")
            rows = strategy.get("rows", [])
            orders = [(order, row["date"]) for row in rows for order in row.get("orders", [])
                      if order["kind"] == "option" and order.get("option")]
            for order, day in orders:
                attribution.record_trade(order["option"], day)
            costs = -fsum(order["cost"] for order, _ in orders) if count == len(orders) else None
            complete = count == 0 or bool(orders and _read_legacy_components(attribution, rows, reference))
            strategy["option_attribution"] = attribution.summary(gross, costs, complete=complete, reconstructed=bool(orders))
    return result
