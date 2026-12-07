"""Inputs and immutable market observations for a historical hedge study."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .schemas import validate_term_curve


class StudyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


EUROPEAN_OPTION_FAMILIES = frozenset({"call", "put", "straddle"})


class HedgeTerms(StudyInput):
    family: Literal["autocall_athena", "phoenix", "phoenix_memoire", "call", "put", "straddle"] = "autocall_athena"
    nominal: float = Field(1_000_000, gt=0, le=1e10)
    months: int = Field(24, ge=1, le=60)
    option_strike: float = Field(1., gt=0, le=3)
    observation_months: Literal[1, 3, 6, 12] = 3
    coupon: float = Field(.02, ge=0, le=1)
    autocall: float = Field(1, gt=0, le=3)
    protection: float = Field(.6, gt=0, le=1)
    coupon_barrier: float = Field(.7, gt=0, le=3)
    settlement_days: int = Field(3, ge=0, le=15)
    client_price: float | None = Field(1, gt=0, le=3)
    target_margin: float | None = Field(None, ge=0, le=1)
    distribution_fee: float = Field(.01, ge=0, le=1)

    @property
    def is_european_option(self):
        return self.family in EUROPEAN_OPTION_FAMILIES

    @property
    def barrier_levels(self):
        if self.is_european_option:
            return {}
        levels = {"recall": self.autocall}
        if self.family != "autocall_athena":
            levels["coupon"] = self.coupon_barrier
        levels["protection"] = self.protection
        return levels

    @model_validator(mode="after")
    def valid_terms(self):
        if not self.is_european_option:
            if self.months < 3:
                raise ValueError("La durée minimale d’un autocall est de trois mois.")
            if self.observation_months > self.months:
                raise ValueError("La fréquence d’observation dépasse la durée du produit.")
        if (self.client_price is None) == (self.target_margin is None):
            raise ValueError("Renseigner le prix client ou la marge cible.")
        return self


class HedgeMarket(StudyInput):
    model: Literal["constant", "heston", "localvol"] = "constant"
    volatility: float = Field(.22, ge=.02, le=1.5)
    rate: float = Field(.03, ge=-.2, le=.5)
    yield_curve: list[tuple[float, float]] = Field(default_factory=list, max_length=24)
    rate_volatility: float = Field(0, ge=0, le=.2)
    rate_mean_reversion: float = Field(.10, gt=0, le=5)
    rate_spot_correlation: float = Field(0, gt=-1, lt=1)
    dividend: float = Field(.02, ge=0, le=.25)
    dividend_decay: float = Field(0, ge=0, le=1)
    issuer_spread: float = Field(0, ge=0, le=.5)
    funding_curve: list[tuple[float, float]] = Field(default_factory=list, max_length=24)
    cash_spread: float = Field(0, ge=0, le=.5)
    borrow_rate: float = Field(0, ge=0, le=.5)
    smile_rho: float = Field(-.6, gt=-1, lt=1)
    smile_eta: float = Field(.45, ge=0, le=2)
    heston_long_vol: float = Field(.24, ge=.02, le=1.5)
    heston_kappa: float = Field(1.5, gt=0, le=10)
    heston_xi: float = Field(.35, ge=0, le=2)
    heston_rho: float = Field(-.65, gt=-1, lt=1)

    @model_validator(mode="after")
    def valid_curves(self):
        validate_term_curve([list(row) for row in self.yield_curve], "courbe de taux")
        validate_term_curve([list(row) for row in self.funding_curve], "courbe de funding")
        return self


OptionKind = Literal["put", "call"]
Ticker = Annotated[str, Field(min_length=1, max_length=30, pattern=r"^[A-Za-z0-9.^_=\-]+$")]


class OptionQuote(StudyInput):
    ticker: str = Field(min_length=1, max_length=30)
    date: date
    expiry: date
    strike: float = Field(gt=0)
    kind: OptionKind
    bid: float = Field(ge=0)
    ask: float = Field(gt=0)
    multiplier: float = Field(1, gt=0)

    @model_validator(mode="after")
    def tradable(self):
        if self.expiry <= self.date or self.bid > self.ask:
            raise ValueError("Cotation option invalide : vérifier échéance, bid et ask.")
        return self


class CashDividend(StudyInput):
    ticker: Ticker
    ex_date: date
    payment_date: date
    amount: float = Field(gt=0)

    @model_validator(mode="after")
    def valid_payment(self):
        if self.payment_date < self.ex_date:
            raise ValueError("La date de paiement précède le détachement du dividende.")
        return self


class EffectiveCashDividend(CashDividend):
    source: Literal["yahoo", "imported"]
    payment_date_estimated: bool = False


class TickerDividendYield(StudyInput):
    """Pricing yield entered for one underlying; it takes precedence over the trailing yield."""
    ticker: Ticker
    dividend: float = Field(ge=0, le=.25)


# The ECB publishes its euro area AAA zero curve from this date onwards.
ECB_CURVE_START = date(2004, 9, 6)


VolLevel = Annotated[float, Field(ge=.02, le=1.5)]
VSTOXX_UNDERLYINGS = frozenset({"^STOXX50E", "SX5E"})


class DatedVolatility(StudyInput):
    ticker: Ticker
    date: date
    level: VolLevel
    atm_nodes: list[tuple[Annotated[float, Field(gt=0, le=7)], VolLevel]] = Field(default_factory=list, max_length=24)
    smile_rho: float | None = Field(None, gt=-1, lt=1)
    smile_eta: float | None = Field(None, ge=0, le=2)
    heston_long_vol: VolLevel | None = None


BarrierKind = Literal["recall", "protection", "coupon"]


class BarrierGap(StudyInput):
    barrier: BarrierKind
    amount: float = Field(ge=0, lt=3)
    unit: Literal["strike_points", "relative"] = "strike_points"
    window_sessions: int = Field(5, ge=1, le=60)

    def shifted(self, level: float) -> float:
        return round(level * (1 - self.amount) if self.unit == "relative" else level - self.amount, 12)


class HedgeOptionStress(StudyInput):
    spot_move: float = Field(.15, gt=0, le=.90)
    vol_move: float = Field(.10, gt=0, le=.75)
    loss_limit: float = Field(.05, gt=0, le=10)


class HedgeVegaTarget(StudyInput):
    mode: Literal["fixed", "adaptive"] = "adaptive"
    window_sessions: int = Field(20, ge=5, le=90)
    trend_sessions: int = Field(5, ge=1, le=30)
    trend_threshold: float = Field(.02, gt=0, le=1)
    normal_keep: float = Field(.50, ge=0, le=1)
    favorable_keep: float = Field(.75, ge=0, le=1)
    adverse_keep: float = Field(.25, ge=0, le=1)
    vega_budget: float = Field(.02, ge=0, le=10)
    vol_shock: float = Field(.05, gt=0, le=.75)
    spot_shock: float = Field(.15, gt=0, le=.90)
    portfolio_loss_limit: float = Field(.05, ge=0, le=10)


class HedgeRule(StudyInput):
    name: str = Field(min_length=1, max_length=80)
    delta_days: int = Field(1, ge=0, le=60)
    delta_band_bp: float = Field(0, ge=0, le=10000)
    vega_days: int = Field(0, ge=0, le=60)
    vega_band_bp: float = Field(0, ge=0, le=10000)
    option_kind: OptionKind = "put"
    option_moneyness: float = Field(.90, ge=.4, le=1.6)
    option_strike_mode: Literal["fixed", "forward"] = "fixed"
    option_months: int = Field(6, ge=1, le=24)
    roll_days: int = Field(15, ge=1, le=60)
    option_notional_limit: float = Field(0, ge=0, le=10)
    option_stress: HedgeOptionStress | None = None
    vega_target: HedgeVegaTarget | None = None
    barrier_gaps: tuple[BarrierGap, ...] = Field(default=(), max_length=3)


def default_rules() -> list[HedgeRule]:
    return [HedgeRule(name="Produit seul", delta_days=0), HedgeRule(name="Delta quotidien"),
            HedgeRule(name="Delta hebdomadaire", delta_days=5, delta_band_bp=5),
            HedgeRule(name="Delta + vega", vega_days=5, vega_band_bp=1, option_strike_mode="forward"),
            HedgeRule(name="Vega seul", delta_days=0, vega_days=5, vega_band_bp=1, option_strike_mode="forward")]


class HedgeCosts(StudyInput):
    spot_half_spread_bp: float = Field(2, ge=0, le=1000)
    option_half_spread_pct: float = Field(2, ge=0, le=50)
    order_fee: float = Field(0, ge=0, le=1e5)
    option_slippage_pct: float = Field(0, ge=0, le=50)
    spot_lot: float = Field(1, gt=0, le=1e5)
    synthetic_option_multiplier: float = Field(1, gt=0, le=1e5)
    max_option_contracts: int = Field(100_000, ge=1, le=1_000_000)


class HedgeSearch(StudyInput):
    budget_bp: float = Field(100, gt=0, le=10000)
    tail_fraction: float = Field(.20, gt=0, le=.5)
    train_min: int = Field(6, ge=3, le=24)
    holdout_tickers: list[str] = Field(default_factory=list, max_length=5)
    objective: Literal["drawdown", "terminal"] = "drawdown"
    max_drawdown_bp: float = Field(0, ge=0)
    max_day_loss_bp: float = Field(0, ge=0)
    max_delta_bp: float = Field(0, ge=0)
    max_vega_bp: float = Field(0, ge=0)
    require_no_refusals: bool = False
    require_executable_options: bool = False
    validation_horizon_days: int | None = Field(None, ge=10, le=365)


class HedgeStudyRequest(StudyInput):
    label: str = Field("Étude de couverture", min_length=1, max_length=100)
    tickers: list[Ticker] = Field(min_length=1, max_length=6)
    launches: list[date] = Field(min_length=1, max_length=36)
    end_date: date
    terms: HedgeTerms = Field(default_factory=HedgeTerms)
    market: HedgeMarket = Field(default_factory=HedgeMarket)
    rules: list[HedgeRule] = Field(default_factory=default_rules, min_length=1, max_length=10)
    costs: HedgeCosts = Field(default_factory=HedgeCosts)
    vanilla_engine: Literal["bs", "mc"] = "bs"
    option_execution: Literal["synthetic", "quotes"] = "synthetic"
    review_delta_after_option: bool = False
    option_quotes: list[OptionQuote] = Field(default_factory=list, max_length=80_000)
    cash_dividends: list[CashDividend] = Field(default_factory=list, max_length=2000)
    cash_dividend_source: Literal["manual", "yahoo"] = "manual"
    # Desk conventions. The defaults replay archived studies unchanged; the screens send the desk ones.
    fixing_execution: bool = False
    rates_source: Literal["manual", "ecb"] = "manual"
    funding_convention: Literal["ois", "ftp"] = "ois"
    dividend_yield_source: Literal["manual", "trailing"] = "manual"
    ticker_dividends: list[TickerDividendYield] = Field(default_factory=list, max_length=6)
    index_hedge: Literal["spot", "synthetic_future"] = "spot"
    # A backtest campaign also replays its issuances as one netted book; archived studies did not.
    book: bool = False
    dated_volatility: list[DatedVolatility] = Field(default_factory=list, max_length=15_000)
    volatility_source: Literal["manual", "imported", "vstoxx", "realized", "pricer"] | None = None
    compute_dv01: bool = False
    compute_fixing_stress: bool = False
    compute_pnl_explain: bool = False
    paths: int = Field(4096, ge=1024, le=32768)
    grid: Literal[52, 104, 208] = 104
    seed: int = Field(42, ge=0, le=2**32-1)
    mode: Literal["backtest", "solve", "launch"] = "backtest"
    search: HedgeSearch = Field(default_factory=HedgeSearch)
    parent_id: int | None = Field(None, gt=0)
    reuse_market: bool = True

    @property
    def selected_volatility_source(self):
        return self.volatility_source or ("imported" if self.dated_volatility else "manual")

    @model_validator(mode="after")
    def valid_study(self):
        if len({s.upper() for s in self.tickers}) != len(self.tickers) or len(set(self.launches)) != len(self.launches):
            raise ValueError("Les sous-jacents et les dates de lancement doivent être distincts.")
        if len({r.name.strip() for r in self.rules}) != len(self.rules) or any(not r.name.strip() for r in self.rules):
            raise ValueError("Chaque règle doit avoir un nom distinct.")
        levels = self.terms.barrier_levels
        for rule in self.rules:
            if len({gap.barrier for gap in rule.barrier_gaps}) != len(rule.barrier_gaps):
                raise ValueError("Renseigner au plus un gap par barrière et par règle.")
            for gap in rule.barrier_gaps:
                level = levels.get(gap.barrier)
                if level is None:
                    raise ValueError("La barrière ciblée par le gap est absente de ce produit.")
                if gap.amount and not rule.delta_days:
                    raise ValueError("Activer la couverture delta pour utiliser un gap de barrière.")
                if gap.amount and not 0 < gap.shifted(level) < level:
                    raise ValueError("Le seuil gappé doit être strictement positif et inférieur à la barrière.")
        if max(self.launches) > self.end_date or (self.end_date - min(self.launches)).days > 365 * 18:
            raise ValueError("Vérifier la date d’arrêté et la fenêtre historique (18 ans maximum).")
        if self.option_execution == "quotes" and not self.option_quotes and (
                self.mode == "solve" or (self.mode == "backtest" and any(rule.vega_days for rule in self.rules))):
            raise ValueError("Importer les cotations bid/ask pour le mode historique.")
        if len({(row.ticker.upper(), row.date) for row in self.dated_volatility}) != len(self.dated_volatility):
            raise ValueError("Une seule surface par sous-jacent et par date.")
        symbols = {ticker.upper() for ticker in self.tickers}
        if self.volatility_source == "vstoxx" and not symbols <= VSTOXX_UNDERLYINGS:
            raise ValueError("Le VSTOXX est réservé aux études sur l’Euro Stoxx 50.")
        if self.volatility_source == "imported":
            imported = {row.ticker.upper() for row in self.dated_volatility
                        if min(self.launches) <= row.date <= self.end_date}
            missing = symbols - imported
            if missing:
                raise ValueError("Importer des volatilités sur la période pour : " + ", ".join(sorted(missing)) + ".")
        if len({(row.ticker.upper(), row.ex_date, row.payment_date) for row in self.cash_dividends}) != len(self.cash_dividends):
            raise ValueError("Agréger les dividendes d’un titre de mêmes dates de détachement et de paiement.")
        if not {s.upper() for s in self.search.holdout_tickers} <= {s.upper() for s in self.tickers}:
            raise ValueError("Les titres réservés doivent appartenir à l’univers de l’étude.")
        overrides = [row.ticker.upper() for row in self.ticker_dividends]
        if len(set(overrides)) != len(overrides) or not set(overrides) <= symbols:
            raise ValueError("Saisir au plus un rendement de dividende par sous-jacent de l’étude.")
        if self.dividend_yield_source == "trailing" and self.cash_dividend_source != "yahoo":
            raise ValueError("Le rendement glissant se lit dans les détachements Yahoo : "
                             "encaisser aussi les dividendes de la couverture depuis Yahoo.")
        if self.rates_source == "ecb":
            if self.market.yield_curve:
                raise ValueError("La courbe BCE datée remplace la courbe de taux saisie : vider cette dernière.")
            if min(self.launches) < ECB_CURVE_START:
                raise ValueError("La courbe AAA de la BCE n’est publiée que depuis le 06/09/2004.")
        return self
