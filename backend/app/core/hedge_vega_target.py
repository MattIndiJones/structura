"""Short realized-volatility signals and joint repricing of an issuance and its hedge."""

from bisect import bisect_right
from math import copysign, fsum, isfinite, log, sqrt


def short_volatility_signals(snapshot, windows):
    days, closes = snapshot.get("days", []), snapshot.get("closes", [])
    if len(days) != len(closes):
        return {}
    # A return ending at a break spans a known provider gap and is left out;
    # a missing close on an expected session still invalidates the window.
    breaks = set(snapshot.get("return_breaks", ()))
    kept = [(end, log(closes[end] / closes[end - 1]) ** 2 if closes[end - 1] and closes[end] else None)
            for end in range(1, len(closes)) if end not in breaks]
    ends = [end for end, _ in kept]
    output = {}
    for window, lag in windows:
        levels = {}
        observations = output[window, lag] = {}
        for i in range(window, len(days)):
            stop = bisect_right(ends, i)
            if stop < window:
                continue
            sample = [value for _, value in kept[stop - window:stop]]
            if None in sample:
                continue
            level = levels[i] = sqrt(fsum(sample) * 252 / window)
            previous = levels.get(i - lag)
            # Missing sessions invalidate the current window or its lagged comparison.
            if previous is not None:
                observations[days[i]] = (level, level - previous)
    return output


def signed_vega_target(config, vega, nominal, observation):
    vol, move = observation if observation is not None else (None, None)
    regime, keep = "normal", config.normal_keep
    if config.mode == "fixed":
        regime = "fixed"
    elif move is None:
        regime = "unavailable"
    elif vega and abs(move) >= config.trend_threshold:
        if move * vega > 0.:
            regime, keep = "favorable", config.favorable_keep
        else:
            regime, keep = "adverse", config.adverse_keep
    requested = vega * keep
    cap = nominal * config.vega_budget / (config.vol_shock * 100) if config.vega_budget else None
    target = copysign(min(abs(requested), cap), requested) if cap is not None else requested
    return {"regime": regime, "short_vol": vol, "vol_move": move, "requested_vega": requested,
            "target_vega": target, "vega_limit": cap}


class PortfolioShock:
    def __init__(self, pricer, issuance, ticker, day, spot, history, product_price, spot_shock, vol_shock):
        self.pricer, self.issuance, self.ticker, self.day, self.spot = pricer, issuance, ticker, day, spot
        self.history, self.product_price = history, product_price
        self.corners = [(spot * (1. + move), vol) for move in (-spot_shock, spot_shock)
                        for vol in (-vol_shock, vol_shock)]
        self.product_moves = None
        self.option_moves = {}

    def _value_options(self, contract):
        pricer, ticker, day = self.pricer, self.ticker, self.day
        base = pricer.vanilla(contract, ticker, day, self.spot)["price"]
        return [contract.multiplier * (pricer.vanilla(contract, ticker, day, spot, volatility_shift=shift)["price"] - base)
                for spot, shift in self.corners]

    def _product_moves(self):
        pricer = self.pricer
        # Keep contractual observations already known at this close fixed.
        return [pricer.request.terms.nominal * (self.product_price - pricer.exotic(
            self.issuance, self.ticker, self.day, self.spot, *self.history, (), pricing_spot=spot, volatility_shift=shift,
        )["price"]) for spot, shift in self.corners]

    def loss(self, positions, shares):
        ticker, day = self.ticker, self.day
        if self.product_moves is None:
            self.product_moves = self._product_moves()
        moves = [value + shares * (spot - self.spot) for value, (spot, _) in zip(self.product_moves, self.corners)]
        for contract, quantity in positions.items():
            if contract not in self.option_moves:
                self.option_moves[contract] = self._value_options(contract)
            for i, change in enumerate(self.option_moves[contract]):
                moves[i] += quantity * change
        if not all(map(isfinite, moves)):
            raise ValueError(f"Choc du portefeuille non valorisable pour {ticker} le {day}.")
        return max(0., -min(moves))
