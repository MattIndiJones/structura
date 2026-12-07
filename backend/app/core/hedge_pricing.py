"""Portfolio-independent marks and risk for hedge studies."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
import hashlib
from math import exp, expm1, isfinite, log, log1p, sqrt
from pathlib import Path

from dateutil.relativedelta import relativedelta
from scipy.special import ndtr

from .hedge_study import HedgeStudyRequest
from .inlife_valuation import InLifeProduct, VariantTerms, build_residual
from .payscript.parser import parse_script, resolve_constats
from .payscript.templates import TEMPLATES
from .product.calendar import freeze_calendar
from .smile_calibration import heston_prices
from .valuation_context import (
    ValuationContext, canonical_fingerprint, deterministic_cashflow_pv,
    residual_surface_anchor, run_valuation,
)
from .valuation_runs import calculation_identity
from .volatility_surface import TermSSVISurface


PRICING_VERSION = 3
YEAR = 365.25
SPOT_BUMP = .005
VOL_BUMP = .01
RATE_BUMP = .0001


def yearfrac(start: date, end: date) -> float:
    return (end - start).days / YEAR


@dataclass(frozen=True, order=True)
class Vanilla:
    expiry: date
    strike: float
    kind: str
    multiplier: float = 1.


@dataclass
class Issuance:
    product: InLifeProduct
    observations: tuple[date, ...]
    script: object

    @property
    def maturity(self) -> date:
        return self.observations[-1]


STRADDLE_SCRIPT = """UNDERLYING Basket
PARAM STRIKE

CONSTAT StartDate
CONSTAT MaturityDate

AT StartDate:
  Basket.spot0 = Basket.spot@StartDate

AT MaturityDate:
  PAY MAX(0, WORSTOF(Basket.yield) - STRIKE) "Call"
  PAY MAX(0, STRIKE - WORSTOF(Basket.yield)) "Put"
