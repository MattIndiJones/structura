"""Netted book: the campaign's issuances carried together, one hedge sleeve per underlying and rule.

The per-issuance replay stays the detailed view. Here every live issuance of an underlying adds its
delta and vega to one sleeve, which trades the net. Product marks come from the same pricer calls,
so a campaign that already priced its issuances reads them back from the cache.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from math import floor, inf, isfinite

from .hedge_backtest import (Book, Intent, OptionGuard, active_barrier_gaps, cash_dividend_schedule, execute,
                             ftp_interest, next_execution_session, option_detail, pending_liabilities,
                             pending_note_dv01, portfolio_greek, signal, spot_target)
from .hedge_pricing import issue, yearfrac
from .hedge_vega_target import PortfolioShock, short_volatility_signals

# Month-end full revaluation of the book: spot moves at unchanged vol, then vol moves at unchanged spot.
SCENARIOS = (("spot_-30", -.30, 0.), ("spot_-20", -.20, 0.), ("spot_-10", -.10, 0.), ("spot_+10", .10, 0.),
             ("vol_-5", 0., -.05), ("vol_+5", 0., .05), ("crash_spot_-20_vol_+5", -.20, .05),
             ("crash_spot_-20_term_vol", -.20, .05))
TERM_VOL_SHOCKS = {"crash_spot_-20_term_vol": {"short_tenor_years": 1., "short_vol": .10}}
# Residual contractual maturity of an issuance, in years.
VEGA_BUCKETS = ((1., "< 1 an"), (2., "1 à 2 ans"), (3., "2 à 3 ans"), (inf, "> 3 ans"))
VEGA_REPORT_SESSIONS = 5
VAR_LEVEL, ES_LEVEL = .99, .975
OPTION_MEASURES = frozenset({"delta", "vega", "gamma"})


def tail_risk(changes):
    """Historical one-day VaR at 99 % and expected shortfall at 97.5 % of the realized daily P&L, as losses."""
    if not changes:
        return {"var99": None, "es975": None, "observations": 0,
                "var99_tail_observations": 0, "es975_tail_observations": 0}
    ordered = sorted(changes)
    count = len(ordered)
    var_rank = min(count - 1, floor(count * (1 - VAR_LEVEL)))
    var = -ordered[var_rank]
    tail = ordered[:max(1, floor(count * (1 - ES_LEVEL)))]
    return {"var99": max(0., var), "es975": max(0., -sum(tail) / len(tail)), "observations": count,
            "var99_tail_observations": var_rank + 1, "es975_tail_observations": len(tail)}


def vega_bucket(years):
    return next(rank for rank, (limit, _) in enumerate(VEGA_BUCKETS) if years < limit)


@dataclass
class Line:
    case_id: str
    ticker: str
    issuance: object
    strike: date
    start: int
    nominal: float
    margin: float
    proceeds: float
    desk_price: float
    settlements: frozenset
    started: bool = False
    active: bool = True
    settled: bool = False
    end: date | None = None
    price: float = 0.
    delta: float = 0.
    previous_delta: float = 0.
    gamma: float = 0.
    vega: float = 0.
    vega_day: date | None = None
    flows: list = field(default_factory=list)
    note_value: float = 0.
    pending_note: float = 0.
    debt_liabilities: list = field(default_factory=list)
    dv01: float = 0.
    note_cash: float = 0.
    last_day: date | None = None


@dataclass
class Leg:
    ticker: str
    first: date
    dates: list
    spots: list
    venue: str
    available: dict
    expected: set
    execution_sessions: list
    previous_close_fills: set
    lines: list
    synthetic: bool
    dividends_by_ex: dict
    dividend_rows: int
    ignored_rows: int
    short_signals: dict
    opened: bool = False
    position: int = -1
    market_index: int = -1
    spot: float = 0.
    previous_spot: float = 0.

    def history(self, line):
        return self.dates[line.start:self.position + 1], self.spots[line.start:self.position + 1]

    def live(self):
        return [line for line in self.lines if line.started and line.active]


@dataclass
class RuleBook:
    rule: object
    sleeves: dict
    treasury: float = 0.
    funding: float = 0.
    ftp: float = 0.
    borrow: float = 0.
    margin: float = 0.
    equity: float = 0.
    peak: float = 0.
    drawdown: float = 0.
    worst_day: float = 0.
    max_delta: float = 0.
    max_vega: float = 0.
    changes: list = field(default_factory=list)
    market_change_pending: float = 0.
    risks: dict = field(default_factory=dict)
    rows: list = field(default_factory=list)
    settled_on: date | None = None
    bridge: dict = field(default_factory=dict)

    def fund(self, pricer, previous_day, day, legs, liabilities):
        """One treasury for the whole book: carry on net cash, FTP on each note, borrow on each short sleeve."""
        elapsed = yearfrac(previous_day, day)
        if elapsed <= 0:
            return
        market, request = pricer.market, pricer.request
        cash = self.treasury + sum(sleeve.cash for sleeve in self.sleeves.values())
        interest = pricer.cash_interest(cash, previous_day, day)
        ftp = 0.
        if request.funding_convention == "ftp":
            ftp = ftp_interest(pricer, previous_day, elapsed, liabilities)
        borrowed = sum(max(0., -sleeve.shares) * legs[ticker].previous_spot * market.borrow_rate * elapsed
                       for ticker, sleeve in self.sleeves.items() if not legs[ticker].synthetic)
        self.treasury += interest + ftp - borrowed
        self.funding += interest + ftp
        self.ftp += ftp
        self.borrow += borrowed


class BookShock(PortfolioShock):
    """Spot-vol corners of every live issuance of one underlying, for the adaptive vega target."""

    def __init__(self, pricer, leg, day, spot_shock, vol_shock):
        super().__init__(pricer, None, leg.ticker, day, leg.spot, None, None, spot_shock, vol_shock)
        self.leg = leg

    def _product_moves(self):
        moves = [0.] * len(self.corners)
        for line in self.leg.live():
            history = self.leg.history(line)
            for i, (spot, shift) in enumerate(self.corners):
                shocked = self.pricer.exotic(line.issuance, self.ticker, self.day, self.spot, *history, (),
                                             pricing_spot=spot, volatility_shift=shift)["price"]
                moves[i] += line.nominal * (line.price - shocked)
        return moves


def _mark_options(sleeve, pricer, quotes, ticker, day, spot, *, count_model_marks=True):
    quoted = pricer.request.option_execution == "quotes"
    value, risks = 0., {}
    measures = OPTION_MEASURES | {"dv01"} if pricer.request.compute_dv01 else OPTION_MEASURES
    sleeve.option_marks.clear()
    for contract, quantity in sleeve.positions.items():
        risk = pricer.vanilla(contract, ticker, day, spot, measures)
        risks[contract] = risk
        quote = quotes.get(ticker, day, contract) if quoted else None
        if quoted and not quote and count_model_marks:
            sleeve.model_marks += 1
        units = quantity * contract.multiplier
        mid = (quote.bid + quote.ask) / 2 if quote else risk["price"]
        value += mid * units
        sleeve.option_marks[contract] = mid * units, risk.get("delta", 0.) * units
    sleeve.option_value = value
    return risks


def _build_lines(request, tapes, cases):
    nominal, end = request.terms.nominal, request.end_date
    lines = []
    for case in cases:
        ticker, facts = case["ticker"], case["issue"]
        tape = tapes[ticker]
        strike = date.fromisoformat(facts["strike_date"])
        issuance = issue(request, ticker, strike, facts["spot"], tape["venue"])
        settlements = {(strike + timedelta(days=round(t * 365.25))).isoformat()
                       for event in issuance.script.events for t in (event.payment_dates or [])}
        lines.append(Line(
            case["id"], ticker, issuance, strike, bisect_left(tape["days"], strike.isoformat()), nominal,
            margin=facts["margin"], proceeds=(facts["client_price"] * nominal - facts["distribution"]),
            desk_price=facts["desk_price"],
            settlements=frozenset(day for day in settlements if strike.isoformat() <= day <= end.isoformat()),
        ))
    return sorted(lines, key=lambda line: (line.strike, line.ticker, line.case_id))


def _build_legs(request, tapes, lines, pricer, rules):
    end = request.end_date
    windows = {(rule.vega_target.window_sessions, rule.vega_target.trend_sessions) for rule in rules
               if rule.vega_days and rule.vega_target and rule.vega_target.mode == "adaptive"}
    legs = {}
    for ticker in sorted({line.ticker for line in lines}):
        tape = tapes[ticker]
        own = [line for line in lines if line.ticker == ticker]
        first = min(line.strike for line in own)
        dates, spots = tape["days"], tape["spots"]
        sessions = tape.get("spot_sessions", dates)
        expected = set(sessions[bisect_left(sessions, first.isoformat()):bisect_right(sessions, end.isoformat())])
        stop = bisect_left(dates, (end + timedelta(days=1)).isoformat())
        available = {dates[i]: i for i in range(bisect_left(dates, first.isoformat()), stop)
                     if dates[i] in expected and isfinite(spots[i]) and spots[i] > 0}
        filled = {item["date"] for item in tape.get("provider_gap_fills", [])}
        synthetic = pricer.synthetic_future(ticker)
        dividends, _ = cash_dividend_schedule(request, tape, ticker, first, end)
        by_ex = defaultdict(list)
        if not synthetic:
            for row in dividends:
                by_ex[row.ex_date].append(row)
        legs[ticker] = Leg(ticker, first, dates, spots, tape["venue"], available, expected,
                           sorted(available.keys() - filled), filled, own, synthetic, by_ex,
                           0 if synthetic else len(dividends), len(dividends) if synthetic else 0,
                           short_volatility_signals(tape.get("short_volatility", {}), windows))
    return legs


def _book_days(legs, lines, end):
    days = set()
    for leg in legs.values():
        days |= leg.expected
        days |= {value.isoformat() for rows in leg.dividends_by_ex.values() for row in rows
                 for value in (row.ex_date, row.payment_date) if value <= end}
    for line in lines:
        days |= line.settlements
    days.add(end.isoformat())
    ordered = sorted(days)
    observed = sorted({day for leg in legs.values() for day in leg.execution_sessions})
    month_ends = {day for day, following in zip(observed, [*observed[1:], None])
                  if following is None or following[:7] != day[:7]}
    return ordered, month_ends


def _sleeve_day(rb, sleeve, leg, day, previous_day, market_session, tradable, exposure, events, pricer, quotes, gap_cache, shocks):
    """One close of one sleeve: carry, dividends, expiries, yesterday's orders, contractual trades and the review."""
    rule, request, ticker = sleeve.rule, pricer.request, leg.ticker
    spot, previous_spot = leg.spot, leg.previous_spot
    orders = []
    if leg.synthetic and previous_day is not None and day > previous_day:
        # The future's basis pays the pricing yield continuously; realized detachments are not the desk's risk.
        accrual = pricer.dividend_yield(ticker, previous_day) * previous_spot * yearfrac(previous_day, day)
        sleeve.cash += sleeve.shares * accrual
        sleeve.spot_cash += sleeve.shares * accrual
        sleeve.dividend_carry += sleeve.shares * accrual
        if sleeve.combined_hedge:
            sleeve.option_spot_cash += sleeve.option_spot_shares * accrual
    for dividend in leg.dividends_by_ex.get(day, ()):
        sleeve.dividend_due[dividend.payment_date] += sleeve.shares * dividend.amount
        if sleeve.combined_hedge:
            sleeve.option_spot_dividend_due[dividend.payment_date] += sleeve.option_spot_shares * dividend.amount
    payment = sum(value for due, value in sleeve.dividend_due.items() if due <= day)
    sleeve.dividend_due = defaultdict(float, {due: value for due, value in sleeve.dividend_due.items() if due > day})
    sleeve.cash += payment
    sleeve.spot_cash += payment
    for due in tuple(sleeve.option_spot_dividend_due):
        if due <= day:
            sleeve.option_spot_cash += sleeve.option_spot_dividend_due.pop(due)

    option_event = False
    for contract, quantity in tuple(sleeve.positions.items()):
        if contract.expiry <= day:
            fixing = contract.expiry.isoformat()
            if fixing not in leg.available:
                raise ValueError(f"Fixing d’échéance option manquant pour {ticker} le {contract.expiry}.")
            expiry_spot = leg.spots[leg.available[fixing]]
            settlement = quantity * contract.multiplier * pricer.vanilla(contract, ticker, contract.expiry, expiry_spot)["price"]
            sleeve.cash += settlement
            sleeve.option_cash += settlement
            orders.append({"kind": "expiry", "date": day.isoformat(), "cash": settlement,
                           "option": option_detail(contract),
                           "close_source": "previous_close" if fixing in leg.previous_close_fills else "observed"})
            del sleeve.positions[contract]
            option_event = True

    previous_nominal = sleeve.nominal
    live_nominal = sleeve.nominal = exposure["nominal"]
    guard = (OptionGuard(pricer, ticker, day, spot, rule, nominal=live_nominal)
             if rule.vega_days and (rule.option_notional_limit or rule.option_stress) else None)
    started, ended = events.get("new", ()), events.get("ended", ())
    fixing_events = [(day, line.delta * line.nominal, True) for line in started]
    fixing_events += [(day, -line.previous_delta * line.nominal, False) for line in ended]
    # A contractual operation may coincide with a normal T+1 intent, even after a missing observed close.
    if request.fixing_execution and not tradable:
        sleeve.deferred_fixing_events.extend(fixing_events)
    if tradable:
        fixing_events = sleeve.deferred_fixing_events + fixing_events
        sleeve.deferred_fixing_events.clear()
    closing = request.fixing_execution and not live_nominal and any(not opened for _, _, opened in fixing_events)
    if closing:
        if sleeve.pending is not None and sleeve.pending.contractual_date is None:
            orders.append({"kind": "superseded", "date": day.isoformat(), "signal": sleeve.pending.signal_date.isoformat()})
        sleeve.pending = None
    if tradable and not closing:
        if request.fixing_execution and rule.delta_days and fixing_events:
            lot = request.costs.spot_lot
            jump = sum(units for _, units, _ in fixing_events)
            fixing_day = min(event_day for event_day, _, _ in fixing_events)
            first_observed = leg.execution_sessions and day.isoformat() == leg.execution_sessions[0]
            if (not previous_nominal or first_observed) and sleeve.pending is None:
                target = spot_target(sleeve, spot, -exposure["delta"] * live_nominal, 0., request)
                jump = target - sleeve.shares if target is not None else 0.
            if abs(jump) > 1e-8:
                if sleeve.pending is None:
                    sleeve.pending = Intent(day, option_spot_size=sleeve.option_spot_shares,
                                            option_spot_if_rejected=sleeve.option_spot_shares)
                sleeve.pending = replace(sleeve.pending, contractual_date=fixing_day, contractual_spot_jump=jump)
        option_event = execute(sleeve, ticker, day, spot, pricer, quotes, orders, guard=guard) or option_event
    risks = _mark_options(sleeve, pricer, quotes, ticker, day, spot)
    if market_session and not tradable and live_nominal:
        sleeve.defer_review(day, leg.market_index)
    if market_session and not tradable:
        sleeve.defer_execution(day)
    if not tradable and not live_nominal and ended:
        signal(sleeve, ticker, day, spot, leg.market_index, False, exposure, risks, pricer, quotes, leg.venue)
        if sleeve.pending is not None:
            sleeve.pending = replace(sleeve.pending, contractual_date=day)
    if tradable:
        next_trade = next_execution_session(leg.execution_sessions, day)
        gap_mark, gap_fixing = None, None
        live = leg.live()
        if live and rule.barrier_gaps:
            contractual = gapped = 0.
            fixings, levels = [], []
            detected = False
            for line in live:
                units = -line.delta * line.nominal
                contractual += units
                candidates = active_barrier_gaps(line.issuance, rule, day, spot, leg.venue)
                detected |= bool(candidates)
                gaps = [gap for gap in candidates if next_trade < gap[5]]
                if gaps:
                    overrides = tuple((parameter, rank, shifted) for rank, parameter, _, _, shifted, _ in gaps)
                    key = (line.case_id, overrides)
                    if key not in gap_cache:
                        gap_cache[key] = pricer.exotic(line.issuance, ticker, day, spot, *leg.history(line), {"delta"},
                                                       gap_levels=overrides)["delta"]
                    units = -gap_cache[key] * line.nominal
                    fixings.append(gaps[0][5])
                    levels.extend({"issuance": line.case_id, "barrier": barrier, "contractual": level,
                                   "shifted": shifted, "observation": fixing.isoformat()}
                                  for _, _, barrier, level, shifted, fixing in gaps)
                gapped += units
            if detected:
                sleeve.gap_days += 1
            if fixings:
                sleeve.actionable_gap_days += 1
                gap_fixing = min(fixings)
                gap_mark = {"levels": levels, "contractual_delta": contractual * spot * .01,
                            "gapped_delta": gapped * spot * .01, "used_for_delta": False, "target_units": None}
        observation, shock = None, None
        if live and rule.vega_days and rule.vega_target:
            config = rule.vega_target
            observation = leg.short_signals.get((config.window_sessions, config.trend_sessions), {}).get(day.isoformat())
            key = (ticker, config.spot_shock, config.vol_shock)
            if key not in shocks:
                shocks[key] = BookShock(pricer, leg, day, config.spot_shock, config.vol_shock)
            shock = shocks[key]
        option_delta_review = request.review_delta_after_option and sleeve.combined_hedge and option_event
        signal(sleeve, ticker, day, spot, leg.market_index, bool(live_nominal), exposure, risks, pricer, quotes,
               leg.venue, gap_mark=gap_mark, gap_fixing=gap_fixing, option_delta_review=option_delta_review,
               guard=guard, short_observation=observation, portfolio_shock=shock, next_trade=next_trade)
        if closing and sleeve.pending is not None:
            fixing_day = min(event_day for event_day, _, opened in fixing_events if not opened)
            sleeve.pending = replace(sleeve.pending, contractual_date=fixing_day)
            execute(sleeve, ticker, day, spot, pricer, quotes, orders, guard=guard)
            risks = _mark_options(sleeve, pricer, quotes, ticker, day, spot, count_model_marks=False)
            if sleeve.positions:
                signal(sleeve, ticker, day, spot, leg.market_index, False, exposure, risks, pricer, quotes, leg.venue)
    rb.risks[ticker] = risks
    return [{**order, "ticker": ticker} for order in orders]


