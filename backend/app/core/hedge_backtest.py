"""Chronological, self-financing replay of a short note and its equity hedges."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from math import ceil, expm1, isfinite

from dateutil.relativedelta import relativedelta

from .calendars import BusinessDayConvention, add_business_days, adjust, business_days_between
from .hedge_pnl import ExplainPeriod, MarketEffects, OptionAttribution, reconcile_pnl
from .hedge_pricing import RATE_BUMP, HedgePricer, PriceCache, Vanilla, issue, yearfrac
from .hedge_search import solver_snapshot
from .hedge_study import EffectiveCashDividend, HedgeRule
from .hedge_vega_target import PortfolioShock, short_volatility_signals, signed_vega_target


@dataclass(frozen=True)
class Intent:
    signal_date: date
    spot_size: float | None = None
    spot_if_rejected: float | None = None
    option_targets: dict[Vanilla, int] | None = None
    gap_fixing: date | None = None
    contractual_spot_size: float | None = None
    contractual_spot_if_rejected: float | None = None
    option_spot_size: float = 0.
    option_spot_if_rejected: float = 0.
    option_delta_review: bool = False
    signal_spot: float | None = None
    option_risks_at_signal: dict[Vanilla, dict] = field(default_factory=dict)
    note_delta_at_signal: float | None = None
    gapped_delta_at_signal: float | None = None
    contractual_spot_jump: float = 0.
    contractual_date: date | None = None
    missed_execution_date: date | None = None


_BARRIER_PARAMETERS = {"recall": "M_AC_BAR", "protection": "M_KI_BAR", "coupon": "M_CPN_BAR"}
FIXING_STRESS_WIDTH = .001


def active_barrier_gaps(issuance, rule, day, spot, venue):
    observations = issuance.observations
    next_rank = bisect_right(observations, day)
    if next_rank == len(observations):
        return []
    initial_spot = next(iter(issuance.product.strike_levels.values()))
    terms = issuance.product.market["user_params"]
    active = []
    for gap in rule.barrier_gaps:
        if not gap.amount:
            continue
        parameter = _BARRIER_PARAMETERS[gap.barrier]
        level = terms[parameter]
        shifted = gap.shifted(level)
        if not shifted * initial_spot <= spot < level * initial_spot:
            continue
        rank = len(observations) - 1 if gap.barrier == "protection" else next_rank
        fixing = observations[rank]
        if business_days_between(day, fixing, venue) <= gap.window_sessions:
            active.append((rank, parameter, gap.barrier, level, shifted, fixing))
    return sorted(active)


class QuoteBook:
    def __init__(self, rows):
        self.by_day = defaultdict(dict)
        for row in rows:
            contract = Vanilla(row.expiry, row.strike, row.kind, row.multiplier)
            quotes = self.by_day[row.ticker.upper(), row.date]
            if contract in quotes:
                raise ValueError(f"Cotation option en double pour {row.ticker} le {row.date}.")
            quotes[contract] = row

    def get(self, ticker, day, contract):
        return self.by_day.get((ticker, day), {}).get(contract)

    def select(self, ticker, day, rule, expiry, strike):
        candidates = [
            (contract, quote) for contract, quote in self.by_day.get((ticker, day), {}).items()
            if contract.kind == rule.option_kind
            and (contract.expiry - day).days > rule.roll_days
            and abs((contract.expiry - expiry).days) <= 35
            and abs(contract.strike / strike - 1) <= .15
            and quote.bid > 0
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda pair: (
            abs((pair[0].expiry - expiry).days) / 35 + abs(pair[0].strike / strike - 1) / .15,
            (pair[1].ask - pair[1].bid) / (pair[1].ask + pair[1].bid), pair[0],
        ))[0]


@dataclass
class Book:
    rule: HedgeRule
    cash: float
    initial_margin: float
    # Notional the rule's bands, budgets and limits are expressed against: the note by default, a book's live notional.
    nominal: float | None = None
    shares: float = 0.
    positions: dict[Vanilla, int] = field(default_factory=dict)
    option_marks: dict[Vanilla, tuple[float, float]] = field(default_factory=dict)
    pending: Intent | None = None
    spot_cash: float = 0.
    option_cash: float = 0.
    option_value: float = 0.
    option_fees: float = 0.
    option_attribution: OptionAttribution = field(default_factory=OptionAttribution)
    option_spot_shares: float = 0.
    option_spot_cash: float = 0.
    option_spot_fees: float = 0.
    option_spot_dividend_due: dict = field(default_factory=lambda: defaultdict(float))
    note_cash: float = 0.
    funding: float = 0.
    ftp: float = 0.
    dividend_carry: float = 0.
    borrow: float = 0.
    fees: float = 0.
    turnover: float = 0.
    spot_orders: int = 0
    option_orders: int = 0
    reviewed: int = 0
    option_reviews: int = 0
    fills: int = 0
    rejected: int = 0
    skipped_signals: int = 0
    model_marks: int = 0
    limit_days: int = 0
    peak: float = 0.
    worst_day: float = 0.
    max_drawdown: float = 0.
    max_delta: float = 0.
    max_vega: float = 0.
    abs_vega_total: float = 0.
    vega_sessions: int = 0
    last_vega: float | None = None
    option_notional_limits: int = 0
    option_stress_limits: int = 0
    option_limit_breach_days: int = 0
    max_option_notional: float = 0.
    max_option_stress_loss: float = 0.
    vega_target_reviews: int = 0
    vega_target_stress_blocks: int = 0
    vega_target_unavailable: int = 0
    worst_fixing_pnl: float | None = None
    gap_days: int = 0
    actionable_gap_days: int = 0
    gap_spot_orders: int = 0
    prev_equity: float | None = None
    dividend_due: dict = field(default_factory=lambda: defaultdict(float))
    rows: list = field(default_factory=list)
    delta_review_deferred: bool = False
    vega_review_deferred: bool = False
    settled_on: date | None = None
    deferred_fixing_events: list = field(default_factory=list)

    def scale(self, request):
        return request.terms.nominal if self.nominal is None else self.nominal

    @property
    def combined_hedge(self):
        return bool(self.rule.delta_days and self.rule.vega_days)

    def fund(self, pricer, previous_day, day, last_spot, liabilities=(), *, borrow=True):
        elapsed = yearfrac(previous_day, day)
        if elapsed <= 0:
            return
        market, request = pricer.market, pricer.request
        interest = pricer.cash_interest(self.cash, previous_day, day)
        ftp = 0.
        if request.funding_convention == "ftp":
            ftp = ftp_interest(pricer, previous_day, elapsed, liabilities)
        borrowed = max(0., -self.shares) * last_spot * market.borrow_rate * elapsed if borrow else 0.
        self.funding += interest + ftp
        self.ftp += ftp
        self.borrow += borrowed
        self.cash += interest + ftp - borrowed

    def defer_review(self, day, index):
        closing = any((contract.expiry - day).days <= self.rule.roll_days for contract in self.positions)
        self.delta_review_deferred |= bool(self.rule.delta_days and index % self.rule.delta_days == 0)
        self.vega_review_deferred |= bool(self.rule.vega_days and (index % self.rule.vega_days == 0 or closing))

    def defer_execution(self, day):
        if self.pending is not None and self.pending.missed_execution_date is None:
            self.pending = replace(self.pending, missed_execution_date=day)

    def record_order(self, orders, day, intent, kind, amount, mid, execution, multiplier, fee, contract=None,
                     *, used_gap=False):
        gross = amount * multiplier * mid
        friction = amount * multiplier * (execution - mid) + fee
        self.cash -= gross + friction
        self.fees += friction
        self.turnover += abs(gross)
        if kind == "spot":
            self.shares += amount
            self.spot_cash -= gross
            self.spot_orders += 1
        else:
            self.option_cash -= gross
            self.option_fees += friction
            self.option_orders += 1
            self.option_attribution.record_trade(option_detail(contract), day.isoformat())
        orders.append({
            "date": day.isoformat(), "signal": intent.signal_date.isoformat(), "kind": kind,
            "quantity": amount, "mid": mid, "execution": execution, "cost": friction,
            "option": option_detail(contract),
        })
        if intent.contractual_date is not None:
            orders[-1]["contractual_date"] = intent.contractual_date.isoformat()
        if used_gap:
            self.gap_spot_orders += 1
            orders[-1]["gap_observation"] = intent.gap_fixing.isoformat()
        if kind == "spot" and intent.option_delta_review:
            orders[-1]["option_delta_review"] = True
        return friction


def ftp_interest(pricer, previous_day, elapsed, liabilities):
    return sum(amount * expm1(pricer.funding_spread(max(0., yearfrac(previous_day, payment))) * elapsed)
               for amount, payment in liabilities if amount > 0.)


def pending_liabilities(pricer, flows, nominal, day):
    return [(pricer.cashflow_pv(flow["cf"] * nominal, day, payment), payment)
            for flow in flows if (payment := date.fromisoformat(flow["payment_date"])) > day]


def pending_note_dv01(pricer, flows, nominal, day):
    return -.5 * sum(
        pricer.cashflow_pv(flow["cf"] * nominal, day, payment, rate_shift=RATE_BUMP)
        - pricer.cashflow_pv(flow["cf"] * nominal, day, payment, rate_shift=-RATE_BUMP)
        for flow in flows if (payment := date.fromisoformat(flow["payment_date"])) > day
    )


def next_execution_session(sessions, day):
    rank = bisect_right(sessions, day.isoformat())
    return date.fromisoformat(sessions[rank]) if rank < len(sessions) else date.max


def option_detail(vanilla):
    if not vanilla:
        return None
    return {"kind": vanilla.kind, "expiry": vanilla.expiry.isoformat(),
            "strike": vanilla.strike, "multiplier": vanilla.multiplier}


def option_execution(request, quote, theory, amount):
    if quote:
        mid = (quote.bid + quote.ask) / 2
        side = quote.ask if amount > 0 else quote.bid
    else:
        mid = theory
        side = mid * (1 + (1 if amount > 0 else -1) * request.costs.option_half_spread_pct / 100)
    slip = mid * request.costs.option_slippage_pct / 100
    return mid, side + slip if amount > 0 else max(0., side - slip)


def quoted_execution_issue(request, quote, amount):
    if quote is None:
        return "Cotation d’exécution manquante."
    if amount < 0 and option_execution(request, quote, 0., amount)[1] <= 0.:
        return "Vente impossible : prix acheteur non positif après slippage."
    return None


def option_trade_risk(mark, amount, multiplier, spot, mid):
    return {
        "spot": spot, "mid": mid, "model_price": mark["price"],
        "delta_units": mark["delta"] * amount * multiplier,
        "vega": mark["vega"] * amount * multiplier,
    }


def execute(book, ticker, day, spot, pricer, quotes, orders, *, detail=False, guard=None):
    intent, book.pending = book.pending, None
    if intent is None:
        return False
    request = pricer.request
    order_start = len(orders)
    trades = []
    option_rejected = False
    if intent.option_targets is not None:
        targets = intent.option_targets
        rejection = "Échéance atteinte." if any(contract.expiry <= day for contract in targets) else None
        if guard and not rejection:
            targets = guard.limit(book, targets)
            if targets != intent.option_targets and book.combined_hedge and intent.note_delta_at_signal is not None:
                option_delta = portfolio_greek(targets, intent.option_risks_at_signal, "delta")
                contractual = spot_target(book, intent.signal_spot, intent.note_delta_at_signal, option_delta, request)
                gapped = (spot_target(book, intent.signal_spot, intent.gapped_delta_at_signal, option_delta, request)
                          if intent.gapped_delta_at_signal is not None else contractual)
                lot = request.costs.spot_lot
                intent = replace(intent, spot_size=gapped, contractual_spot_size=contractual,
                                 option_spot_size=round(-option_delta / lot) * lot)
        trades = [
            (contract, targets.get(contract, 0) - book.positions.get(contract, 0))
            for contract in book.positions.keys() | targets.keys()
            if targets.get(contract, 0) != book.positions.get(contract, 0)
        ]
        trades.sort(key=lambda trade: (trade[0] not in book.positions, trade[0]))
        quoted = request.option_execution == "quotes"
        if quoted and rejection is None:
            for contract, amount in trades:
                rejection = quoted_execution_issue(request, quotes.get(ticker, day, contract), amount)
                if rejection:
                    break
        option_rejected = rejection is not None
        if option_rejected:
            book.rejected += 1
            orders.append({"kind": "rejected", "date": day.isoformat(),
                           "signal": intent.signal_date.isoformat(),
                           "reason": rejection})
        else:
            fills = []
            for contract, amount in trades:
                quote = quotes.get(ticker, day, contract) if quoted else None
                mark = (pricer.vanilla(contract, ticker, day, spot, {"delta", "vega"} if detail else set())
                        if detail or not quote else None)
                mid, fill = option_execution(request, quote, mark["price"] if mark else 0., amount)
                fills.append((contract, amount, mid, fill, mark))
            for contract, amount, mid, fill, mark in fills:
                book.record_order(orders, day, intent, "option", amount, mid, fill,
                                  contract.multiplier, request.costs.order_fee, contract)
                if detail:
                    orders[-1]["risk_at_execution"] = option_trade_risk(mark, amount, contract.multiplier, spot, mid)
                    signal_mark = intent.option_risks_at_signal.get(contract)
                    if signal_mark is not None and intent.signal_spot is not None:
                        signal_quote = quotes.get(ticker, intent.signal_date, contract) if quoted else None
                        signal_mid = (signal_quote.bid + signal_quote.ask) / 2 if signal_quote else signal_mark["price"]
                        orders[-1]["risk_at_signal"] = option_trade_risk(
                            signal_mark, amount, contract.multiplier, intent.signal_spot, signal_mid)
            book.positions = targets.copy()
    used_gap = intent.gap_fixing is not None and day < intent.gap_fixing
    contractual_target = intent.contractual_spot_if_rejected if option_rejected else intent.contractual_spot_size
    target = intent.spot_if_rejected if option_rejected else intent.spot_size
    if intent.gap_fixing is not None and not used_gap:
        target = contractual_target
    if intent.contractual_spot_jump:
        lot = request.costs.spot_lot
        target = book.shares if target is None else target
        target = round((target + intent.contractual_spot_jump) / lot) * lot
        if used_gap:
            baseline = book.shares if contractual_target is None else contractual_target
            contractual_target = round((baseline + intent.contractual_spot_jump) / lot) * lot
    if target is not None:
        amount = target - book.shares
        spot_fee = 0.
        if abs(amount) > 1e-8:
            fill = spot * (1 + (1 if amount > 0 else -1) * request.costs.spot_half_spread_bp / 10000)
            spot_fee = book.record_order(orders, day, intent, "spot", amount, spot, fill, 1, request.costs.order_fee,
                                         used_gap=used_gap and target != contractual_target)
            if detail and intent.signal_spot is not None:
                orders[-1]["signal_spot"] = intent.signal_spot
        if book.combined_hedge:
            # The option sleeve is an internal transfer at mid. Charge it only for its share of the net execution.
            option_spot = intent.option_spot_if_rejected if option_rejected else intent.option_spot_size
            transfer = option_spot - book.option_spot_shares
            book.option_spot_cash -= transfer * spot
            book.option_spot_shares = option_spot
            if spot_fee:
                book.option_spot_fees += spot_fee * min(1., max(0., transfer / amount))
    if any(order["kind"] in {"spot", "option"} for order in orders[order_start:]):
        book.fills += 1
    if intent.missed_execution_date is not None:
        for order in orders[order_start:]:
            order["missed_execution_date"] = intent.missed_execution_date.isoformat()
    return bool(trades or option_rejected)


def portfolio_greek(positions, risks, greek):
    return sum(quantity * contract.multiplier * risks[contract].get(greek, 0.)
               for contract, quantity in positions.items())


def equivalent_option_notional(positions, spot):
    return spot * sum(abs(quantity) * contract.multiplier for contract, quantity in positions.items())


class OptionGuard:
    """Size the option sleeve against gross equivalent spot and scenario loss."""

    def __init__(self, pricer, ticker, day, spot, rule, nominal=None):
        self.pricer, self.ticker, self.day, self.spot = pricer, ticker, day, spot
        self.rule = rule
        nominal = pricer.request.terms.nominal if nominal is None else nominal
        self.notional_limit = nominal * rule.option_notional_limit
        self.stress_limit = nominal * rule.option_stress.loss_limit if rule.option_stress else 0.
        self.scenarios = {}

    def scenario_moves(self, contract):
        if contract not in self.scenarios:
            stress = self.rule.option_stress
            mark = self.pricer.vanilla(contract, self.ticker, self.day, self.spot,
                                       {"delta"} if self.rule.delta_days else ())
            moves = []
            for spot_move in (-stress.spot_move, stress.spot_move):
                shocked_spot = self.spot * (1. + spot_move)
                spot_pnl = -mark.get("delta", 0.) * (shocked_spot - self.spot)
                for vol_move in (-stress.vol_move, stress.vol_move):
                    shocked = self.pricer.vanilla(contract, self.ticker, self.day, shocked_spot, volatility_shift=vol_move)
                    moves.append(contract.multiplier * (shocked["price"] - mark["price"] + spot_pnl))
            if not all(map(isfinite, moves)):
                raise ValueError(f"Choc spot-vol non valorisable pour {self.ticker} le {self.day}.")
            self.scenarios[contract] = moves
        return self.scenarios[contract]

    def measure(self, positions):
        notional = equivalent_option_notional(positions, self.spot)
        loss = None
        if self.stress_limit:
            moves = [0.] * 4
            for contract, quantity in positions.items():
                for i, move in enumerate(self.scenario_moves(contract)):
                    moves[i] += quantity * move
            loss = max(0., -min(moves))
        return notional, loss

    def breach(self, notional, loss):
        return (bool(self.notional_limit and notional > self.notional_limit + 1e-8),
                bool(self.stress_limit and loss > self.stress_limit + 1e-8))

    def limit(self, book, positions):
        notional, loss = self.measure(positions)
        notional_breach, stress_breach = self.breach(notional, loss)
        book.option_notional_limits += notional_breach
        book.option_stress_limits += stress_breach
        while notional_breach or stress_breach:
            scale = min(self.notional_limit / notional if notional_breach else 1.,
                        self.stress_limit / loss if stress_breach else 1.)
            positions = {contract: lots for contract, quantity in positions.items()
                         if (lots := int(quantity * scale))}
            notional, loss = self.measure(positions)
            notional_breach, stress_breach = self.breach(notional, loss)
        return positions


def spot_target(book, spot, note_delta, option_delta, request):
    residual = note_delta + option_delta + book.shares
    if abs(residual * spot * .01) <= book.scale(request) * book.rule.delta_band_bp / 10000:
        return None
    lot = request.costs.spot_lot
    return round(-(note_delta + option_delta) / lot) * lot


def forward_targets(positions, risks, contract, vega, limit, tolerance, can_close):
    """Keep live series unless a vega adjustment needs room in the gross limit."""
    per_lot = risks[contract]["vega"] * contract.multiplier
    residual = vega + portfolio_greek(positions, risks, "vega")
    if abs(residual) <= tolerance or not isfinite(per_lot) or per_lot <= 1e-5:
        return positions, False

    original = positions.copy()
    raw_target = positions.get(contract, 0) - residual / per_lot
    room = limit - sum(abs(size) for held, size in positions.items() if held != contract)
    if abs(round(raw_target)) <= room:
        positions[contract] = round(raw_target)
        return positions, False

    direction = 1 if raw_target > 0 else -1
    # Closing one lot of an old series changes both the capacity and the vega target.
    releasable = []
    for held, size in positions.items():
        if held != contract and can_close(held):
            ratio = direction * (1 if size > 0 else -1) * risks[held]["vega"] * held.multiplier / per_lot
            if ratio < 1:
                releasable.append((ratio, held, size))
    for ratio, held, size in sorted(releasable):
        if abs(round(raw_target)) <= room or direction * raw_target <= 0:
            break
        excess = abs(raw_target) - room - .5
        release = min(abs(size), max(1, ceil(excess / (1 - ratio))))
        projected = direction * raw_target + ratio * release
        if release < abs(size) and round(projected) > room + release:
            release += 1
        positions[held] -= release * (1 if size > 0 else -1)
        room += release
        raw_target += direction * ratio * release

    target = round(raw_target)
    positions[contract] = max(-room, min(room, target))
    new_residual = vega + portfolio_greek(positions, risks, "vega")
    if abs(new_residual) >= abs(residual):
        return original, abs(target) > room
    return positions, abs(target) > room


def estimated_hedge_cost(book, ticker, day, spot, delta, targets, risks, request, quotes):
    costs = request.costs
    estimated = 0.
    for contract in book.positions.keys() | targets.keys():
        quantity = targets.get(contract, 0) - book.positions.get(contract, 0)
        if quantity:
            quote = quotes.get(ticker, day, contract) if request.option_execution == "quotes" else None
            if request.option_execution == "quotes" and quoted_execution_issue(request, quote, quantity):
                return float("inf")
            mid, execution = option_execution(request, quote, risks[contract]["price"], quantity)
            estimated += quantity * contract.multiplier * (execution - mid) + costs.order_fee
    if book.rule.delta_days:
        target = spot_target(book, spot, delta, portfolio_greek(targets, risks, "delta"), request)
        if target is not None and abs(target - book.shares) > 1e-8:
            estimated += abs(target - book.shares) * spot * costs.spot_half_spread_bp / 10000 + costs.order_fee
    return estimated


def option_targets(book, ticker, day, spot, delta, vega, risks, pricer, quotes, venue, closing):
    rule, request = book.rule, pricer.request
    limit = request.costs.max_option_contracts
    tolerance = book.scale(request) * rule.vega_band_bp / 10000
    if not closing and abs(vega + portfolio_greek(book.positions, risks, "vega")) <= tolerance:
        return None

    positions = {contract: size for contract, size in book.positions.items() if contract not in closing}
    held_vega = portfolio_greek(positions, risks, "vega")
    wanted = -vega
    if rule.vega_target and not closing and held_vega and 0 <= wanted / held_vega < 1:
        # A lower target can buy back held lots without building a second, offsetting position.
        if request.option_execution == "synthetic" or all(quotes.get(ticker, day, held) for held in positions):
            reduced = {held: lots for held, size in positions.items() if (lots := round(size * wanted / held_vega))}
            if reduced != positions:
                return reduced
    fixed = rule.option_strike_mode == "fixed"
    if fixed and positions:
        contract = next(iter(positions))
    else:
        # A strike change keeps the current expiry until its calendar roll.
        expiry = max((held.expiry for held in positions), default=None)
        if expiry is None:
            expiry = adjust(day + relativedelta(months=rule.option_months), venue, BusinessDayConvention.FOLLOWING)
        strike = round(pricer.forward(ticker, day, spot, yearfrac(day, expiry)) * rule.option_moneyness, 4)
        contract = (quotes.select(ticker, day, rule, expiry, strike) if request.option_execution == "quotes"
                    else Vanilla(expiry, strike, rule.option_kind, request.costs.synthetic_option_multiplier))
    if contract is None:
        book.skipped_signals += 1
    else:
        if contract not in risks:
            risks[contract] = pricer.vanilla(contract, ticker, day, spot, {"delta", "vega"})
        if fixed:
            per_lot = risks[contract]["vega"] * contract.multiplier
            if abs(per_lot) > 1e-5:
                lots = round(-vega / per_lot)
                book.limit_days += abs(lots) > limit
                return {contract: max(-limit, min(limit, lots))} if lots else {}
        else:
            def can_close(held):
                return request.option_execution == "synthetic" or quotes.get(ticker, day, held) is not None

            holding = positions.copy()
            positions, capped = forward_targets(positions, risks, contract, vega, limit, tolerance, can_close)
            remaining = {held: size for held, size in holding.items() if held == contract or not can_close(held)}
            if remaining != holding:
                replacement, replacement_capped = forward_targets(remaining, risks, contract, vega, limit, tolerance, can_close)
                band = max(tolerance, .5 * abs(risks[contract]["vega"] * contract.multiplier))

                def rank(targets):
                    residual = abs(vega + portfolio_greek(targets, risks, "vega"))
                    cost = estimated_hedge_cost(book, ticker, day, spot, delta, targets, risks, request, quotes)
                    return max(0., residual - band), cost

                if rank(replacement) < rank(positions):
                    positions, capped = replacement, replacement_capped
            book.limit_days += capped
    targets = {contract: size for contract, size in positions.items() if size}
    return targets if targets != book.positions else None


def signal(book, ticker, day, spot, index, active, exposure, option_risks, pricer, quotes, venue, *,
           gap_mark=None, gap_fixing=None, option_delta_review=False, journal=None, guard=None,
           short_observation=None, portfolio_shock=None, next_trade=None):
    rule, request = book.rule, pricer.request
    previous_delta = portfolio_greek(book.positions, option_risks, "delta")
    lot = request.costs.spot_lot
    option_spot_previous = round(-previous_delta / lot) * lot
    if not active:
        if book.shares or book.positions or book.option_spot_shares:
            rejected_spot = option_spot_previous if request.review_delta_after_option and book.combined_hedge else 0.
            book.pending = Intent(day, 0., rejected_spot, option_targets={} if book.positions else None,
                                  option_spot_if_rejected=rejected_spot, option_delta_review=option_delta_review,
                                  signal_spot=spot if journal is not None else None,
                                  option_risks_at_signal=option_risks.copy() if journal is not None else {})
        return
    closing = {contract for contract in book.positions if (contract.expiry - day).days <= rule.roll_days}
    option_due = rule.vega_days and (index % rule.vega_days == 0 or closing or book.vega_review_deferred)
    delta_due = rule.delta_days and (index % rule.delta_days == 0 or option_delta_review or book.delta_review_deferred)
    if journal is not None and (book.delta_review_deferred or book.vega_review_deferred):
        journal["deferred_review"] = {"delta": book.delta_review_deferred, "vega": book.vega_review_deferred}
    book.delta_review_deferred = book.vega_review_deferred = False
    if gap_fixing is not None and next_trade is None:
        next_trade = add_business_days(day, 1, venue)
    forced_reduction = guard and any(guard.breach(*guard.measure(book.positions)))
    if not (option_due or delta_due or forced_reduction):
        return
    book.reviewed += 1
    book.option_reviews += bool(option_due)
    nominal = book.scale(request)
    delta = exposure.get("delta", 0.) * -nominal
    vega = exposure.get("vega", 0.) * -nominal
    decision = (signed_vega_target(rule.vega_target, vega, nominal, short_observation)
                if option_due and rule.vega_target else None)
    sizing_vega = vega - decision["target_vega"] if decision else vega
    targets = (option_targets(book, ticker, day, spot, delta, sizing_vega, option_risks, pricer, quotes, venue, closing)
               if option_due else None)
    if guard and (targets is not None or forced_reduction):
        targets = guard.limit(book, book.positions if targets is None else targets)
        if targets == book.positions or (not forced_reduction and not closing
                and abs(sizing_vega + portfolio_greek(targets, option_risks, "vega"))
                >= abs(sizing_vega + portfolio_greek(book.positions, option_risks, "vega"))):
            targets = None
    if decision and portfolio_shock:
        book.vega_target_reviews += 1
        book.vega_target_unavailable += decision["regime"] == "unavailable"
        stress_delta = delta
        if gap_fixing is not None and next_trade < gap_fixing:
            stress_delta = gap_mark["gapped_delta"] / (spot * .01)

        def loss(positions):
            option_delta = portfolio_greek(positions, option_risks, "delta")
            shares = spot_target(book, spot, stress_delta, option_delta, request) if rule.delta_days else None
            return portfolio_shock.loss(positions, book.shares if shares is None else shares)

        before_loss = loss(book.positions)
        candidate_loss = loss(targets) if targets is not None else before_loss
        budget = rule.vega_target.portfolio_loss_limit * nominal
        blocked = targets is not None and budget and candidate_loss > budget and candidate_loss >= before_loss
        if blocked:
            book.vega_target_stress_blocks += 1
            required = {held: size for held, size in book.positions.items() if held not in closing}
            if forced_reduction:
                required = guard.limit(book, required)
            targets = required if required != book.positions else None
        if journal is not None:
            chosen = book.positions if targets is None else targets
            journal["vega_decision"] = {**decision, "vega_before": vega + portfolio_greek(book.positions, option_risks, "vega"),
                                         "vega_planned": vega + portfolio_greek(chosen, option_risks, "vega"),
                                         "stress_before": before_loss, "stress_candidate": candidate_loss,
                                         "stress_planned": loss(chosen) if blocked else candidate_loss,
                                         "stress_blocked": bool(blocked)}
    next_delta = previous_delta if targets is None else portfolio_greek(targets, option_risks, "delta")

    should_delta = rule.delta_days and (delta_due or targets is not None)
    contractual_target = spot_target(book, spot, delta, next_delta, request) if should_delta else None
    contractual_rejected = spot_target(book, spot, delta, previous_delta, request) if should_delta else None
    use_gap = bool(should_delta and gap_fixing is not None and next_trade < gap_fixing)
    target, rejected_target = contractual_target, contractual_rejected
    gap_delta = None
    if use_gap:
        gap_delta = gap_mark["gapped_delta"] / (spot * .01)
        target = spot_target(book, spot, gap_delta, next_delta, request)
        rejected_target = spot_target(book, spot, gap_delta, previous_delta, request)
    if gap_mark is not None:
        gap_mark.update(used_for_delta=use_gap, target_units=target if should_delta else None)
    if targets is not None or target is not None or (use_gap and contractual_target is not None):
        save_option_risks = targets is not None and (journal is not None or guard is not None)
        book.pending = Intent(day, target, rejected_target, targets,
                              gap_fixing if use_gap else None, contractual_target, contractual_rejected,
                              option_spot_size=round(-next_delta / lot) * lot,
                              option_spot_if_rejected=option_spot_previous, option_delta_review=option_delta_review,
                              signal_spot=spot if journal is not None or save_option_risks else None,
                              option_risks_at_signal=option_risks.copy() if save_option_risks else {},
                              note_delta_at_signal=delta if save_option_risks else None, gapped_delta_at_signal=gap_delta)
        if journal is not None:
            target_positions = book.positions if targets is None else targets
            target_shares = book.shares if target is None else target
            journal["hedge_target"] = {
                "shares": target_shares,
                "delta_units": delta + next_delta + target_shares,
                "vega": vega + portfolio_greek(target_positions, option_risks, "vega"),
            }


def fixing_stresses(issuance, ticker, day, spot, history, exposure, books, pricer):
    terms = issuance.product.market["user_params"]
    initial = issuance.product.strike_levels[ticker]
    deal_terms = pricer.request.terms
    nominal = deal_terms.nominal
    if deal_terms.is_european_option:
        barriers = {"strike": deal_terms.option_strike} if day == issuance.maturity else {}
    else:
        barriers = {name: level for name, level in deal_terms.barrier_levels.items()
                    if name != "protection" or day == issuance.maturity}

    def product_mark(mark, fixing):
        proceeds = sum(flow["cf"] for flow in mark["flows"] if flow["date"] == day.isoformat()) * nominal
        pending = sum(pricer.cashflow_pv(flow["cf"] * nominal, day, date.fromisoformat(flow["payment_date"]))
                      for flow in mark["flows"] if date.fromisoformat(flow["payment_date"]) >= day)
        recall = terms.get("M_AC_BAR")
        outcome = "recalled" if recall is not None and fixing / initial >= recall else (
            "matured" if day == issuance.maturity else "continues")
        return {"spot": fixing, "product": -mark["price"] * nominal - pending,
                "client_flow": proceeds, "outcome": outcome}

    def option_mark(book, fixing):
        return sum(pricer.vanilla(contract, ticker, day, fixing)["price"] * size * contract.multiplier
                   for contract, size in book.positions.items())

    def changes(book, reference_option, point):
        product = point["product"] - observed["product"]
        underlying = (point["spot"] - spot) * book.shares
        option = option_mark(book, point["spot"]) - reference_option
        return {"product": product, "spot": underlying, "option": option,
                "net": product + underlying + option}

    past_days, past_spots = history
    observed = product_mark(exposure, spot)
    reference_options = [option_mark(book, spot) for book in books]
    scenarios = []
    for barrier, level in barriers.items():
        distances = [abs(other - level) / 2 for other in barriers.values() if other != level]
        width = min([level * FIXING_STRESS_WIDTH, *distances])
        points = []
        for side in (-1, 1):
            fixing = initial * (level + side * width)
            mark = pricer.exotic(issuance, ticker, day, fixing, past_days, [*past_spots[:-1], fixing], set())
            points.append(product_mark(mark, fixing))
        below, above = points
        scenarios.append({
            "date": day.isoformat(), "barrier": barrier, "level": level, "threshold": initial * level,
            "observed": observed, "below": below, "above": above,
            "strategies": [{"name": book.rule.name, "below": changes(book, base, below),
                            "above": changes(book, base, above)} for book, base in zip(books, reference_options)],
        })
    return scenarios


def cash_dividend_schedule(request, tape, ticker, strike, end):
    """Detachments paid to a spot hedge; a synthetic index future receives the pricing yield instead."""
    imported = [EffectiveCashDividend(**item.model_dump(), source="imported") for item in request.cash_dividends
                if item.ticker.upper() == ticker and strike <= item.ex_date <= end]
    snapshot = tape.get("cash_dividends_yahoo", {}) if request.cash_dividend_source == "yahoo" else {}
    overridden = {item.ex_date.isoformat() for item in imported}
    automatic = [EffectiveCashDividend(**item, source="yahoo", payment_date=item["ex_date"], payment_date_estimated=True)
                 for item in snapshot.get("rows", []) if strike.isoformat() <= item["ex_date"] <= end.isoformat()
                 and item["ex_date"] not in overridden]
    return sorted([*imported, *automatic], key=lambda item: (item.ex_date, item.payment_date)), snapshot


def replay_issuance(request, tape, ticker, requested, pricer, rules, quotes, check_cancel, daily_progress, detail):
    dates, spots, venue = tape["days"], tape["spots"], tape["venue"]
    short_snapshot = tape.get("short_volatility", {})
    short_windows = {(rule.vega_target.window_sessions, rule.vega_target.trend_sessions) for rule in rules
                     if rule.vega_days and rule.vega_target and rule.vega_target.mode == "adaptive"}
    short_signals = short_volatility_signals(short_snapshot, short_windows)
    sessions = tape.get("spot_sessions", dates)
    session_start = bisect_left(sessions, requested.isoformat())
    if session_start == len(sessions) or sessions[session_start] > request.end_date.isoformat():
        raise ValueError(f"Aucune séance de {ticker} entre le {requested} et l’arrêté demandé.")
    strike = date.fromisoformat(sessions[session_start])
    start = bisect_left(dates, strike.isoformat())
    if start == len(dates) or dates[start] != strike.isoformat() or not (isfinite(spots[start]) and spots[start] > 0):
        raise ValueError(f"Clôture manquante ou invalide pour le strike de {ticker} le {strike} ({venue}).")
    issuance = issue(request, ticker, strike, spots[start], venue)
    end = request.end_date
    if request.mode == "launch":
        end = strike
    cash_dividends, dividend_snapshot = cash_dividend_schedule(request, tape, ticker, strike, end)
    synthetic = pricer.synthetic_future(ticker)
    ignored_dividends = []
    if synthetic:
        ignored_dividends, cash_dividends = cash_dividends, []
    stop = bisect_left(dates, (end + timedelta(days=1)).isoformat())
    expected = set(sessions[session_start:bisect_right(sessions, end.isoformat())])
    day_set = set(expected)
    if request.mode != "launch":
        day_set.add(end.isoformat())
    settlement_days = {
        (strike + timedelta(days=round(t * 365.25))).isoformat()
        for event in issuance.script.events for t in (event.payment_dates or [])
    }
    dividends_by_ex = defaultdict(list)
    for row in cash_dividends:
        dividends_by_ex[row.ex_date].append(row)
    dividend_days = {value.isoformat() for row in cash_dividends for value in (row.ex_date, row.payment_date)}
    for value in settlement_days | dividend_days:
        if strike.isoformat() <= value <= end.isoformat():
            day_set.add(value)
    available = {dates[i]: i for i in range(start, stop)
                 if dates[i] in expected and isfinite(spots[i]) and spots[i] > 0}
    previous_close_fills = {fill["date"]: fill for fill in tape.get("provider_gap_fills", [])}
    execution_sessions = sorted(available.keys() - previous_close_fills.keys())
    observed_sessions = set(execution_sessions)
    missing_observations = {day.isoformat() for day in issuance.observations if day <= end and day.isoformat() not in available}
    observations = set(issuance.observations)
    day_set.update(missing_observations)

    nominal = request.terms.nominal
    books, issue_facts, realized_flows = [], None, []
    active = True
    previous_day, previous_spot, position_index = strike, spots[start], start
    previous_note_price = 0.
    previous_liabilities = ()
    market_index = -1
    deferred_strike = deferred_close = None
    horizon = None
    horizon_days = request.search.validation_horizon_days if request.mode == "solve" else None
    cutoff = strike + timedelta(days=horizon_days) if horizon_days is not None else None
    if cutoff is not None and cutoff <= request.end_date:
        day_set.add(cutoff.isoformat())
    volatility_usage = defaultdict(int)
    stress_results = [] if detail and request.compute_fixing_stress and request.mode != "launch" else None
    explain_enabled = detail and request.compute_pnl_explain and request.mode != "launch"
    option_explain_enabled = request.compute_pnl_explain and (
        explain_enabled or request.mode == "backtest" and any(rule.vega_days for rule in rules)
    )
    require = set()
    if any(rule.delta_days for rule in rules):
        require.add("delta")
    if request.mode == "solve" or any(rule.vega_days for rule in rules):
        require.update(("delta", "vega"))
    if request.compute_dv01:
        require.add("dv01")
    if detail:
        require.update(("delta", "vega", "gamma"))
    if request.mode == "launch":
        require.clear()
    for day_text in sorted(day_set):
        check_cancel()
        day = date.fromisoformat(day_text)
        if cutoff is not None and cutoff <= request.end_date and horizon is None and books and day > cutoff:
            horizon = solver_snapshot(books, nominal, cutoff, previous_day, volatility_usage)
        market_session = day_text in available
        tradable = day_text in observed_sessions
        if day_text in missing_observations:
            if active:
                raise ValueError(f"Fixing manquant pour {ticker} le {day}.")
            if day_text not in expected and day_text not in settlement_days and day_text not in dividend_days:
                continue
        if day_text in expected and not market_session and (active or any(book.shares or book.positions for book in books)):
            raise ValueError(f"Clôture manquante ou invalide pour {ticker} le {day}, séance ouverte ({venue}).")
        previous_position_index = position_index
        if market_session:
            position_index = available[day_text]
            market_index += 1
        spot = spots[position_index]
        was_active, previous_flows = active, realized_flows
        at_fixing = was_active and day in observations
        history = dates[start:position_index + 1], spots[start:position_index + 1]
        if active:
            exposure = pricer.exotic(issuance, ticker, day, spot, *history, require)
            active = exposure["active"]
            realized_flows = exposure["flows"]
        else:
            exposure = {"price": 0., **dict.fromkeys(require, 0.)}
        volatility_level, vol_source, volatility_observation = None, None, None
        if active or any(contract.expiry > day for book in books for contract in book.positions):
            volatility_level, vol_source = pricer.volatility_input(ticker, day)
            volatility_observation = pricer.volatility_observation(ticker, day)
            if active:
                volatility_usage[vol_source] += 1

        period = ExplainPeriod(previous_day, day, previous_spot, spot) if (explain_enabled or option_explain_enabled) and issue_facts else None
        product_effects = MarketEffects()
        if period and explain_enabled:
            previous_history = dates[start:previous_position_index + 1], spots[start:previous_position_index + 1]
            product_effects = period.product(pricer, issuance, ticker, history, previous_history,
                                             previous_price=previous_note_price, price=exposure["price"],
                                             previous_flows=previous_flows, flows=realized_flows,
                                             was_active=was_active, at_fixing=at_fixing)

        if issue_facts is None:
            desk = exposure["price"]
            terms = request.terms
            price_client = terms.client_price
            if price_client is None:
                price_client = desk + terms.distribution_fee + terms.target_margin
            margin = (price_client - desk - terms.distribution_fee) * nominal
            issue_facts = {"desk_price": desk, "ic95": exposure["ic95"], "client_price": price_client,
                           "distribution": terms.distribution_fee * nominal, "margin": margin,
                           "spot": spot, "strike_date": strike.isoformat(), "value_date": strike.isoformat(),
                           "vol_source": vol_source, "volatility_level": volatility_level,
                           "volatility_observation": volatility_observation,
                           "maturity": issuance.maturity.isoformat(),
                           "payment_date": issuance.product.payment_date.isoformat(),
                           "observations": [d.isoformat() for d in issuance.observations],
                           "schedule": issuance.product.frozen_schedule,
                           "carry": {"rate_source": request.rates_source, "short_rate": pricer.short_rate(strike),
                                     "curve": pricer.rate_curve(strike),
                                     "dividend_yield": pricer.dividend_yield(ticker, strike),
                                     "dividend_source": pricer.dividend_source(ticker),
                                     "index_hedge": "synthetic_future" if synthetic else "spot"}}
            books = [Book(rule, (price_client - terms.distribution_fee) * nominal, margin, nominal=nominal, peak=margin)
                     for rule in rules]
            if request.mode == "launch":
                break

        if at_fixing and stress_results is not None:
            stress_results.extend(fixing_stresses(issuance, ticker, day, spot, history, exposure, books, pricer))

        amount_due = -sum(flow["cf"] * nominal for flow in realized_flows
                          if previous_day.isoformat() < flow["payment_date"] <= day_text)
        liabilities = pending_liabilities(pricer, realized_flows, nominal, day)
        pending_note = -sum(amount for amount, _ in liabilities)
        debt_dv01 = pending_note_dv01(pricer, realized_flows, nominal, day) if request.compute_dv01 else 0.
        note_value = -exposure["price"] * nominal
        gap_risks = {}
        portfolio_shocks = {}
        if request.fixing_execution and market_session and not tradable and day == strike:
            deferred_strike = day
        if was_active and not active and not tradable:
            deferred_close = day
        opening = request.fixing_execution and tradable and active and (day == strike or deferred_strike is not None)
        closing = request.fixing_execution and tradable and not active and (was_active or deferred_close is not None)
        next_trade = next_execution_session(execution_sessions, day)
        for book in books:
            if book.settled_on:
                continue
            rule = book.rule
            guard = (OptionGuard(pricer, ticker, day, spot, rule)
                     if rule.vega_days and (rule.option_notional_limit or rule.option_stress) else None)
            orders = []
            fees_before, funding_before = book.fees, book.funding - book.borrow
            spot_pnl = book.shares * (spot - previous_spot)
            dividend_accrued = 0.
            book.fund(pricer, previous_day, day, previous_spot, previous_liabilities, borrow=not synthetic)
            if synthetic and day > previous_day:
                # The future's basis pays the pricing yield continuously; realized detachments are not the desk's risk.
                accrual = pricer.dividend_yield(ticker, previous_day) * previous_spot * yearfrac(previous_day, day)
                book.cash += book.shares * accrual
                book.spot_cash += book.shares * accrual
                book.dividend_carry += book.shares * accrual
                dividend_accrued += book.shares * accrual
                if book.combined_hedge:
                    book.option_spot_cash += book.option_spot_shares * accrual
            for dividend in dividends_by_ex.get(day, ()):
                accrued = book.shares * dividend.amount
                book.dividend_due[dividend.payment_date] += accrued
                dividend_accrued += accrued
                if book.combined_hedge:
                    book.option_spot_dividend_due[dividend.payment_date] += book.option_spot_shares * dividend.amount
            dividend_payment = sum(value for due, value in book.dividend_due.items() if due <= day)
            book.dividend_due = defaultdict(float, {due: value for due, value in book.dividend_due.items() if due > day})
            book.cash += dividend_payment + amount_due
            book.spot_cash += dividend_payment
            book.note_cash += amount_due
            for due in tuple(book.option_spot_dividend_due):
                if due <= day:
                    book.option_spot_cash += book.option_spot_dividend_due.pop(due)
            option_event = False
            option_effects = MarketEffects()
            quoted = request.option_execution == "quotes"
            for contract, quantity in tuple(book.positions.items()):
                units = quantity * contract.multiplier
                expiry_spot = None
                if contract.expiry <= day:
                    fixing = contract.expiry.isoformat()
                    if fixing not in available:
                        raise ValueError(f"Fixing d’échéance option manquant pour {ticker} le {contract.expiry}.")
                    expiry_spot = spots[available[fixing]]
                if period and option_explain_enabled:
                    previous_value, previous_delta = book.option_marks[contract]
                    quote = quotes.get(ticker, day, contract) if quoted else None
                    effects = period.option(pricer, ticker, contract, units, previous_value, quote, expiry_spot)
                    end_spot = spot if expiry_spot is None else expiry_spot
                    book.option_attribution.add(effects, previous_delta * (end_spot - previous_spot))
                    option_effects += effects
                if expiry_spot is not None:
                    settlement = units * pricer.vanilla(contract, ticker, contract.expiry, expiry_spot)["price"]
                    book.cash += settlement
                    book.option_cash += settlement
                    orders.append({"kind": "expiry", "date": day_text, "cash": settlement,
                                   "option": option_detail(contract),
                                   "close_source": "previous_close" if fixing in previous_close_fills else "observed"})
                    del book.positions[contract]
                    option_event = True
            superseded = closing and book.pending is not None and book.pending.contractual_date is None
            if closing:
                book.pending = None
            if tradable and not closing:
                option_event = execute(book, ticker, day, spot, pricer, quotes, orders, detail=detail, guard=guard) or option_event
            option_delta_review = request.review_delta_after_option and book.combined_hedge and option_event

            def mark_options(count_model_marks=True):
                value, risks, positions = 0., {}, []
                book.option_marks.clear()
                for contract, quantity in book.positions.items():
                    risk = pricer.vanilla(contract, ticker, day, spot, require)
                    risks[contract] = risk
                    quote = quotes.get(ticker, day, contract) if quoted else None
                    if quoted and not quote and count_model_marks:
                        book.model_marks += 1
                    units = quantity * contract.multiplier
                    mid = (quote.bid + quote.ask) / 2 if quote else risk["price"]
                    value += mid * units
                    book.option_marks[contract] = mid * units, risk.get("delta", 0.) * units
                    if detail:
                        positions.append({
                            **option_detail(contract), "quantity": quantity, "value": mid * units,
                            "implied_vol": risk.get("implied_vol"), "mark_source": "quote" if quote else "model",
                            "unit_price": mid, "model_price": risk["price"],
                            "delta_per_unit": risk.get("delta"), "vega_per_unit": risk.get("vega"),
                            "delta_units": risk["delta"] * units if "delta" in risk else None,
                            "vega": risk["vega"] * units if "vega" in risk else None,
                        })
                book.option_value = value
                return risks, positions

            option_risks, option_positions = mark_options()
            gap_mark, gap_fixing = None, None
            if tradable and active and book.rule.barrier_gaps:
                detected_gaps = active_barrier_gaps(issuance, book.rule, day, spot, venue)
                if detected_gaps:
                    book.gap_days += 1
                    actionable_gaps = [gap for gap in detected_gaps if next_trade < gap[5]]
                    if actionable_gaps:
                        gap_fixing = min(gap[5] for gap in actionable_gaps)
                        book.actionable_gap_days += 1
                    gaps = actionable_gaps or detected_gaps
                    overrides = tuple((parameter, rank, shifted) for rank, parameter, _, _, shifted, _ in gaps)
                    if overrides not in gap_risks:
                        gap_risks[overrides] = pricer.exotic(issuance, ticker, day, spot, *history, {"delta"},
                                                           gap_levels=overrides)
                    gapped = gap_risks[overrides]
                    delta_factor = -nominal * spot * .01
                    gamma_factor = -.5 * nominal * (spot * .01) ** 2
                    gap_mark = {
                        "levels": [{"barrier": barrier, "contractual": level, "shifted": shifted,
                                    "observation": fixing.isoformat()} for _, _, barrier, level, shifted, fixing in gaps],
                        "contractual_delta": exposure["delta"] * delta_factor, "gapped_delta": gapped["delta"] * delta_factor,
                        "contractual_gamma": exposure["gamma"] * gamma_factor, "gapped_gamma": gapped["gamma"] * gamma_factor,
                        "actionable": bool(actionable_gaps), "used_for_delta": False, "target_units": None,
                    }
            journal = {} if detail else None
            if journal is not None and superseded:
                journal["superseded_order"] = True
            if not tradable and market_session and active:
                book.defer_review(day, market_index)
            if not tradable and market_session:
                book.defer_execution(day)
            if not tradable and was_active and not active:
                book.pending = None
            if tradable or (was_active and not active):
                if opening and rule.delta_days:
                    starting_delta = -exposure["delta"] * nominal
                    target = spot_target(book, spot, starting_delta, 0., request)
                    if target is not None:
                        book.pending = Intent(day, target, target, signal_spot=spot,
                                              contractual_date=deferred_strike or strike)
                        execute(book, ticker, day, spot, pricer, quotes, orders, detail=detail)
                observation, shock = None, None
                if active and rule.vega_days and rule.vega_target:
                    config = rule.vega_target
                    observation = short_signals.get((config.window_sessions, config.trend_sessions), {}).get(day_text)
                    shock_key = (config.spot_shock, config.vol_shock)
                    if shock_key not in portfolio_shocks:
                        portfolio_shocks[shock_key] = PortfolioShock(pricer, issuance, ticker, day, spot, history,
                                                                    exposure["price"], *shock_key)
                    shock = portfolio_shocks[shock_key]
                signal(book, ticker, day, spot, market_index, active, exposure, option_risks, pricer, quotes, venue,
                       gap_mark=gap_mark, gap_fixing=gap_fixing, option_delta_review=option_delta_review, journal=journal,
                       guard=guard, short_observation=observation, portfolio_shock=shock, next_trade=next_trade)
                if book.pending is not None and (closing or not tradable):
                    book.pending = replace(book.pending, contractual_date=deferred_close or day)
                if closing and book.pending is not None:
                    execute(book, ticker, day, spot, pricer, quotes, orders, detail=detail, guard=guard)
                    option_risks, option_positions = mark_options(count_model_marks=False)
                    if book.positions:
                        signal(book, ticker, day, spot, market_index, False, exposure, option_risks, pricer, quotes, venue)
            option_value = book.option_value
            delta_product_units = -exposure.get("delta", 0.) * nominal
            delta_options_units = portfolio_greek(book.positions, option_risks, "delta")
            delta = (delta_product_units + book.shares + delta_options_units) * spot * .01
            vega_product = -exposure.get("vega", 0.) * nominal
            vega_options = portfolio_greek(book.positions, option_risks, "vega")
            vega = vega_product + vega_options
            dv01 = debt_dv01 - exposure.get("dv01", 0.) * nominal + portfolio_greek(book.positions, option_risks, "dv01")
            share_value = book.shares * spot
            pending_div = sum(book.dividend_due.values())
            total = book.cash + note_value + pending_note + share_value + option_value + pending_div
            if book.prev_equity is not None:
                change = total - book.prev_equity
            else:
                # Only a hedge traded in the strike close moves the book off its initial margin that day.
                change = total - book.initial_margin if opening else 0.
            if at_fixing:
                book.worst_fixing_pnl = change if book.worst_fixing_pnl is None else min(book.worst_fixing_pnl, change)
            book.worst_day = min(book.worst_day, change)
            book.peak = max(book.peak, total)
            book.max_drawdown = max(book.max_drawdown, book.peak - total)
            book.max_delta = max(book.max_delta, abs(delta))
            book.max_vega = max(book.max_vega, abs(vega))
            if "vega" in require:
                book.last_vega = vega
                if tradable:
                    book.abs_vega_total += abs(vega)
                    book.vega_sessions += 1
            notional, stress_loss = guard.measure(book.positions) if guard else (equivalent_option_notional(book.positions, spot), None)
            book.max_option_notional = max(book.max_option_notional, notional)
            book.max_option_stress_loss = max(book.max_option_stress_loss, stress_loss or 0.)
            breach = guard is not None and any(guard.breach(notional, stress_loss))
            book.option_limit_breach_days += bool(tradable and breach)
            book.prev_equity = total
            if detail:
                pnl_explain = reconcile_pnl(change, product_effects, option_effects, spot_pnl,
                                            fees_before - book.fees, book.funding - book.borrow - funding_before,
                                            dividend_accrued) if explain_enabled else None
                gamma_move = .5 * (spot * .01) ** 2
                gamma_product = -exposure["gamma"] * nominal * gamma_move
                gamma_options = portfolio_greek(book.positions, option_risks, "gamma") * gamma_move
                single = option_positions[0] if len(option_positions) == 1 else {}
                journal.update({
                    "date": day_text, "market_session": market_session, "execution_session": tradable,
                    "close_source": ("observed" if tradable else
                                     "previous_close" if day_text in previous_close_fills else "last_observed"),
                    "spot": spot, "active": active,
                    "pnl": total, "change": change, "cash": book.cash, "note": note_value,
                    "pnl_explain": pnl_explain,
                    "pending_note": pending_note, "pending_dividend": pending_div, "shares": book.shares,
                    "spot_hedge": share_value, "option_hedge": option_value, "options": sum(book.positions.values()),
                    "option_positions": option_positions,
                    "option": option_detail(next(iter(book.positions))) if single else None,
                    "option_vol": single.get("implied_vol"), "option_mark_source": single.get("mark_source"),
                    "vol_source": vol_source, "volatility_level": volatility_level,
                    "volatility_observation": volatility_observation,
                    "delta": delta if "delta" in require else None, "gamma": exposure.get("gamma"),
                    "gamma_product": gamma_product, "gamma_options": gamma_options,
                    "gamma_net": gamma_product + gamma_options,
                    "delta_product_units": delta_product_units if "delta" in require else None,
                    "delta_options_units": delta_options_units if "delta" in require else None,
                    "option_delta_review": option_delta_review,
                    "vega": vega if "vega" in require else None, "dv01": dv01 if "dv01" in require else None,
                    "dv01_debt": debt_dv01 if "dv01" in require else None,
                    "vega_product": vega_product if "vega" in require else None,
                    "vega_options": vega_options if "vega" in require else None,
                    "option_notional": notional, "option_stress_loss": stress_loss, "option_limit_breach": breach,
                    "note_cash": amount_due, "dividend_cash": dividend_payment, "orders": orders,
                    "fixing": at_fixing, "barrier_gap": gap_mark,
                })
                book.rows.append(journal)
            if not active and not liabilities and not (book.shares or book.positions or book.dividend_due or book.pending):
                book.settled_on = day
        daily_progress()
        previous_day, previous_spot = day, spot
        previous_note_price = exposure["price"]
        previous_liabilities = liabilities + [(-note_value, issuance.product.payment_date)]
        if tradable:
            deferred_strike = deferred_close = None
        if all(book.settled_on for book in books):
            break
    settled = not active and all(book.settled_on for book in books)
    if cutoff is not None and cutoff <= request.end_date and horizon is None:
        horizon = solver_snapshot(books, nominal, cutoff, previous_day, volatility_usage)
    return {
        "id": f"{ticker}/{requested}", "ticker": ticker, "requested_launch": requested.isoformat(),
        "issue": issue_facts, "closed": settled, "end": previous_day.isoformat(),
        "spot_calendar": venue if "spot_sessions" in tape else None,
        # Sessions without a published close took the previous one (known provider gaps).
        "previous_close_fills": [fill for fill in tape.get("provider_gap_fills", [])
                                 if strike.isoformat() <= fill["date"] <= previous_day.isoformat()],
        "short_volatility_source": ({key: short_snapshot.get(key) for key in ("provider", "calendar", "error")}
                                    if short_windows else None),
        "lifecycle": realized_flows,
        "solver_horizon": horizon,
        "volatility_usage": dict(volatility_usage),
        **({"dividend_data": {
            "source": request.cash_dividend_source,
            "yield_source": pricer.dividend_source(ticker),
            "index_hedge": "synthetic_future" if synthetic else "spot",
            "ignored_rows": [item.model_dump(mode="json") for item in ignored_dividends if item.ex_date <= previous_day],
            "yahoo_error": dividend_snapshot.get("error", None if dividend_snapshot else "Série Yahoo indisponible.")
            if request.cash_dividend_source == "yahoo" else None,
            "yahoo_fetched_at": dividend_snapshot.get("fetched_at"),
            "rows": [item.model_dump(mode="json") for item in cash_dividends if item.ex_date <= previous_day],
        }} if request.mode != "launch" else {}),
        "fixing_stresses": stress_results,
        "strategies": [] if request.mode == "launch" else [
            {
                "name": book.rule.name, "pnl": book.prev_equity, "worst_day": book.worst_day,
                "end": (book.settled_on or previous_day).isoformat(), "closed": book.settled_on is not None,
                "worst_fixing_pnl": book.worst_fixing_pnl, "gap_days": book.gap_days, "gap_spot_orders": book.gap_spot_orders,
                "actionable_gap_days": book.actionable_gap_days,
                "drawdown": book.max_drawdown, "max_delta": book.max_delta, "max_vega": book.max_vega,
                "drawdown_bp": book.max_drawdown * 10000 / nominal,
                "day_loss_bp": -book.worst_day * 10000 / nominal,
                "max_delta_bp": book.max_delta * 10000 / nominal,
                "max_vega_bp": book.max_vega * 10000 / nominal,
                "vega_residual": book.last_vega,
                "mean_abs_vega": book.abs_vega_total / book.vega_sessions if book.vega_sessions else None,
                "max_option_notional": book.max_option_notional,
                "max_option_stress_loss": book.max_option_stress_loss if book.rule.vega_days and book.rule.option_stress else None,
                "option_notional_limits": book.option_notional_limits, "option_stress_limits": book.option_stress_limits,
                "option_limit_breach_days": book.option_limit_breach_days,
                "vega_target_reviews": book.vega_target_reviews,
                "vega_target_stress_blocks": book.vega_target_stress_blocks,
                "vega_target_unavailable": book.vega_target_unavailable,
                "cost": book.fees, "pnl_bp": book.prev_equity * 10000 / nominal,
                "cost_bp": book.fees * 10000 / nominal,
                "turnover": book.turnover, "spot_orders": book.spot_orders, "option_orders": book.option_orders,
                "reviewed": book.reviewed, "rebalances": book.fills, "rejected": book.rejected,
                "option_reviews": book.option_reviews,
                "model_marks": book.model_marks, "capped_orders": book.limit_days,
                "skipped_signals": book.skipped_signals,
                "funding": book.funding, "borrow": book.borrow, "funding_ftp": book.ftp,
                "dividend_carry": book.dividend_carry if synthetic else None,
                "option_attribution": book.option_attribution.summary(
                    book.option_value + book.option_cash, -book.option_fees,
                    complete=option_explain_enabled or book.option_orders == 0),
                "option_delta_pnl": {
                    "option": book.option_value + book.option_cash,
                    "spot": book.option_spot_shares * previous_spot + book.option_spot_cash + sum(book.option_spot_dividend_due.values()),
                    "cost": -book.option_fees - book.option_spot_fees,
                } if book.combined_hedge else None,
                "bridge": {"margin": book.initial_margin,
                           "note": note_value + pending_note + book.note_cash + issue_facts["desk_price"] * nominal,
                           "spot": book.shares * spot + book.spot_cash + sum(book.dividend_due.values()),
                           "option": book.option_value + book.option_cash,
                           "cost": -book.fees, "funding": book.funding - book.borrow},
                "rows": book.rows,
            } for book in books
        ],
    }