"""


def issue(request: HedgeStudyRequest, ticker: str, strike: date, spot: float, venue: str) -> Issuance:
    terms = request.terms
    last = strike + relativedelta(months=terms.months)
    constats = {
        "StartDate": {"date": strike.isoformat(), "convention": "none"},
    }
    calendar = {"observation_calendars": [venue], "settlement_calendars": ["EUR"],
                "convention": "following", "settlement_lag": terms.settlement_days}
    if terms.is_european_option:
        constats["MaturityDate"] = {"date": last.isoformat(), **calendar}
        params = {"STRIKE": terms.option_strike}
        script = STRADDLE_SCRIPT if terms.family == "straddle" else TEMPLATES[terms.family]["script"]
    else:
        first = strike + relativedelta(months=terms.observation_months)
        constats["ObservationDates"] = {
            "first_observation_date": first.isoformat(), "end_date": last.isoformat(),
            "roll_date": first.isoformat(), "frequency": f"{terms.observation_months}M",
            **calendar,
        }
        params = {"COUPON": terms.coupon, "M_AC_BAR": terms.autocall, "M_KI_BAR": terms.protection}
        if terms.family != "autocall_athena":
            params["M_CPN_BAR"] = terms.coupon_barrier
        script = TEMPLATES[terms.family]["script"]
    compiled = resolve_constats(parse_script(script), constats, anchor=strike, currency="EUR")
    observation_times = sorted({t for event in compiled.events for t in event.dates if t > 0})
    payment_times = [t for event in compiled.events for t in event.payment_dates or []]
    observations = tuple(strike + timedelta(days=round(t * YEAR)) for t in observation_times)
    product = InLifeProduct(
        script_snapshot=script, underlyings=[{"name": ticker, "ticker": ticker, "ccy": "EUR"}],
        strike_levels={ticker: spot}, strike_date=strike, value_date=strike,
        tenor=yearfrac(strike, observations[-1]), currency="EUR",
        payment_date=strike + timedelta(days=round(max(payment_times) * YEAR)),
        market={"constats": constats, "user_params": params}, frozen_schedule=freeze_calendar(compiled),
    )
    return Issuance(product, observations, compiled)


@lru_cache(maxsize=1)
def _price_implementation():
    implementation = calculation_identity()
    implementation.pop("engine_version")
    core = Path(__file__).parent
    files = [Path(__file__), *sorted((core / "payscript").rglob("*.py"))]
    implementation["pricing_sources"] = {
        path.relative_to(core).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in files
    }
    return canonical_fingerprint(implementation)


class PriceCache:
    """Cache each measure or repricing; shared independently of trading rules."""

    def __init__(self, read=None, write=None):
        self.implementation = _price_implementation()
        self.values = {}
        self.read = read
        self.write = write
        self.hits = 0
        self.misses = 0

    def get(self, identity, calculate):
        key = self.implementation + "/" + canonical_fingerprint([PRICING_VERSION, identity])
        if key not in self.values and self.read:
            found = self.read(key)
            if found is not None:
                self.values[key] = found
        if key in self.values:
            self.hits += 1
            return self.values[key]
        result = calculate()
        self.misses += 1
        self.values[key] = result
        if self.write:
            self.write(key, result)
        return result


def _zero_rate(curve, fallback, maturity):
    if not curve:
        return fallback
    if maturity <= curve[0][0]:
        return curve[0][1]
    for (left, first), (right, second) in zip(curve, curve[1:]):
        if maturity <= right:
            return first + (second - first) * (maturity - left) / (right - left)
    return curve[-1][1]


def _average_dividend(curve, fallback, maturity):
    if not curve:
        return fallback
    integral = start = 0.
    for end, level in curve:
        integral += max(0., min(maturity, end) - start) * level
        start = end
        if maturity <= end:
            return integral / maturity
    return (integral + (maturity - start) * curve[-1][1]) / maturity


RATE_STALE_DAYS = 7


class RateHistory:
    """ECB zero curves and realized overnight fixings indexed by effective date."""

    def __init__(self, snapshot):
        if not snapshot or snapshot.get("error"):
            raise ValueError((snapshot or {}).get("error") or "Taux BCE absents du marché figé.")
        self.tenors = [float(tenor) for tenor in snapshot["tenors"]]
        self.curves = snapshot["curve"]
        self.curve_days = sorted(self.curves)
        self.overnights = snapshot["overnight"]
        self.overnight_days = sorted(self.overnights)
        self._built = {}

    @staticmethod
    def _latest(days, asof, label):
        rank = bisect_right(days, asof.isoformat()) - 1
        if rank < 0 or (asof - date.fromisoformat(days[rank])).days > RATE_STALE_DAYS:
            raise ValueError(f"{label} de la BCE absent au {asof.strftime('%d/%m/%Y')}.")
        return days[rank]

    def curve(self, asof):
        day = self._latest(self.curve_days, asof, "Courbe AAA")
        if day not in self._built:
            self._built[day] = [[tenor, rate] for tenor, rate in zip(self.tenors, self.curves[day])]
        return self._built[day]

    def overnight(self, asof):
        return self.overnights[self._latest(self.overnight_days, asof, "Taux au jour le jour")]

    def cash_return(self, start, end, spread):
        """Compound realized overnight fixings, including dates without an equity close."""
        if end <= start:
            return 0.
        first = bisect_right(self.overnight_days, start.isoformat())
        last = bisect_right(self.overnight_days, (end - timedelta(days=1)).isoformat())
        effective = [start, *(date.fromisoformat(day) for day in self.overnight_days[first:last]), end]
        log_growth = 0.
        for left, right in zip(effective, effective[1:]):
            rate = self.overnight(left) + spread
            self.overnight(right - timedelta(days=1))
            log_growth += log1p(rate * (right - left).days / 360)
        return expm1(log_growth)


@dataclass(frozen=True)
class DividendTape:
    """Unadjusted closes and cash detachments of one underlying, frozen with the study."""
    asset_class: str = "unknown"
    days: tuple = ()
    spots: tuple = ()
    detachments: tuple = ()
    first_observation: str | None = None
    last_observation: str | None = None
    observation_gaps: tuple = ()
    error: str | None = None

    @classmethod
    def from_tape(cls, request, ticker, tape, asset_class):
        snapshot = tape.get("cash_dividends_yahoo") or {}
        imported = {}
        for row in request.cash_dividends:
            if row.ticker.upper() == ticker:
                day = row.ex_date.isoformat()
                imported[day] = imported.get(day, 0.) + row.amount
        rows = {row["ex_date"]: row["amount"] for row in snapshot.get("rows", [])}
        rows.update(imported)
        return cls(asset_class, tuple(tape.get("days", ())), tuple(tape.get("spots", ())),
                   tuple(sorted(rows.items())), snapshot.get("first_observation", snapshot.get("start")),
                   snapshot.get("last_observation", snapshot.get("end")),
                   tuple(snapshot.get("observation_gaps", ())),
                   snapshot.get("error") or (None if snapshot else "Série Yahoo absente du marché figé."))


def black_price(forward, strike, maturity, vol, discount, kind):
    root = vol * sqrt(maturity)
    d1 = log(forward / strike) / root + root / 2
    d2 = d1 - root
    if kind == "call":
        return float(discount * (forward * ndtr(d1) - strike * ndtr(d2)))
    return float(discount * (strike * ndtr(-d2) - forward * ndtr(-d1)))


VANILLA_SCRIPTS = {
    kind: parse_script(f'PARAM K\nAT MATURITY:\n  PAY MAX({payoff}, 0) "Vanille"')
    for kind, payoff in (("call", "S[1] - K"), ("put", "K - S[1]"))
}


class HedgePricer:
    def __init__(self, request: HedgeStudyRequest, cache: PriceCache, volatility_snapshots=None, *,
                 rates: RateHistory | None = None, dividend_tapes: dict[str, DividendTape] | None = None):
        if request.rates_source == "ecb" and rates is None:
            raise ValueError("Courbe BCE datée absente du marché figé.")
        self.request = request
        self.market = request.market
        self.cache = cache
        self.volatility_source = request.selected_volatility_source
        self.dated = ({(row.ticker.upper(), row.date): row for row in request.dated_volatility}
                      if self.volatility_source == "imported" else {})
        self.volatility_snapshots = volatility_snapshots or {}
        self.rate_curves = [list(row) for row in self.market.yield_curve]
        self.funding_curves = [list(row) for row in self.market.funding_curve]
        self.rates = rates
        self.dividend_tapes = dividend_tapes or {}
        self.dividend_overrides = {row.ticker.upper(): row.dividend for row in request.ticker_dividends}
        self._trailing = {}

    # ---- dated carry: rate curve and dividend yield as known on a date ----

    def rate_curve(self, asof):
        return self.rates.curve(asof) if self.rates else self.rate_curves

    def short_rate(self, asof):
        return self.rates.curve(asof)[0][1] if self.rates else self.market.rate

    def cash_interest(self, cash, previous_day, day):
        spread = self.market.cash_spread if cash < 0 else 0.
        if self.rates:
            return cash * self.rates.cash_return(previous_day, day, spread)
        elapsed = yearfrac(previous_day, day)
        return cash * expm1((self.cash_rate(elapsed) + spread) * elapsed)

    def is_index(self, ticker):
        tape = self.dividend_tapes.get(ticker)
        return bool(tape and tape.asset_class == "index")

    def synthetic_future(self, ticker):
        return self.request.index_hedge == "synthetic_future" and self.is_index(ticker)

    def dividend_source(self, ticker):
        if ticker in self.dividend_overrides:
            return "ticker"
        if self.request.dividend_yield_source == "trailing" and not self.is_index(ticker):
            return "trailing"
        return "manual"

    def dividend_yield(self, ticker, asof):
        source = self.dividend_source(ticker)
        if source == "ticker":
            return self.dividend_overrides[ticker]
        if source == "manual":
            return self.market.dividend
        key = ticker, asof
        if key not in self._trailing:
            self._trailing[key] = self._trailing_yield(ticker, asof)
        return self._trailing[key]

    def _trailing_yield(self, ticker, asof):
        """Detachments of the last twelve months over the unadjusted close (dividend_profile's yield_declared)."""
        tape = self.dividend_tapes.get(ticker)
        if tape is None or tape.error:
            raise ValueError(f"Détachements Yahoo indisponibles pour {ticker} : rendement glissant impossible. "
                             "Saisir un rendement pour ce titre.")
        window_start = (asof - timedelta(days=365)).isoformat()
        if tape.first_observation is None or tape.first_observation > (asof - timedelta(days=364)).isoformat():
            raise ValueError(f"Historique des détachements de {ticker} trop court pour un rendement glissant "
                             f"au {asof.strftime('%d/%m/%Y')}.")
        rank = bisect_right(tape.days, asof.isoformat()) - 1
        while rank >= 0 and not (isfinite(tape.spots[rank]) and tape.spots[rank] > 0):
            rank -= 1
        if rank < 0:
            raise ValueError(f"Clôture nue absente pour le rendement glissant de {ticker} au {asof}.")
        if not tape.last_observation or tape.last_observation < tape.days[rank]:
            raise ValueError(f"Historique des détachements de {ticker} incomplet au {asof.strftime('%d/%m/%Y')}.")
        gap = bisect_right(tape.observation_gaps, window_start)
        if gap < len(tape.observation_gaps) and tape.observation_gaps[gap] <= asof.isoformat():
            raise ValueError(f"Clôture Yahoo absente le {tape.observation_gaps[gap]} : "
                             f"rendement glissant non qualifié pour {ticker}.")
        total = sum(amount for ex_date, amount in tape.detachments if window_start < ex_date <= asof.isoformat())
        return total / tape.spots[rank]

    def dividend_curve(self, level):
        decay = self.market.dividend_decay
        return [[float(year), level * (1. - decay)**(year - 1)] for year in range(1, 8)] if decay else []

    def carry_changed(self, ticker, start, end):
        return (self.rate_curve(start) != self.rate_curve(end)
                or self.dividend_yield(ticker, start) != self.dividend_yield(ticker, end))

    def volatility_changed(self, ticker, start, end):
        return self.market_underlying(ticker, start, carry_asof=end) != self.market_underlying(ticker, end)

    def volatility_input(self, ticker, asof):
        snapshot = self.dated.get((ticker, asof))
        if snapshot is not None:
            return snapshot.level, "dated"
        proxy = self.volatility_snapshots.get(ticker, {}).get("levels", {}).get(asof.isoformat())
        return (proxy, self.volatility_source) if proxy is not None else (self.market.volatility, "manual")

    def volatility_observation(self, ticker, asof):
        return self.volatility_snapshots.get(ticker, {}).get("observations", {}).get(asof.isoformat())

    def _vega(self, price, ticker, asof, volatility_shift, *, carry_asof=None):
        bump = VOL_BUMP
        floor = .01 if volatility_shift else -float("inf")
        level = self.market_underlying(ticker, asof, volatility_shift, vol_floor=floor, carry_asof=carry_asof)
        if self.market.model == "constant":
            bump = min(bump, level["sigma"] / 2)
        elif self.market.model == "heston":
            bump = min(bump, level["sigma"] / 2, sqrt(level["theta"]) / 2)
        if self.market.model == "localvol":
            for _ in range(5):
                try:
                    for direction in (-1, 1):
                        underlying = self.market_underlying(
                            ticker, asof, volatility_shift + direction * bump, vol_floor=floor,
                            carry_asof=carry_asof,
                        )
                        TermSSVISurface(underlying["vol_surface"])
                except ValueError:
                    bump /= 2.
                else:
                    break
            else:
                raise ValueError(f"Vega SSVI indisponible pour {ticker} au {asof} : "
                                 "aucun choc symétrique admissible sur la surface.")
        return (price(vol_shift=bump)["price"] - price(vol_shift=-bump)["price"]) * VOL_BUMP / (2 * bump)

    def market_underlying(self, ticker, asof, vol_shift=0., *, vol_floor=-float("inf"), carry_asof=None):
        market = self.market
        snapshot = self.dated.get((ticker, asof))
        level, _ = self.volatility_input(ticker, asof)
        vol = max(vol_floor, level + vol_shift)
        dividend = self.dividend_yield(ticker, carry_asof or asof)
        result = {"name": ticker, "ticker": ticker, "ccy": "EUR", "sigma": vol,
                  "q": dividend, "dividend_curve": self.dividend_curve(dividend),
                  "rho_rS": market.rate_spot_correlation}
        if market.model == "localvol":
            nodes = [[term, max(vol_floor, level + vol_shift)] for term, level in snapshot.atm_nodes] if snapshot else []
            rho = snapshot.smile_rho if snapshot and snapshot.smile_rho is not None else market.smile_rho
            eta = snapshot.smile_eta if snapshot and snapshot.smile_eta is not None else market.smile_eta
            result["vol_surface"] = {"atm_nodes": nodes or [[1., vol]], "rho": rho, "eta": eta, "max_expiry": 7.}
        if market.model == "heston":
            long_vol = snapshot.heston_long_vol if snapshot and snapshot.heston_long_vol else market.heston_long_vol
            result.update(v0=vol**2, theta=max(vol_floor, long_vol + vol_shift)**2,
                          kappa=market.heston_kappa, rho_h=market.heston_rho,
                          xi=market.heston_xi)
        return result

    def context(self, ticker, asof, horizon, spot_ratio, *, note, vol_shift=0., state=None, terms=None,
                vol_floor=-float("inf"), carry_asof=None):
        """`asof` dates the volatility; `carry_asof` (default: the same date) dates the curve and the dividend."""
        market = self.market
        carry = carry_asof or asof
        underlying = self.market_underlying(ticker, asof, vol_shift, vol_floor=vol_floor, carry_asof=carry)
        return ValuationContext(
            underlyings=[underlying], corr_matrix=[[1.]], r=self.short_rate(carry), T=horizon,
            N=self.request.paths, model=market.model, seed=self.request.seed,
            yield_curve=self.rate_curve(carry), funding_curve=self.funding_curves if note else [],
            funding_spread=market.issuer_spread if note else 0.,
            sigma_r=market.rate_volatility, a_r=market.rate_mean_reversion if market.rate_volatility else 0.,
            steps_per_year=self.request.grid, user_params=terms or {},
            state={"spot_mult": [spot_ratio], "spot_base": [spot_ratio], **(state or {})},
            local_vol_anchor=residual_surface_anchor(market.model, [underlying], [spot_ratio]),
        )

    def _exotic_replay(self, issuance, ticker, asof, past_days, past_spots, variant=None):
        return build_residual(
            issuance.product, {ticker: past_spots}, past_days,
            yearfrac(issuance.product.strike_date, asof), asof,
            variant=variant,
            retain_terminated=True, include_flow_labels=True,
        )

    def exotic(self, issuance, ticker, asof, spot, past_days, past_spots, required, *, gap_levels=(),
               pricing_spot=None, volatility_asof=None, volatility_shift=0., carry_asof=None):
        product = issuance.product
        replay_id = ["payoff", ticker, asof.isoformat(), product.script_snapshot, product.frozen_schedule,
                     product.market["user_params"], past_spots[0], past_days, past_spots]
        residual = None

        def replay_facts():
            nonlocal residual
            residual = self._exotic_replay(issuance, ticker, asof, past_days, past_spots)
            return {
                "terminated": residual.early_recall, "flows": residual.realized_flows,
                "state": residual.state, "ratio": residual.norm_spots[0],
                "settlement": product.payment_date.isoformat(),
            }

        replay = self.cache.get(replay_id, replay_facts)
        if replay["terminated"]:
            return {"active": False, "flows": replay["flows"], "price": 0.,
                    **{measure: 0. for measure in required}}

        script_text = product.script_snapshot
        terms = product.market["user_params"]
        variant = None
        if gap_levels:
            terms = dict(terms)
            for name, rank, level in gap_levels:
                # Only this observation uses the shifted level. The replay still uses the original contract.
                levels = [terms[name]] * len(issuance.observations)
                levels[rank] = level
                terms[name] = levels
                declaration = f"PARAM {name}\n"
                if declaration not in script_text:
                    raise ValueError(f"Barrière non paramétrable dans le script : {name}.")
                script_text = script_text.replace(declaration, f"PARAM() {name} = 100%\n", 1)
            variant = VariantTerms(script=script_text, user_params=terms)

        horizon = yearfrac(asof, issuance.maturity)
        elapsed = yearfrac(product.strike_date, asof)
        state = replay["state"]
        simulation_state = {
            "index_offset": state["index"], "memo_init": state["memo"],
            "accum_init": state["accum"], "wof_min_init": state["wof_min"],
            "bof_max_init": state["bof_max"], "wof_max_init": state.get("wof_max"),
            "s_min_init": state["s_min"], "s_max_init": state["s_max"],
            "s_prev_init": state["s_prev"], "realvol_state_init": state["realvol_state"],
            "fix_state_init": state["fix_state"],
        }

        # A completely reused day need not recompile or replay its payoff.
        residual_script = None

        def price(spot_shift=0., vol_shift=0., rate_shift=0.):
            base_ratio = replay["ratio"] if pricing_spot is None else pricing_spot / product.strike_levels[ticker]
            ratio = base_ratio * (1. + spot_shift)
            context = self.context(ticker, volatility_asof or asof, horizon, ratio, note=True,
                                   vol_shift=volatility_shift + vol_shift, state=simulation_state, terms=terms,
                                   vol_floor=.01 if volatility_shift else -float("inf"), carry_asof=carry_asof or asof)
            context.maturity_payment_t = yearfrac(asof, product.payment_date)
            identity = ["exotic-mc", ticker, asof.isoformat(), script_text, product.frozen_schedule,
                        elapsed, state, context.to_dict(), rate_shift]

            def calculate():
                nonlocal residual_script
                if residual_script is None:
                    pricing_residual = residual if variant is None else None
                    if pricing_residual is None:
                        pricing_residual = self._exotic_replay(issuance, ticker, asof, past_days, past_spots, variant)
                    residual_script = pricing_residual.residual_script
                output = run_valuation(residual_script, context, dr=rate_shift)
                return {"price": output["price"], "ic95": output["ic95"]}

            return self.cache.get(identity, calculate)

        base = price()
        result = {"active": True, "flows": replay["flows"], **base}
        if "delta" in required or "gamma" in required:
            up = price(spot_shift=SPOT_BUMP)["price"]
            down = price(spot_shift=-SPOT_BUMP)["price"]
            if "delta" in required:
                result["delta"] = (up - down) / (2 * spot * SPOT_BUMP)
            result["gamma"] = (up + down - 2 * base["price"]) / (spot * SPOT_BUMP)**2
        if "vega" in required:
            result["vega"] = self._vega(price, ticker, volatility_asof or asof, volatility_shift,
                                        carry_asof=carry_asof or asof)
        if "dv01" in required:
            result["dv01"] = (price(rate_shift=RATE_BUMP)["price"] -
                              price(rate_shift=-RATE_BUMP)["price"]) / 2
        return result

    def cashflow_pv(self, amount, asof, payment, *, carry_asof=None, rate_shift=0.):
        carry = carry_asof or asof
        return deterministic_cashflow_pv(
            amount, yearfrac(asof, payment), r=self.short_rate(carry) + rate_shift,
            yield_curve=[[tenor, rate + rate_shift] for tenor, rate in self.rate_curve(carry)],
            funding_curve=self.funding_curves, funding_spread=self.market.issuer_spread,
        )

    def cash_rate(self, maturity):
        """Carry of the entered flat rate or curve, kept for studies without a dated ECB curve."""
        return _zero_rate(self.rate_curves, self.market.rate, maturity)

    def funding_spread(self, maturity):
        return _zero_rate(self.funding_curves, self.market.issuer_spread, maturity)

    def forward(self, ticker, asof, spot, maturity):
        level = self.dividend_yield(ticker, asof)
        q = _average_dividend(self.dividend_curve(level), level, maturity)
        rate = _zero_rate(self.rate_curve(asof), self.short_rate(asof), maturity)
        return spot * exp((rate - q) * maturity)

    def vanilla(self, contract, ticker, asof, spot, required=frozenset(), *, volatility_asof=None, volatility_shift=0.,
                carry_asof=None):
        horizon = yearfrac(asof, contract.expiry)
        if horizon <= 0:
            intrinsic = spot - contract.strike if contract.kind == "call" else contract.strike - spot
            return {"price": max(0., intrinsic), **dict.fromkeys(required, 0.)}
        if self.request.vanilla_engine == "bs" and self.market.rate_volatility:
            raise ValueError("Sélectionner Monte Carlo pour les options de couverture avec des taux Hull–White.")

        def price(spot_shift=0., vol_shift=0., rate_shift=0.):
            shifted_spot = spot * (1. + spot_shift)
            context = self.context(ticker, volatility_asof or asof, horizon, 1., note=False, vol_shift=volatility_shift + vol_shift,
                                   terms={"K": contract.strike / shifted_spot}, vol_floor=.01 if volatility_shift else -float("inf"),
                                   carry_asof=carry_asof or asof)
            engine = self.request.vanilla_engine
            identity = ["vanilla", ticker, asof.isoformat(), contract.expiry.isoformat(), contract.kind, engine,
                        shifted_spot, contract.strike, context.to_dict(), rate_shift]
            if engine == "bs":
                # Analytical prices are independent of Monte Carlo settings.
                for field in ("N", "seed", "steps_per_year", "antithetic"):
                    identity[-2].pop(field)

            def calculate():
                if engine == "mc":
                    output = run_valuation(VANILLA_SCRIPTS[contract.kind], context, dr=rate_shift)
                    return {"price": output["price"] * shifted_spot,
                            "ic95": [v * shifted_spot for v in output["ic95"]]}
                return self._black_option(contract, shifted_spot, horizon, rate_shift, context)

            return self.cache.get(identity, calculate)

        result = dict(price())
        if "delta" in required or "gamma" in required:
            up = price(spot_shift=SPOT_BUMP)["price"]
            down = price(spot_shift=-SPOT_BUMP)["price"]
            if "delta" in required:
                result["delta"] = (up - down) / (2 * spot * SPOT_BUMP)
            if "gamma" in required:
                result["gamma"] = (up + down - 2 * result["price"]) / (spot * SPOT_BUMP)**2
        if "vega" in required:
            result["vega"] = self._vega(price, ticker, volatility_asof or asof, volatility_shift,
                                        carry_asof=carry_asof or asof)
        if "dv01" in required:
            result["dv01"] = (price(rate_shift=RATE_BUMP)["price"] - price(rate_shift=-RATE_BUMP)["price"]) / 2
        return result

    def _black_option(self, contract, spot, horizon, rate_shift, context):
        # Read the carry from the context: it is what the cache identity holds.
        underlying = context.underlyings[0]
        discount_rate = _zero_rate(context.yield_curve, context.r, horizon) + rate_shift
        dividend = _average_dividend(underlying["dividend_curve"], underlying["q"], horizon)
        df = exp(-discount_rate * horizon)
        forward = spot * exp((discount_rate - dividend) * horizon)
        sigma = underlying["sigma"]
        if self.market.model == "localvol":
            surface = TermSSVISurface(underlying["vol_surface"])
            sigma = float(surface.implied_vol(contract.strike / forward, horizon))
        if self.market.model == "heston":
            from scipy.optimize import brentq

            call, _, _ = heston_prices(
                underlying, [horizon], [contract.strike / spot], discount_rate, dividend,
            )
            call = float(call[0, 0]) * spot
            put = call - df * (forward - contract.strike)
            otm_kind, otm_price = ("put", put) if contract.strike < forward else ("call", call)
            if otm_price <= 1e-10 * spot:
                return {"price": max(0., put if contract.kind == "put" else call), "implied_vol": None}
            sigma = brentq(
                lambda vol: black_price(forward, contract.strike, horizon, vol, df, otm_kind) - otm_price,
                .0001, 5.,
            )
        return {"price": black_price(forward, contract.strike, horizon, sigma, df, contract.kind),
                "implied_vol": sigma}