def _stress_product(pricer, legs, day):
    """Desk P&L of the short issuances under each scenario, by underlying, from a full revaluation."""
    moves = {key: defaultdict(float) for key, _, _ in SCENARIOS}
    for ticker, leg in legs.items():
        for line in leg.live():
            history = leg.history(line)
            for key, move, shift in SCENARIOS:
                volatility_shift = _scenario_vol(key, shift, day, line.issuance.maturity)
                shocked = pricer.exotic(line.issuance, ticker, day, leg.spot, *history, (),
                                        pricing_spot=leg.spot * (1. + move), volatility_shift=volatility_shift)["price"]
                moves[key][ticker] += line.nominal * (line.price - shocked)
    return moves


def _stress_hedge(rb, pricer, legs, day):
    moves = {}
    for key, move, shift in SCENARIOS:
        total = 0.
        for ticker, sleeve in rb.sleeves.items():
            leg = legs[ticker]
            if not leg.opened:
                continue
            shocked_spot = leg.spot * (1. + move)
            total += sleeve.shares * (shocked_spot - leg.spot)
            for contract, quantity in sleeve.positions.items():
                base = pricer.vanilla(contract, ticker, day, leg.spot)["price"]
                volatility_shift = _scenario_vol(key, shift, day, contract.expiry)
                shocked = pricer.vanilla(contract, ticker, day, shocked_spot, volatility_shift=volatility_shift)["price"]
                total += quantity * contract.multiplier * (shocked - base)
        moves[key] = total
    return moves


