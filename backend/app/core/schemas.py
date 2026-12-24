from .simulation_grid import GridFrequency
import math

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator
from typing import Optional, List, Dict, Any, Literal, TYPE_CHECKING
from datetime import date

if TYPE_CHECKING:
    from .official_history import OfficialHistory

from .compute_budget import (
    MAX_MATURITY_YEARS,
    MAX_SCRIPT_CHARS,
    MAX_UNDERLYINGS,
)
from .payscript.models import MODELS
from .payscript.mtf_diagnostics import PhysicalProjection
from .curve_origins import CurveOrigin


MIN_RATE = -0.25
MAX_RATE = 1.0


def validate_term_curve(curve: List[List[float]], label: str) -> List[List[float]]:
    previous_maturity = -math.inf
    normalized: List[List[float]] = []
    for node in curve:
        if len(node) != 2:
            raise ValueError(f"Chaque nœud de {label} doit contenir [maturité, taux].")
        maturity, rate = float(node[0]), float(node[1])
        if not (math.isfinite(maturity) and math.isfinite(rate)):
            raise ValueError(f"La {label} contient une valeur non finie.")
        if maturity <= 0:
            raise ValueError(f"Les maturités de la {label} doivent être strictement positives.")
        if maturity <= previous_maturity:
            raise ValueError(f"Les maturités de la {label} doivent être strictement croissantes.")
        if not MIN_RATE <= rate <= MAX_RATE:
            raise ValueError(
                f"Les taux de la {label} doivent être compris entre "
                f"{MIN_RATE:.0%} et {MAX_RATE:.0%}."
            )
        normalized.append([maturity, rate])
        previous_maturity = maturity
    return normalized


def validate_correlation_matrix(matrix: List[List[float]], n: int) -> List[List[float]]:
    """Validate the matrix contract without hiding a legitimate PSD repair.

    Symmetry, unit diagonal and coefficient bounds are input invariants. Positive
    semidefiniteness is deliberately left to the pricing engine: a small
    near-PSD projection is an accepted numerical operation and is disclosed in
    the pricing response; a material repair is rejected there.
    """
    if len(matrix) != n or any(len(row) != n for row in matrix):
        raise ValueError(
            f"La matrice de corrélation doit être carrée de dimension {n}×{n}."
        )
    normalized = [[float(value) for value in row] for row in matrix]
    for i, row in enumerate(normalized):
        for j, value in enumerate(row):
            if not math.isfinite(value):
                raise ValueError("La matrice de corrélation contient une valeur non finie.")
            if not -1.0 <= value <= 1.0:
                raise ValueError("Les corrélations doivent être comprises entre -1 et 1.")
            if i == j and abs(value - 1.0) > 1e-10:
                raise ValueError("La diagonale de la matrice de corrélation doit être égale à 1.")
            if j < i and abs(value - normalized[j][i]) > 1e-10:
                raise ValueError("La matrice de corrélation doit être symétrique.")
    return normalized