def _scenario_vol(key, shift, day, maturity):
    term_shock = TERM_VOL_SHOCKS.get(key)
    if term_shock and yearfrac(day, maturity) <= term_shock["short_tenor_years"]:
        return term_shock["short_vol"]
    return shift


def _bridge(rb, legs, lines):
    return {
        "margin": rb.margin,
        "note": sum(line.note_value + line.pending_note + line.note_cash + line.desk_price * line.nominal
                    for line in lines if line.started),
        "spot": sum(sleeve.shares * legs[ticker].spot + sleeve.spot_cash + sum(sleeve.dividend_due.values())
                    for ticker, sleeve in rb.sleeves.items()),
        "option": sum(sleeve.option_value + sleeve.option_cash for sleeve in rb.sleeves.values()),
        "cost": -sum(sleeve.fees for sleeve in rb.sleeves.values()),
        "funding": rb.funding - rb.borrow,
    }


def replay_book(request, tapes, cases, pricer, rules, quotes, check=lambda: None, progress=lambda _message: None):
    lines = _build_lines(request, tapes, cases)
    legs = _build_legs(request, tapes, lines, pricer, rules)
    ordered, month_ends = _book_days(legs, lines, request.end_date)
    vega_rules = any(rule.vega_days for rule in rules)
    books = [RuleBook(rule, {ticker: Book(rule, 0., 0., nominal=0.) for ticker in legs}) for rule in rules]
    shared_rows, stresses = [], []
    previous_day, liabilities, sessions = None, [], -1
    for number, day_text in enumerate(ordered):
        check()
        if number % 20 == 0:
            progress(f"Book netté · {day_text}")
        day = date.fromisoformat(day_text)
        tradable, market_sessions, close_sources = {}, {}, {}
        for ticker, leg in legs.items():
            if day < leg.first:
                continue
            leg.previous_spot = leg.spot
            is_open = day_text in leg.available
            exposed = any(line.started and line.active for line in leg.lines) or any(
                rb.sleeves[ticker].shares or rb.sleeves[ticker].positions for rb in books)
            if day_text in leg.expected and not is_open and exposed:
                raise ValueError(f"Clôture manquante ou invalide pour {ticker} le {day}, séance ouverte ({leg.venue}).")
            if is_open:
                leg.position = leg.available[day_text]
                leg.market_index += 1
            leg.spot = leg.spots[leg.position]
            if not leg.opened:
                leg.opened, leg.previous_spot = True, leg.spot
            observed = is_open and day_text not in leg.previous_close_fills
            tradable[ticker] = observed
            market_sessions[ticker] = is_open
            close_sources[ticker] = ("observed" if observed else
                                     "previous_close" if day_text in leg.previous_close_fills else "last_observed")
        stress_day = day_text in month_ends
        market_day = any(tradable.values())
        sessions += any(market_sessions.values())
        # Book vega is measured every few sessions and at month ends, daily when a rule hedges it.
        vega_day = vega_rules or stress_day or (market_day and sessions % VEGA_REPORT_SESSIONS == 0)

        cash_in, new_margin = 0., 0.
        events = defaultdict(lambda: defaultdict(list))
        for line in lines:
            if line.settled or day < line.strike:
                continue
            leg = legs[line.ticker]
            starting = not line.started
            if starting:
                line.started = True
                cash_in += line.proceeds
                new_margin += line.margin
                events[line.ticker]["new"].append(line)
            line.previous_delta = line.delta
            if line.active:
                require = {"delta", "vega"} if vega_day else {"delta"}
                if request.compute_dv01:
                    require.add("dv01")
                exposure = pricer.exotic(line.issuance, line.ticker, day, leg.spot, *leg.history(line), require)
                line.active, line.flows, line.price = exposure["active"], exposure["flows"], exposure["price"]
                line.delta, line.gamma = exposure.get("delta", 0.), exposure.get("gamma", 0.)
                line.dv01 = exposure.get("dv01", 0.)
                if vega_day:
                    line.vega, line.vega_day = exposure.get("vega", 0.), day
                if not line.active:
                    line.end = day
                    events[line.ticker]["ended"].append(line)
            lower = line.last_day.isoformat() if line.last_day else ""
            due = -sum(flow["cf"] * line.nominal for flow in line.flows if lower < flow["payment_date"] <= day_text)
            line.note_cash += due
            cash_in += due
            line.debt_liabilities = pending_liabilities(pricer, line.flows, line.nominal, day)
            line.pending_note = -sum(amount for amount, _ in line.debt_liabilities)
            line.note_value = -line.price * line.nominal
            line.last_day = day
            if not line.active and not line.debt_liabilities:
                line.settled = True

        exposures, product = {}, {}
        for ticker, leg in legs.items():
            if not leg.opened:
                continue
            live = leg.live()
            live_nominal = sum(line.nominal for line in live)
            delta_units = -sum(line.delta * line.nominal for line in live)
            measured = vega_day and all(line.vega_day == day for line in live)
            vega = -sum(line.vega * line.nominal for line in live)
            buckets = [0.] * len(VEGA_BUCKETS)
            for line in live:
                buckets[vega_bucket(yearfrac(day, line.issuance.maturity))] -= line.vega * line.nominal
            exposures[ticker] = {"nominal": live_nominal,
                                 "delta": -delta_units / live_nominal if live_nominal else 0.,
                                 "vega": -vega / live_nominal if live_nominal else 0.}
            product[ticker] = {"delta_units": delta_units, "vega": vega if measured else None,
                               "buckets": buckets if measured else None,
                               "gamma": -sum(line.gamma * line.nominal for line in live) * .5 * (leg.spot * .01) ** 2}
        vega_reported = all(values["vega"] is not None for values in product.values())
        live_note = sum(line.note_value for line in lines if line.started)
        pending_note = sum(line.pending_note for line in lines if line.started)
        debt_dv01 = sum(pending_note_dv01(pricer, line.flows, line.nominal, day)
                        for line in lines if line.started and not line.settled) if request.compute_dv01 else None
        product_dv01 = (debt_dv01 - sum(line.dv01 * line.nominal for line in lines if line.started and line.active)
                        if request.compute_dv01 else None)
        shared_rows.append({
            "date": day_text,
            "spots": {ticker: leg.spot for ticker, leg in legs.items() if leg.opened},
            "sessions": [ticker for ticker, is_open in market_sessions.items() if is_open],
            "execution_sessions": [ticker for ticker, is_open in tradable.items() if is_open],
            "close_sources": close_sources,
            "live": sum(len(legs[ticker].live()) for ticker in product),
            "live_nominal": {ticker: values["nominal"] for ticker, values in exposures.items()},
            "note": live_note + pending_note, "live_note": live_note, "pending_note": pending_note,
            "note_cash": sum(line.note_cash for line in lines if line.started),
            "dv01_product": product_dv01, "dv01_debt": debt_dv01,
            "new_margin": new_margin,
            "started": [line.case_id for rows in events.values() for line in rows["new"]],
            "ended": [line.case_id for rows in events.values() for line in rows["ended"]],
            "delta_product": {ticker: values["delta_units"] * legs[ticker].spot * .01 for ticker, values in product.items()},
            "gamma_product": sum(values["gamma"] for values in product.values()),
            "vega_product": {ticker: values["vega"] for ticker, values in product.items()} if vega_reported else None,
            "vega_buckets": {ticker: values["buckets"] for ticker, values in product.items()} if vega_reported else None,
        })

        gap_cache, shocks = {}, {}
        for rb in books:
            if rb.settled_on:
                continue
            if previous_day is not None:
                rb.fund(pricer, previous_day, day, legs, liabilities)
            rb.treasury += cash_in
            rb.margin += new_margin
            orders = []
            for ticker, leg in legs.items():
                if leg.opened:
                    orders += _sleeve_day(rb, rb.sleeves[ticker], leg, day, previous_day,
                                          market_sessions[ticker], tradable[ticker],
                                          exposures[ticker], events.get(ticker, {}), pricer, quotes, gap_cache, shocks)
            sleeves = rb.sleeves
            equity = rb.treasury + sum(
                sleeve.cash + sleeve.shares * legs[ticker].spot + sleeve.option_value + sum(sleeve.dividend_due.values())
                for ticker, sleeve in sleeves.items() if legs[ticker].opened
            ) + sum(line.note_value + line.pending_note for line in lines if line.started)
            change = equity - rb.equity
            market_change = change - new_margin
            rb.equity = equity
            # Like an issuance, whose drawdown starts from its margin: the book's runs on its market P&L.
            market_pnl = equity - rb.margin
            rb.peak = max(rb.peak, market_pnl)
            rb.drawdown = max(rb.drawdown, rb.peak - market_pnl)
            rb.market_change_pending += market_change
            if market_day:
                # Sample changes between observed market closes, including intervening carry and cash events.
                rb.changes.append(rb.market_change_pending)
                rb.worst_day = min(rb.worst_day, rb.market_change_pending)
                rb.market_change_pending = 0.
            delta, vega = {}, {}
            gamma = shared_rows[-1]["gamma_product"]
            dv01 = product_dv01
            for ticker, values in product.items():
                sleeve, risks, spot = sleeves[ticker], rb.risks.get(ticker, {}), legs[ticker].spot
                units = values["delta_units"] + sleeve.shares + portfolio_greek(sleeve.positions, risks, "delta")
                delta[ticker] = units * spot * .01
                gamma += portfolio_greek(sleeve.positions, risks, "gamma") * .5 * (spot * .01) ** 2
                if dv01 is not None:
                    dv01 += portfolio_greek(sleeve.positions, risks, "dv01")
                if values["vega"] is not None:
                    vega[ticker] = values["vega"] + portfolio_greek(sleeve.positions, risks, "vega")
            rb.max_delta = max(rb.max_delta, sum(map(abs, delta.values())))
            if vega_reported:
                rb.max_vega = max(rb.max_vega, sum(map(abs, vega.values())))
            bridge = _bridge(rb, legs, lines)
            components = {key: value - rb.bridge.get(key, 0.) for key, value in bridge.items()}
            rb.bridge = bridge
            rb.rows.append({
                "date": day_text, "pnl": equity, "change": change, "market_change": market_change,
                "shares": {ticker: sleeve.shares for ticker, sleeve in sleeves.items() if legs[ticker].opened},
                "options": {ticker: sum(sleeve.positions.values()) for ticker, sleeve in sleeves.items() if sleeve.positions},
                "option_value": sum(sleeve.option_value for sleeve in sleeves.values()),
                "delta": delta, "vega": vega if vega_reported else None, "gamma": gamma, "dv01": dv01,
                "treasury": rb.treasury + sum(sleeve.cash for sleeve in sleeves.values()),
                "pnl_components": components,
                "orders": orders,
            })
            if all(line.settled for line in lines) and all(
                    not (sleeve.shares or sleeve.positions or sleeve.dividend_due or sleeve.pending)
                    for sleeve in sleeves.values()):
                rb.settled_on = day

        if stress_day:
            moves = _stress_product(pricer, legs, day)
            stresses.append({
                "date": day_text,
                "product": {key: dict(values) for key, values in moves.items()},
                "rules": {rb.rule.name: {key: sum(moves[key].values()) + hedge
                                         for key, hedge in _stress_hedge(rb, pricer, legs, day).items()}
                          for rb in books},
            })

        liabilities = [liability for line in lines if line.started and not line.settled
                       for liability in [*line.debt_liabilities, (-line.note_value, line.issuance.product.payment_date)]]
        previous_day = day
        if all(rb.settled_on for rb in books):
            break

    isolated = defaultdict(lambda: {"pnl": 0., "cost": 0., "spot_orders": 0, "option_orders": 0, "turnover": 0.,
                                    "rebalances": 0, "funding": 0., "issuances": 0})
    for case in cases:
        for strategy in case["strategies"]:
            total = isolated[strategy["name"]]
            total["issuances"] += 1
            for key in ("pnl", "cost", "spot_orders", "option_orders", "turnover", "rebalances"):
                total[key] += strategy[key] or 0
            total["funding"] += strategy["funding"] - strategy["borrow"]
    started = [line for line in lines if line.started]
    return {
        "underlyings": sorted(legs),
        "nominal": request.terms.nominal,
        "end": previous_day.isoformat() if previous_day else None,
        "scenarios": [{"key": key, "spot": move, "vol": shift, **TERM_VOL_SHOCKS.get(key, {})}
                      for key, move, shift in SCENARIOS],
        "vega_buckets": [label for _, label in VEGA_BUCKETS],
        "vega_report_sessions": VEGA_REPORT_SESSIONS,
        "hedges": {ticker: {"synthetic_future": leg.synthetic, "dividend_rows": leg.dividend_rows,
                            "ignored_dividend_rows": leg.ignored_rows} for ticker, leg in legs.items()},
        "issuances": [{
            "id": line.case_id, "ticker": line.ticker, "strike_date": line.strike.isoformat(),
            "spot": line.issuance.product.strike_levels[line.ticker], "nominal": line.nominal, "margin": line.margin,
            "maturity": line.issuance.maturity.isoformat(),
            "payment_date": line.issuance.product.payment_date.isoformat(),
            "observations": [day.isoformat() for day in line.issuance.observations],
            "levels": request.terms.barrier_levels,
            "end": line.end.isoformat() if line.end else None, "settled": line.settled,
        } for line in started],
        "days": shared_rows,
        "stresses": stresses,
        "strategies": [{
            "name": rb.rule.name, "pnl": rb.equity, "margin": rb.margin, "market_pnl": rb.equity - rb.margin,
            "end": (rb.settled_on or previous_day).isoformat(), "closed": rb.settled_on is not None,
            "cost": sum(sleeve.fees for sleeve in rb.sleeves.values()),
            "turnover": sum(sleeve.turnover for sleeve in rb.sleeves.values()),
            "spot_orders": sum(sleeve.spot_orders for sleeve in rb.sleeves.values()),
            "option_orders": sum(sleeve.option_orders for sleeve in rb.sleeves.values()),
            "rebalances": sum(sleeve.fills for sleeve in rb.sleeves.values()),
            "option_reviews": sum(sleeve.option_reviews for sleeve in rb.sleeves.values()),
            "rejected": sum(sleeve.rejected for sleeve in rb.sleeves.values()),
            "model_marks": sum(sleeve.model_marks for sleeve in rb.sleeves.values()),
            "skipped_signals": sum(sleeve.skipped_signals for sleeve in rb.sleeves.values()),
            "capped_orders": sum(sleeve.limit_days for sleeve in rb.sleeves.values()),
            "gap_days": sum(sleeve.gap_days for sleeve in rb.sleeves.values()),
            "actionable_gap_days": sum(sleeve.actionable_gap_days for sleeve in rb.sleeves.values()),
            "funding": rb.funding, "funding_ftp": rb.ftp, "borrow": rb.borrow,
            "dividend_carry": (sum(sleeve.dividend_carry for sleeve in rb.sleeves.values())
                               if any(leg.synthetic for leg in legs.values()) else None),
            "drawdown": rb.drawdown, "worst_day": rb.worst_day, **tail_risk(rb.changes),
            "max_delta": rb.max_delta, "max_vega": rb.max_vega,
            "bridge": rb.bridge,
            "isolated": isolated.get(rb.rule.name),
            "rows": rb.rows,
        } for rb in books],
    }