class VolatilitySurfaceParams(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra='forbid')
    version: int = Field(default=1, ge=1, le=1)
    profile: str = Field(default='equity', pattern='^(equity|index|custom)$')
    mode: str = Field(default='automatic', pattern='^(automatic|manual)$')
    rho: float = Field(ge=-.99, le=.99)
    eta: float = Field(ge=0, le=3)
    shape_scale: float = Field(default=.04, gt=0, le=10)
    max_expiry: float = Field(default=10, gt=0, le=MAX_MATURITY_YEARS)
    atm_nodes: List[List[float]] = Field(min_length=1, max_length=20)
    wing_nodes: list[tuple[float, float]] | None = Field(
        default=None, min_length=1, max_length=64, exclude_if=lambda value: value is None)
    atm_scenario: Literal['flat', 'contango', 'backwardation', 'hump', 'custom'] | None = Field(
        default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def validate_surface(self):
        from .volatility_surface import TermSSVISurface
        TermSSVISurface(self.model_dump())
        if self.atm_scenario is not None and (
            self.max_expiry < 10 or [node[0] for node in self.atm_nodes] != list(range(1, 11))
        ):
            raise ValueError('Une courbe ATM par scénario requiert les dix piliers annuels de 1 à 10 ans.')
        return self


class UnderlyingParams(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    name: str = "Underlying"
    ticker: str = ""
    ccy: str = "EUR"
    spot0: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    sigma: float = Field(default=0.20, ge=0.0, le=10.0)
    q: float = Field(default=0.02, ge=0.0, le=2.0)
    # Optional piecewise-constant annual dividend-yield curve. Each node is
    # [bucket_end_years, annual_yield] in engine units (0.02 = 2%). The scalar
    # q remains the first-year / legacy flat assumption; an empty curve keeps
    # the historical pricing path exactly unchanged.
    dividend_curve: List[List[float]] = Field(default_factory=list)
    dividend_decay: float = Field(default=0.0, ge=0.0, le=1.0)
    sigma_fx: float = Field(default=0.0, ge=0.0, le=10.0)
    rho_sfx: float = Field(default=0.0, ge=-1.0, le=1.0)
    ccyh: float = 0.0
    # Cross-currency treatment, see payscript/fx_overlay.py. None keeps the
    # historical drift (deal rate + ccyh - rho*sigma*sigma_fx) for every
    # product saved before quanto/compo existed. r_ccy is the flat risk-free
    # rate of the asset's own currency, required by both modes.
    fx_mode: Literal['quanto', 'compo'] | None = Field(default=None, exclude_if=lambda value: value is None)
    r_ccy: float | None = Field(default=None, ge=-0.05, le=0.5, exclude_if=lambda value: value is None)
    # Zero curve of the asset's own currency, [[maturity_years, zero_rate]] in
    # engine units, same format and validation as the deal's yield_curve. Empty
    # keeps the flat r_ccy, which then also serves as the fallback rate.
    ccy_curve: List[List[float]] = Field(default_factory=list, max_length=64,
                                         exclude_if=lambda value: not value)

    @field_validator('ccy_curve')
    @classmethod
    def validate_ccy_curve(cls, curve):
        return validate_term_curve(curve, "courbe de taux de la devise du sous-jacent")

    @field_validator('fx_mode', mode='before')
    @classmethod
    def blank_fx_mode_is_historical(cls, value):
        # The Pricer's « Historique » choice is an empty string.
        return value or None
    # Heston
    v0: float = 0.04
    kappa: float = 2.0
    theta: float = 0.04
    xi: float = 0.35
    rho_h: float = Field(default=-0.70, ge=-1.0, le=1.0)
    rho_rS: float = Field(default=0.0, ge=-1.0, le=1.0)
    # Share of the spot correlation carried by this asset's stochastic-vol leg
    # (Heston/LSV variance, SABR alpha): two legs correlate at sqrt(s_i s_j) rho_ij,
    # see payscript.diffusion.vol_leg_factor. 1 moves two vols like their spots,
    # 0 is the independent leg used before 07/12/2026. Left out of the payload at 1.
    vol_corr_share: float = Field(default=1.0, ge=0.0, le=1.0,
                                  exclude_if=lambda value: value == 1.0)
    # SABR
    alpha: float = 0.20
    beta: float = Field(default=0.50, ge=0.0, le=1.0)
    rho: float = Field(default=-0.30, ge=-1.0, le=1.0)
    nu: float = 0.40
    # Dupire local vol
    skew: float = 0.0
    curvature: float = 0.0
    # Forward-moneyness SSVI assumption, in engine fractions at every boundary.
    # None retains the legacy model path for saved/API products.
    vol_surface: VolatilitySurfaceParams | None = None
    asset_class: str = Field(default='unknown', pattern='^(equity|index|unknown)$')
    smile_parameter_mode: str = Field(default='automatic', pattern='^(automatic|manual)$')
    calibration_evidence: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    market_data: dict | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator('calibration_evidence')
    @classmethod
    def finite_calibration_evidence(cls, evidence):
        import json
        if evidence is not None:
            try:
                json.dumps(evidence, allow_nan=False)
            except (ValueError, TypeError) as exc:
                raise ValueError('Preuve de calibration non finie ou non sérialisable.') from exc
        return evidence

    @model_validator(mode='after')
    def validate_market_provenance(self):
        if not self.market_data:
            self.market_data = None
            return self
        import json
        from copy import deepcopy
        data = deepcopy(self.market_data)
        try:
            json.dumps(data, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError('Provenance de marché non finie ou non sérialisable.') from exc
        references = data.get('references', {})
        if not isinstance(references, dict):
            raise ValueError('Les références de marché doivent être un objet.')
        overrides = {}
        for field in ('sigma', 'q'):
            reference = references.get(field)
            if reference is None:
                continue
            if not isinstance(reference, dict) or reference.get('unit') != 'fraction':
                raise ValueError('Les références sigma/q sont exprimées en fraction.')
            source = reference.get('value')
            applied = reference.get('applied_value', source)
            if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in (source, applied)):
                raise ValueError('Valeur de référence de marché invalide.')
            if not isinstance(reference.get('ticker', self.ticker), str):
                raise ValueError('Ticker de référence de marché invalide.')
            used = getattr(self, field)
            if used != applied or reference.get('ticker', self.ticker).upper() != self.ticker.upper():
                overrides[field] = used
        data.update(version=1, references=references, overrides=overrides,
                    effective={'sigma': self.sigma, 'q': self.q, 'dividend_curve': self.dividend_curve},
                    source_attestation='CLIENT_DECLARED_REFERENCE')
        self.market_data = data
        return self

    @field_validator("dividend_curve")
    @classmethod
    def validate_dividend_curve(cls, curve: List[List[float]]) -> List[List[float]]:
        from .payscript.local_vol import _validate_dividend_curve

        return _validate_dividend_curve(curve)


class PricingRequest(BaseModel):
    steps_per_year: GridFrequency = 52

    model_config = ConfigDict(allow_inf_nan=False)

    script: str = Field(max_length=MAX_SCRIPT_CHARS)
    underlyings: List[UnderlyingParams] = Field(min_length=1, max_length=MAX_UNDERLYINGS)
    corr_matrix: List[List[float]]
    r: float = Field(default=0.03, ge=MIN_RATE, le=MAX_RATE)
    T: float = Field(default=3.0, gt=0.0, le=MAX_MATURITY_YEARS)
    N: int = Field(default=20000, ge=1000, le=200000)
    seed: int = 42
    model: str = Field(default="constant", pattern=f"^({'|'.join(MODELS)})$")
    antithetic: bool = True
    user_params: Dict[str, Any] = {}
    compute_greeks: bool = False
    selected_greeks: List[str] = ["delta", "gamma", "vega", "theta", "rho"]
    yield_curve: List[List[float]] = []
    curve_origin: Optional[CurveOrigin] = None
    # Spread emetteur : il n'entre QUE dans l'actualisation, jamais dans le
    # drift. La courbe par piliers l'emporte sur le niveau plat quand elle est
    # fournie. Voir engine._funding_df_arr.
    funding_curve: List[List[float]] = []
    funding_spread: float = Field(default=0.0, ge=-0.05, le=0.50)
    sigma_r: float = Field(default=0.0, ge=0.0, le=0.10)
    a_r: float = Field(default=0.0, ge=0.0, le=2.0)
    # Barrier monitoring: "weekly" (extrema at the weekly grid steps, historic
    # behaviour) or "continuous" (Brownian-bridge within-step extrema — WOF_MIN/
    # S_MIN/BOF_MAX then reflect the continuous path, raising KI probability).
    barrier_monitoring: str = Field(default="weekly", pattern="^(weekly|continuous)$")
    # CONSTAT values, keyed by name — see core/payscript/parser.resolve_constats.
    # Empty dict is a no-op (the common/simple-mode case: no AT<ConstatName>:).
    constats: Dict[str, Any] = {}
    # Calendrier contractuel déjà résolu d'un Product conservé. Le script reste
    # parsé et validé ; seul le recalcul implicite des dates est évité.
    frozen_schedule: Optional[Dict[str, Any]] = None

    @field_validator("seed", mode="before")
    @classmethod
    def fixed_monte_carlo_seed(cls, _value) -> int:
        """Desk convention: every pricing run uses the global seed 42."""
        return 42
    # Date the calendar's year-fractions are measured from — the product's own
    # t=0, i.e. its value date. None keeps the historic default (today), which
    # is only right for a same-day settlement. Callers that know the value date
    # must send it: api/deals.py already anchors a booked deal's replay on
    # deal.value_date, so a pre-trade price left on today's anchor resolves the
    # same calendar into different year fractions than the very same deal once
    # booked — the two prices then differ for no economic reason.
    anchor: Optional[date] = None
    # Settlement currency: names the business-day calendar the CONSTAT dates are
    # rolled onto and the settlement lags counted in. None leaves every date raw
    # and every flow paid at its observation.
    settlement_ccy: Optional[str] = None
    # The product's own payment date — when the final redemption's cash moves.
    # From the term sheet, never derived from a fixing. None pays at maturity.
    payment_date: Optional[date] = None
    # Contractual maturity label retained by Product. The engine horizon stays
    # `T`; when both are supplied their consistency is an API responsibility.
    maturity_date: Optional[date] = None
    # Where the initial level is fixed, and therefore where the diffusion
    # starts. When given it becomes the time axis' origin, in place of `anchor`.
    strike_date: Optional[date] = None
    # When the cash is exchanged between counterparties. The quoted price is the
    # amount that moves on that date, so it is the date the PV is expressed at.
    value_date: Optional[date] = None

    @field_validator("yield_curve")
    @classmethod
    def validate_yield_curve(cls, curve: List[List[float]]) -> List[List[float]]:
        return validate_term_curve(curve, "courbe de taux")

    @field_validator("funding_curve")
    @classmethod
    def validate_funding_curve(cls, curve: List[List[float]]) -> List[List[float]]:
        return validate_term_curve(curve, "courbe de funding")

    @model_validator(mode="after")
    def validate_correlation(self):
        self.corr_matrix = validate_correlation_matrix(self.corr_matrix, len(self.underlyings))
        return self


class PricingResponse(BaseModel):
    steps_per_year: GridFrequency = 52
    time_axis: Optional[Dict[str, Any]] = None
    curve_conventions: Optional[Dict[str, Any]] = None
    price: float
    ic95: List[float]
    median: float
    var5: float
    prob_gt100: float
    payoffs: List[float]
    flux_table: Dict[str, Any]
    greeks: Dict[str, Any]
    elapsed_ms: float
    n_paths: int
    n_eff: int
    status: str = "ok"
    errors: Optional[str] = None
    # Actual simulation horizon used — may exceed the requested T if the
    # script's (possibly CONSTAT-resolved) event dates run past it.
    # See core/payscript/parser.effective_T_max.
    t_max_effective: float = 0.0
    fugit: Optional[float] = None
    # Ce qu'une fenêtre de constatation a réellement pesé : points de grille
    # retenus contre points demandés, par constatation. Une alerte générique se
    # clique sans lire ; un décompte se lit — et c'est la seule façon de voir
    # qu'une fenêtre trop courte pour la grille hebdomadaire n'a pas moyenné.
    constatation_windows: Optional[List[Dict[str, Any]]] = None
    # L'échéancier contractuel résolu — la MÊME structure que celle figée au
    # booking (Deal.schedule_json). L'aperçu pré-trade et le deal booké
    # montrent donc le même objet, ce qui est le seul moyen que l'écran ne
    # raconte pas deux histoires selon qu'on a cliqué « Booker » ou non.
    schedule: Optional[Dict[str, Any]] = None
    calculation_budget: Optional[Dict[str, Any]] = None
    # Validated server-side inputs and their canonical fingerprint.  The
    # booking endpoint rebuilds its market snapshot from this receipt instead
    # of trusting a second, manually assembled Vue representation.
    pricing_receipt: Optional[Dict[str, Any]] = None
    corr_repair: Optional[Dict[str, Any]] = None
    barrier_monitoring: str = "weekly"
    barrier_monitoring_note: Optional[str] = None
    barrier_monitoring_details: Optional[Dict[str, Any]] = None
    # SABR, Local Vol or LSV on the 52-step grid: the discretisation bias the
    # validation of 18/11/2026 measured, said with the price.
    grid_notice: Optional[str] = None
    local_vol_wings: Optional[List[Dict[str, Any]]] = None
    surface_context: Optional[Dict[str, Any]] = None
    lsv_calibration: Optional[Dict[str, Any]] = None
    lsv_frozen_leverage: Optional[bool] = None
    lsv_limits: Optional[List[Dict[str, Any]]] = None


class ParseRequest(BaseModel):
    script: str


class ParseResponse(BaseModel):
    ok: bool
    underlying: str | None = None
    initial_fixing: str | None = None
    params: List[Dict[str, Any]]
    constats: List[Dict[str, Any]] = []
    events_count: int
    has_stop: bool = False
    has_maturity_event: bool = False
    # Literal observation dates of `AT 1, 2, 3:` blocks, in years from the
    # strike. CONSTAT dates are not known at parse time and never appear here.
    at_dates: List[float] = []
    # M_-prefixed PARAMs and how the script compares them — see
    # payscript/parser._analyze_monitors. [{name, observable, direction}].
    monitors: List[Dict[str, Any]] = []
    errors: Optional[str] = None


# ── Analytics request/response models ──────────────────────────────

class VariantOverrides(BaseModel):
    """Les termes d'un avenant — ce qui remplace le parent à partir d'aujourd'hui.

    Déclaré ici plutôt que dans l'API pour que le prix ET les analytiques
    puissent le porter : une variante que seul le prix connaîtrait ferait
    décrire au profil de payoff et aux probabilités le produit d'ORIGINE, sous
    un prix d'avenant. C'est précisément l'écart qu'on a passé la session à
    fermer partout ailleurs."""
    script: Optional[str] = None
    user_params: Optional[Dict[str, Any]] = None
    constats: Optional[Dict[str, Any]] = None
    mode: str = "avenant"


class AnalysisBase(BaseModel):
    steps_per_year: GridFrequency = 52

    """Shared fields for profile / paths / proba / backtest / mtf requests."""
    model_config = ConfigDict(allow_inf_nan=False)

    script: str = Field(max_length=MAX_SCRIPT_CHARS)
    underlyings: List[UnderlyingParams] = Field(min_length=1, max_length=MAX_UNDERLYINGS)
    corr_matrix: List[List[float]]
    r: float = Field(default=0.03, ge=MIN_RATE, le=MAX_RATE)
    T: float = Field(default=3.0, gt=0.0, le=MAX_MATURITY_YEARS)
    seed: int = 42
    antithetic: bool = True

    @field_validator('seed', mode='before')
    @classmethod
    def fixed_monte_carlo_seed(cls, _value):
        return 42
    model: str = Field(default="constant", pattern=f"^({'|'.join(MODELS)})$")
    user_params: Dict[str, Any] = {}
    yield_curve: List[List[float]] = []
    curve_origin: Optional[CurveOrigin] = None
    sigma_r: float = Field(default=0.0, ge=0.0, le=0.10)
    a_r: float = Field(default=0.0, ge=0.0, le=2.0)
    barrier_monitoring: str = Field(default="weekly", pattern="^(weekly|continuous)$")
    constats: Dict[str, Any] = {}
    frozen_schedule: Optional[Dict[str, Any]] = None
    # See PricingRequest.anchor — every analytic derived from a script must
    # resolve its calendar the same way the price did, or the profile/probas/
    # stress grid describe a product on a different schedule than the one priced.
    anchor: Optional[date] = None
    # Le reste du contexte de marché, pour la meme raison. Il manquait ici : un
    # CONSTAT portant un decalage de reglement faisait echouer TOUTES les
    # analytiques (profil, chemins, probas, MtF, backtest, solveur, grille,
    # scenarios) avec « un decalage de reglement suppose un calendrier », alors
    # que le prix, lui, passait. Sans devise, resolve_constats n'a aucun
    # calendrier de jours ouvres sur lequel compter le decalage.
    settlement_ccy: Optional[str] = None
    # Avenant : les termes qui ne valent que pour la vie restante. Portés ici
    # pour que le profil, les chemins, les probabilités et le MtF décrivent la
    # MÊME variante que le prix.
    variant: Optional[VariantOverrides] = None
    strike_date: Optional[date] = None
    value_date: Optional[date] = None
    payment_date: Optional[date] = None
    # Postérieure au strike, l'analytique se calcule sur la VIE RESTANTE, avec
    # l'état du passé injecté — comme le prix. Sans elle, une note dont le
    # worst-of est à 34 % du strike était analysée comme si on l'émettait
    # aujourd'hui à 100 %.
    valuation_date: Optional[date] = None
    maturity_date: Optional[date] = None
    # Spread emetteur : une analytique qui l'ignore décrit un produit moins
    # risque que celui qu'on price.
    funding_curve: List[List[float]] = []
    funding_spread: float = Field(default=0.0, ge=-0.05, le=0.50)

    @field_validator("yield_curve")
    @classmethod
    def validate_yield_curve(cls, curve: List[List[float]]) -> List[List[float]]:
        return validate_term_curve(curve, "courbe de taux")

    @field_validator("funding_curve")
    @classmethod
    def validate_funding_curve(cls, curve: List[List[float]]) -> List[List[float]]:
        return validate_term_curve(curve, "courbe de funding")

    @model_validator(mode="after")
    def validate_correlation(self):
        self.corr_matrix = validate_correlation_matrix(self.corr_matrix, len(self.underlyings))
        return self


class ProfileRequest(AnalysisBase):
    pass


class PathsRequest(AnalysisBase):
    N_stat: int = Field(default=500, ge=50, le=5000)
    N_display: int = Field(default=50, ge=10, le=200)


class ProbaRequest(AnalysisBase):
    N: int = Field(default=5000, ge=1000, le=20000)


class BacktestRequest(AnalysisBase):
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    history_mode: str = Field(default="following", pattern="^(following|strict)$")
    max_delay_days: int = Field(default=10, ge=0, le=31)
    freq: int = Field(default=21, ge=1, le=252)
    invest_pct: float = Field(default=100.0, gt=0, le=200)
    rf_rate: float = 2.0


class BacktestCompareRequest(BaseModel):
    """Underlying comparator — backtest the same script against a pool of
    candidate underlyings, one at a time, then (if basket_size > 1) against
    combinations drawn from the best `shortlist_n` single performers only —
    testing every C(N, basket_size) combination is combinatorially
    infeasible for any non-trivial candidate pool."""
    model_config = ConfigDict(allow_inf_nan=False)

    script: str = Field(max_length=MAX_SCRIPT_CHARS)
    candidates: List[UnderlyingParams] = Field(min_length=1, max_length=MAX_UNDERLYINGS)
    r: float = Field(default=0.03, ge=MIN_RATE, le=MAX_RATE)
    T: float = Field(default=3.0, gt=0.0, le=MAX_MATURITY_YEARS)
    model: str = Field(default="constant", pattern=f"^({'|'.join(MODELS)})$")
    user_params: Dict[str, Any] = {}
    constats: Dict[str, Any] = {}
    anchor: Optional[date] = None   # see PricingRequest.anchor
    basket_size: int = Field(default=1, ge=1, le=5)
    shortlist_n: int = Field(default=8, ge=2, le=20)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    history_mode: str = Field(default="following", pattern="^(following|strict)$")
    max_delay_days: int = Field(default=10, ge=0, le=31)
    strike_date: Optional[date] = None
    value_date: Optional[date] = None
    payment_date: Optional[date] = None
    settlement_ccy: Optional[str] = None
    freq: int = Field(default=21, ge=1, le=252)
    invest_pct: float = Field(default=100.0, gt=0, le=200)
    rf_rate: float = 2.0


class BacktestCompareDetailRequest(BaseModel):
    comparison: BacktestCompareRequest
    tickers: List[str] = Field(min_length=1, max_length=5)
    history_hash: str = Field(pattern='^[0-9a-f]{64}$')


class MtfRequest(AnalysisBase):
    """Mark-to-Future — nested Monte Carlo. main_price is the t=0 fair price
    (% of notional, from a prior /price call), used as the P(MTM >= P0) threshold."""
    mtm_dates: Optional[List[float]] = Field(default=None, min_length=1, max_length=400)
    main_price: float
    pricer_receipt: Optional[Dict[str, Any]] = None
    grid_mode: Literal['aligned_pricing_grid', 'independent_projection_grid'] | None = None
    engine_mode: Literal["auto", "legacy_full_grid_mc", "exact_event_gbm", "analytical_repricing"] | None = None
    reference_paths: Optional[int] = Field(default=None, ge=1000, le=200000)
    gbm_atm_curve: bool = False
    indicative_heston: bool = False
    inner_rng: Literal["legacy_chunk_v1", "scenario_v1"] = "legacy_chunk_v1"
    n_outer: int = Field(default=200, ge=20, le=50000)
    n_inner: int = Field(default=500, ge=50, le=5000)
    n_dates: int = Field(default=5, ge=2, le=20)
    seed: int = Field(default=42, ge=0, le=2**32 - 1, strict=True)
    deal_id: Optional[int] = Field(default=None, gt=0)
    deal_contract_version: Optional[int] = Field(default=None, gt=0)
    product_id: Optional[int] = Field(default=None, gt=0)
    product_terms_version: Optional[int] = Field(default=None, gt=0)
    projection_measure: Literal["Q/Q", "P/Q"] = "Q/Q"
    physical_projection: PhysicalProjection | None = None
    _booked_history: 'tuple[OfficialHistory, str] | None' = PrivateAttr(default=None)

    @field_validator('seed', mode='before')
    @classmethod
    def fixed_monte_carlo_seed(cls, value):
        # MtF retains the requested seed for replay. Other analyses still fix it to 42.
        return value

    @model_validator(mode="after")
    def validate_deal_reference(self):
        if self.inner_rng == "scenario_v1" and self.reference_paths is None:
            raise ValueError("Les tirages par scénario exigent un prix initial recalculé par modèle.")
        if self.inner_rng == "legacy_chunk_v1" and (self.n_outer > 2000 or self.n_dates > 12):
            raise ValueError("Au-delà de 2 000 scénarios ou 12 dates, sélectionnez les tirages par scénario.")
        if self.grid_mode is not None and self.reference_paths is None:
            raise ValueError("La sélection de grille exige un prix initial recalculé par modèle.")
        if self.engine_mode is not None and self.reference_paths is None:
            raise ValueError("La sélection du moteur exige un prix initial recalculé par modèle.")
        if (self.physical_projection is not None) != (self.projection_measure == "P/Q"):
            raise ValueError("Le mode P/Q exige une hypothèse économique par sous-jacent.")
        if self.projection_measure == "P/Q" and self.reference_paths is None:
            raise ValueError("Le mode P/Q exige un prix initial recalculé sous Q.")
        if self.deal_id is None and self.deal_contract_version is not None:
            raise ValueError("La version contractuelle doit être associée à un deal.")
        if self.product_id is not None or self.product_terms_version is not None:
            if None in (self.deal_id, self.deal_contract_version, self.product_id, self.product_terms_version):
                raise ValueError("La référence Product exige le deal, sa version contractuelle et la version des termes Product.")
        if self.deal_id is not None and not (
            self.strike_date and self.value_date and self.maturity_date and self.settlement_ccy
        ):
            raise ValueError("Le Mark to Future d’un deal booké exige ses dates contractuelles et sa devise.")
        return self


class MtfComparisonRequest(BaseModel):
    a: MtfRequest
    b: MtfRequest


from .ai_contract import AiOptions


class ScriptGenerateRequest(AiOptions):
    """Assistant de scripting : une description en français -> un script PayScript.

    Le modèle écrit une STRUCTURE. Il ne price pas et ne fixe aucun niveau que
    l'utilisateur n'a pas donné — le moteur Monte-Carlo reste seul juge du prix.
    `underlyings` / `r` / `T` ne servent qu'au contexte du prompt et au pricing
    de contrôle qui vérifie que le script produit tourne vraiment."""
    description: str = Field(min_length=3, max_length=4000)
    model_config = ConfigDict(allow_inf_nan=False)

    underlyings: List[UnderlyingParams] = Field(default_factory=list, max_length=MAX_UNDERLYINGS)
    corr_matrix: List[List[float]] = []
    r: float = 0.03
    T: Optional[float] = Field(default=None, gt=0.0, le=MAX_MATURITY_YEARS)
    user_params: Dict[str, Any] = {}
    # Affinage : repart du script courant au lieu de tout réécrire.
    current_script: str = Field(default="", max_length=MAX_SCRIPT_CHARS)
    refine: bool = False


class MtfDrilldownRequest(MtfRequest):
    """Explication détaillée de quelques scénarios à UNE date de l'éventail MTF.

    n_outer / n_inner / n_dates / seed doivent reprendre ceux du run à expliquer :
    ils fixent les tirages (le rang de la date indexe le RNG interne), donc c'est
    ce qui garantit que le mark du panneau est exactement celui du graphique.
    scenario_ids sont des indices dans les tableaux `pvs` / `alive` de la réponse
    /api/mtf — le client sélectionne lui-même ses quantiles, ce qui évite de
    recalculer tout l'éventail pour en expliquer cinq trajectoires."""
    context_fingerprint: Optional[str] = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    lsv_qualification: Optional[str] = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    t: float
    scenario_ids: List[int] = Field(min_length=1, max_length=12)
    labels: List[str] = []


class SolverRequest(AnalysisBase):
    """Solve for the script PARAM value that hits a target price (bisection).
    target_price/lo/hi are in the PARAM's stored units (fraction for % params)."""
    param_name: str
    target_price: float
    lo: float
    hi: float
    N: int = Field(default=8000, ge=1000, le=50000)
    tol: float = Field(default=1e-4, gt=0, le=0.01)
    param_tol: float = Field(default=5e-7, gt=0, description="Tolérance en unités du PARAM, distincte de la tolérance de prix.")
    max_iter: int = Field(default=40, ge=5, le=100)


class ReinvestCandidate(BaseModel):
    ticker: str
    name: str = ""


class ReinvestMetricFilter(BaseModel):
    """One risk guardrail on the candidate scan — a hard cutoff, not a
    weight: candidates violating it are dropped before the coupon ranking,
    never just penalized. metric is one of ki/autocall/capital_loss/full_coupon
    (the *_pct fields returned by /pricing/proba). direction "max" means the
    metric must not exceed threshold; "min" means it must not fall below it."""
    metric: str = Field(pattern="^(ki|autocall|capital_loss|full_coupon)$")
    threshold: float = Field(ge=0, le=100)
    direction: str = Field(pattern="^(max|min)$")


REINVEST_SCAN_MIN_PATHS = 6000
REINVEST_PROPOSAL_MIN_PATHS = 8000


class ReinvestScanRequest(BaseModel):
    """Flow B — scan a pool of candidate underlyings for the deal's own script:
    solve each candidate's coupon (or whichever PARAM) to par, price its risk
    profile, keep only those passing every filter, rank the rest by coupon.
    target_price/lo/hi are in the PARAM's stored units, same convention as
    SolverRequest (the frontend converts display % to stored units before
    calling, exactly like the existing Solver panel does)."""
    candidates: List[ReinvestCandidate]
    param_name: str
    target_price: float
    lo: float
    hi: float
    filters: List[ReinvestMetricFilter] = []
    N: int = Field(default=REINVEST_SCAN_MIN_PATHS, ge=REINVEST_SCAN_MIN_PATHS, le=20000)
    model: Optional[str] = Field(default=None, pattern=f"^({'|'.join(MODELS)})$")
    vol_period: str = "1y"
    # Maturité du scan — None = tenor d'origine du deal (deal.T). Bissection
    # tenue sur param_name uniquement ; param_overrides (mode avancé) fixe
    # tout autre PARAM à une valeur choisie plutôt qu'à celle du booking,
    # en unités stockées (même convention que lo/hi/target_price).
    T: Optional[float] = Field(default=None, gt=0.0, le=MAX_MATURITY_YEARS)
    param_overrides: Dict[str, Any] = {}


class ReinvestProposalRequest(BaseModel):
    """A single scanned candidate turned into a proposal: same conventions
    as ReinvestScanRequest (one candidate instead of a pool), plus a backtest
    window. Re-derives price/proba server-side rather than trusting
    client-echoed scan-result figures for a document."""
    ticker: str
    name: str = ""
    param_name: str
    target_price: float
    lo: float
    hi: float
    T: Optional[float] = Field(default=None, gt=0.0, le=MAX_MATURITY_YEARS)
    param_overrides: Dict[str, Any] = {}
    N: int = Field(default=REINVEST_PROPOSAL_MIN_PATHS, ge=REINVEST_PROPOSAL_MIN_PATHS, le=20000)
    model: Optional[str] = Field(default=None, pattern=f"^({'|'.join(MODELS)})$")
    vol_period: str = "1y"
    backtest_start: str = "2015-01-01"
    backtest_freq: int = Field(default=21, ge=1, le=252)
    backtest_invest_pct: float = Field(default=100.0, gt=0, le=200)
    study_preview: Optional[dict] = None
    parent_archive_id: Optional[str] = Field(default=None, max_length=40)


class GridRequest(AnalysisBase):
    """2D price heatmap over two script PARAM ranges (stored units)."""
    param_x: str
    x_min: float
    x_max: float
    x_steps: int = Field(default=9, ge=2, le=15)
    param_y: str
    y_min: float
    y_max: float
    y_steps: int = Field(default=9, ge=2, le=15)
    N: int = Field(default=4000, ge=500, le=20000)


class ScenarioRequest(AnalysisBase):
    """Stress grid — price under combined spot x vol shocks (market data, not
    script PARAMs). spot_shocks are multiplicative fractions (e.g. -0.10 = -10%
    spot), vol_shocks are additive fractions (e.g. 0.05 = +5pp vol)."""
    spot_shocks: List[float] = Field(
        default=[-0.30, -0.20, -0.10, -0.05, 0.0, 0.05, 0.10, 0.20, 0.30],
        min_length=1, max_length=15)
    vol_shocks: List[float] = Field(
        default=[0.10, 0.05, 0.0, -0.05, -0.10],
        min_length=1, max_length=15)
    N: int = Field(default=2000, ge=300, le=20000)


class CalendarPolicyRequest(BaseModel):
    observation_calendars: Optional[List[str]] = None
    observation_join: Optional[str] = None
    settlement_calendars: Optional[List[str]] = None
    settlement_join: Optional[str] = None


class BusinessDayRequest(CalendarPolicyRequest):
    """Resolve one date against a settlement calendar.

    Serves the two things a UI needs and cannot compute itself: moving a typed
    date onto a business day according to a chosen convention, and proposing a
    date N business days after another one (a settlement lag)."""
    date: str
    currency: str = "EUR"
    convention: str = Field(
        default="none",
        pattern="^(following|modified_following|preceding|modified_preceding|none)$")
    # Applied BEFORE the convention: the lag lands on a business day by
    # construction, the convention then has nothing left to move.
    business_days: int = Field(default=0, ge=0, le=30, strict=True)
    settlement_lag: int = Field(default=0, ge=0, le=30, strict=True)


class ScheduleRequest(CalendarPolicyRequest):
    """CONSTAT()/CONSTAT()() calendar generation — "expert mode", independent
    of any script. Dates are ISO strings (YYYY-MM-DD); frequency/sub_frequency
    are tenor strings (e.g. "3M", "1W", "1Y", "1D")."""
    start_date: Optional[str] = None
    first_observation_date: Optional[str] = None
    end_date: str
    roll_date: Optional[str] = None
    frequency: str
    stub: str = Field(default="short_last",
                       pattern="^(short_first|short_last|long_first|long_last)$")
    sub_frequency: Optional[str] = None
    # Settlement currency: names the business-day calendar the dates are rolled
    # onto. None leaves the grid on raw calendar dates — a preview of what the
    # tenor produces, not of what the product observes.
    currency: Optional[str] = None
    # Business days between an observation and the movement of its cash.
    settlement_lag: int = Field(default=0, ge=0, le=30, strict=True)
    convention: str = Field(
        default="none",
        pattern="^(following|modified_following|preceding|modified_preceding|none)$")


class PeriodWindowPreviewRequest(CalendarPolicyRequest):
    """Aperçu d'une fenêtre de PÉRIODE : combien de constatations le calendrier
    produit, et combien de relevés chacune moyenne.

    C'est la question que se pose l'utilisateur en saisissant « 1Y » et « 3M » :
    ai-je bien 3 constatations de 4 relevés, ou 12 observations ?"""
    start_date: str
    first_observation_date: Optional[str] = None
    end_date: str
    roll_date: str
    frequency: str
    window_frequency: str
    stub: str = Field(default="short_last",
                       pattern="^(short_first|short_last|long_first|long_last)$")
    currency: Optional[str] = None
    convention: str = Field(
        default="none",
        pattern="^(following|modified_following|preceding|modified_preceding|none)$")


class WindowPreviewRequest(CalendarPolicyRequest):
    """Aperçu d'une fenêtre de constatation : les dates qu'elle retient
    vraiment, avant tout pricing.

    L'écran saisit une LONGUEUR en jours ouvrés ; un term sheet dit « du 10 au
    20 septembre ». Les deux ne tombent pas au même endroit — 10 jours ouvrés à
    partir du 10/09 vont jusqu'au 23, parce qu'ils sautent deux week-ends. Faire
    la conversion de tête est une source d'erreur silencieuse : cet aperçu la
    supprime en montrant la première date, la dernière et le compte."""
    date: str
    window_length: str
    window_frequency: str = "1D"
    # La fenêtre de départ (STRIKE_FIX) part de sa date vers l'avant ; toute
    # autre arrive à la sienne.
    forward: bool = False
    currency: Optional[str] = None
    convention: str = Field(
        default="none",
        pattern="^(following|modified_following|preceding|modified_preceding|none)$")
