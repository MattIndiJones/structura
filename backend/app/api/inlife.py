"""Valorisation en cours de vie depuis le Pricer.

Le Pricer ne savait valoriser qu'à l'émission : toute trajectoire démarrait à
100 % du strike. Impossible d'y répondre à « combien vaut cette note qui a
deux ans de vie ». La seule voie était de booker le produit et de lire son
MtM — un détournement quand il s'agit d'une opportunité de marché secondaire
qu'on ne détient pas.

Ce module ouvre la même machinerie que le MtM des deals (core/inlife_valuation)
à un produit décrit par un formulaire. Le mode ne se choisit pas : il se déduit
de la date de valorisation. Égale à la date de strike, on price à l'émission ;
postérieure, on rejoue le passé sur cours réels et on ne simule que la vie
restante ; antérieure (forward start), rien n'est rejoué et chaque trajectoire
fixe son propre strike à la date de strike — le régime du MtM d'un deal booké
non encore striké.

Ce qui rend le rejeu indispensable plutôt que confortable : sur un produit à
mémoire ou à barrière déjà touchée, une valorisation repartie de zéro avec le
bon spot serait fausse. Le solde de coupons accumulés et les extrema franchis
FONT partie de la valeur, et aucune simulation ne les reconstitue.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
import json
from typing import Annotated, Optional, TypeVar

from fastapi import APIRouter, Depends, HTTPException
from ..core.simulation_grid import GridFrequency
from ..core.simulation_grid import smile_grid_notice, with_request_grid
from ..core.payscript.engine import _simulation_axis
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator
from sqlmodel import Session, select

from ..core.inlife_valuation import (
    InLifeProduct, ValuationError, VariantTerms, build_residual,
)
from ..core.curve_origins import CurveOrigin, describe_request_curves
from ..core.lifecycle_controls import path_dependency_reasons
from ..core.official_history import OfficialHistory, read_official_history
from ..core.payscript.engine import compute_greeks
from ..core.compute_budget import (
    MAX_SCRIPT_CHARS,
    MAX_UNDERLYINGS,
    ensure_budget,
    estimate_pricing_request,
    validate_compiled_dates,
    count_compiled_dates,
)
from ..core.schemas import MtfRequest, UnderlyingParams, VariantOverrides, validate_term_curve
from ..core.valuation_context import (
    ValuationContext, build_pricing_receipt, residual_contract_flows, run_valuation,
)
from ..db.database import engine
from ..db.models import Deal, DealEvent, User
from ..runtime import business_today
from ..services.business_access import can_read_deal
from ..services.market_data import load_hist_prices, market_data_provider_for_deal
from ..services.product_repository import ProductError, load_product
from ..core.compute.pricing_progress import report_pricing_progress
from .auth import get_current_pricer
from .auth import receipt_signing_secret
from ..services.product_receipts import signed_receipt
from .pricing import _clean_flux
from .contracts import ContractRoute, returns
from .responses import InLifeResult

router = APIRouter(prefix="/api", tags=["pricing"], route_class=ContractRoute)


class InLifePricingRequest(BaseModel):
    steps_per_year: GridFrequency = 52
    """Un produit et la date à laquelle on veut le valoriser."""
    model_config = ConfigDict(allow_inf_nan=False)

    script: str = Field(max_length=MAX_SCRIPT_CHARS)
    underlyings: list[UnderlyingParams] = Field(
        min_length=1, max_length=MAX_UNDERLYINGS)
    corr_matrix: list[list[float]]
    r: float = 0.03
    N: int = Field(default=20000, ge=1000, le=200000)
    model: str = "constant"
    user_params: dict = Field(default_factory=dict)
    constats: dict = Field(default_factory=dict)
    frozen_schedule: Optional[dict] = None
    seed: int = 42
    antithetic: bool = True
    # Mêmes leviers de marché que /api/price. Ils manquaient ici : une courbe
    # de taux ou un modèle de taux stochastique saisis à l'écran ne partaient
    # pas, et le prix ne bougeait pas d'un iota quand on les changeait.
    yield_curve: list[list[float]] = Field(default_factory=list)
    curve_origin: Optional[CurveOrigin] = None
    # Spread emetteur, actualisation seule. La courbe par piliers l'emporte
    # sur le niveau plat. Sur une valorisation de marche secondaire c'est le
    # levier qui manquait le plus : il explique l'essentiel de l'ecart entre
    # un prix modele sans risque de credit et une fourchette de marche.
    funding_curve: list[list[float]] = Field(default_factory=list)
    funding_spread: float = 0.0
    sigma_r: float = 0.0
    a_r: float = 0.0
    barrier_monitoring: str = "weekly"
    # Sensibilités du MtM. Elles se calculent sur la jambe RÉSIDUELLE, avec
    # l'état du passé injecté : le delta d'un produit dont la barrière est
    # déjà franchie n'a rien à voir avec celui du même produit neuf.
    compute_greeks: bool = False
    selected_greeks: list[str] = Field(default_factory=list)

    strike_date: date
    value_date: date
    maturity_date: date
    payment_date: Optional[date] = None
    # Défaut : la date de strike, c'est-à-dire un pricing à l'émission.
    valuation_date: Optional[date] = None
    settlement_ccy: str = "EUR"

    # Niveau initial constaté par sous-jacent, en absolu. Vide, on prend la
    # clôture NUE à la date de strike — ce que le term sheet appelle le strike.
    strike_levels: dict[str, float] = Field(default_factory=dict)
    # The worker receives a server-resolved snapshot, never a client-supplied
    # list of claimed official fixings.
    deal_id: Optional[int] = Field(default=None, gt=0)
    deal_contract_version: Optional[int] = Field(default=None, gt=0)
    _booked_history: tuple[OfficialHistory, str] | None = PrivateAttr(default=None)

    # Avenant : les termes de la variante, qui ne valent que pour la vie
    # restante. Absent, on valorise le produit tel qu'il a été émis.
    variant: Optional[VariantOverrides] = None

    @field_validator("yield_curve")
    @classmethod
    def validate_yield_curve(cls, curve: list[list[float]]) -> list[list[float]]:
        return validate_term_curve(curve, "courbe de taux")

    @field_validator("funding_curve")
    @classmethod
    def validate_funding_curve(cls, curve: list[list[float]]) -> list[list[float]]:
        return validate_term_curve(curve, "courbe de funding")

    @field_validator("seed", mode="before")
    @classmethod
    def fixed_monte_carlo_seed(cls, _value) -> int:
        return 42

    @model_validator(mode="after")
    def validate_deal_reference(self):
        if self.deal_id is None and self.deal_contract_version is not None:
            raise ValueError("La version contractuelle doit être associée à un deal.")
        if self.deal_id is not None and self.strike_levels:
            raise ValueError("Pour un deal booké, le fixing initial provient du registre officiel.")
        return self


BookedPricingRequest = TypeVar("BookedPricingRequest", bound=InLifePricingRequest | MtfRequest)


def _mtf_contract_fixing_dates(terms, canonical):
    from ..core.payscript.parser import effective_T_max, parse_script, resolve_constats
    from ..core.product.calendar import restore_calendar

    compiled = parse_script(terms.script)
    if canonical["frozen_schedule"] is not None:
        compiled = restore_calendar(compiled, canonical["frozen_schedule"])
    else:
        compiled = resolve_constats(compiled, canonical["constats"], anchor=terms.strike_date,
                                    currency=terms.settlement_ccy)
    times = set(compiled.strike_fix_dates or [])
    tenor = (terms.maturity_date - terms.strike_date).days / 365.25
    for event in compiled.events:
        if event.type == "AT_MATURITY":
            times.add(effective_T_max(compiled, tenor))
        times.update(event.dates or [])
        for window in event.window_dates or []:
            times.update(window)
    dates = {(terms.strike_date + timedelta(days=round(t * 365.25))).isoformat() for t in times}
    return dates | {terms.strike_date.isoformat()}


def prepare_booked_history(req: BookedPricingRequest, current: User | None) -> BookedPricingRequest:
    """Authorize and freeze the official history when accepting the calculation."""
    if req.deal_id is None or req._booked_history is not None:
        return req
    if current is None:
        raise HTTPException(404, "Deal introuvable.")
    with Session(engine) as session:
        deal = session.get(Deal, req.deal_id)
        if not deal or not can_read_deal(deal, current, session):
            raise HTTPException(404, "Deal introuvable.")
        if req.deal_contract_version is not None and req.deal_contract_version != deal.contract_version:
            raise HTTPException(409, {"code": "DEAL_CONTRACT_VERSION_MISMATCH",
                "message": "Le contrat a été modifié. Rouvrez le deal avant de recalculer."})
        if deal.product_id is None:
            raise HTTPException(409, {"code": "DEAL_PRODUCT_MISSING",
                "message": "Le deal ne possède pas de Product canonique."})
        mtf = isinstance(req, MtfRequest)
        if mtf:
            if variant_terms_or_none(req) is not None:
                raise HTTPException(409, {"code": "DEAL_MTF_VARIANT_UNSUPPORTED",
                    "message": "Le Mark to Future d’un deal booké utilise exclusivement ses termes contractuels."})
            if req.product_id is not None and req.product_id != deal.product_id:
                raise HTTPException(409, {"code": "DEAL_PRODUCT_MISMATCH",
                    "message": "Le Product transmis ne correspond pas au deal. Rouvrez le deal."})
            if deal.product_terms_version is None or (
                req.product_terms_version is not None and req.product_terms_version != deal.product_terms_version
            ):
                raise HTTPException(409, {"code": "PRODUCT_TERMS_VERSION_MISMATCH",
                    "message": "La version des termes Product ne correspond pas au deal. Rouvrez le deal."})
        try:
            version = {"terms_version": deal.product_terms_version} if mtf else {}
            product = load_product(session, deal.product_id, **version)
            product.terms.require_complete()
        except ProductError as exc:
            raise HTTPException(exc.status, {"code": exc.code, "message": str(exc)}) from exc
        except ValueError as exc:
            raise HTTPException(409, {"code": "PRODUCT_TERMS_INCOMPLETE", "message": str(exc)}) from exc
        if deal.product_terms_version != product.terms_version:
            raise HTTPException(409, {"code": "PRODUCT_TERMS_VERSION_MISMATCH",
                "message": "Le deal ne référence pas la version courante de ses termes Product."})
        terms = product.terms
        contract = (terms.script, terms.strike_date, terms.value_date, terms.maturity_date,
                    terms.payment_date, (terms.settlement_ccy or "").strip().upper(),
                    [(u.name, u.ticker, u.ccy) for u in terms.underlyings])
        requested = (req.script, req.strike_date, req.value_date, req.maturity_date,
                     req.payment_date, req.settlement_ccy.strip().upper(),
                     [(u.name, u.ticker, u.ccy) for u in req.underlyings])
        if contract != requested:
            raise HTTPException(409, {"code": "DEAL_PRICING_TERMS_MISMATCH",
                "message": "Les termes transmis ne correspondent pas au contrat booké. Rouvrez le deal."})
        valuation = req.valuation_date or req.strike_date
        if valuation > business_today():
            raise HTTPException(422, "La date de valorisation ne peut pas être future.")
        if deal.trade_date and valuation.isoformat() < deal.trade_date:
            raise HTTPException(422, "La date de valorisation ne peut pas précéder la date de trade.")
        events = session.exec(select(DealEvent).where(DealEvent.deal_id == deal.id)
                              .order_by(DealEvent.event_index)).all()
        strict_mtf = mtf and req.product_id is not None
        settled_mtf = mtf and valuation >= terms.maturity_date
        canonical = terms.pricing_fields()
        provider = market_data_provider_for_deal(deal, session)
        if strict_mtf or settled_mtf:
            # An applied official recall ends the contract even if the request
            # dates from after its original maturity. The reader still checks
            # the fixing version at the event which triggered that recall.
            recall_date = min((event.event_date for event in events if event.status == "callé"
                               and event.current_fixing_version_id and event.event_date <= valuation.isoformat()),
                              default=None)
            cutoff = recall_date or valuation.isoformat()
            events = [event for event in events if event.event_date <= cutoff]
        history = read_official_history(session, deal, events, valuation, require_official=strict_mtf)
        if strict_mtf or settled_mtf:
            try:
                required = _mtf_contract_fixing_dates(terms, canonical)
            except ValueError as exc:
                raise HTTPException(409, {"code": "PRODUCT_TERMS_INCOMPLETE", "message": str(exc)}) from exc
            # Older clients can still use their stored legacy strike for a
            # live deal. After expiry they also need evidence of the fixing
            # that determines the terminal claim, irrespective of the API shape.
            due = {day for day in required if day <= cutoff}
            checked = due if strict_mtf else {recall_date or max(required)}
            missing = sorted(checked - history.rows.keys())
            if missing:
                raise HTTPException(409, {"code": "OFFICIAL_FIXING_REQUIRED", "event_dates": missing,
                    "message": "Une constatation contractuelle échue ne figure pas au registre officiel."})
            if recall_date is not None:
                history = replace(history, evidence={**history.evidence, "applied_recall_date": recall_date})
            terminal = recall_date is not None or (valuation >= terms.maturity_date and max(required) <= cutoff)
            if terminal and due <= history.rows.keys() and history.strike and not path_dependency_reasons(terms.script):
                provider = "OFFICIAL_FIXING_REGISTRY"
                history = replace(history, evidence={**history.evidence, "authority": "OFFICIAL_FIXINGS_ONLY",
                                                     "provider_history_overridden": False})
        if valuation >= req.strike_date and not history.strike:
            if strict_mtf:
                raise HTTPException(409, {"code": "DEAL_STRIKE_FIXING_UNAVAILABLE",
                    "message": "Le deal ne possède pas de fixing initial officiel à cette date."})
            # Keep the same explicit legacy reference as Booking when a
            # stored initial level predates the versioned fixing register.
            legacy = next((e for e in events if e.t_years == 0 and not e.current_fixing_version_id), None)
            legacy_strike = json.loads(legacy.spots_json or "{}") if legacy else {}
            if not legacy_strike:
                raise HTTPException(409, {"code": "DEAL_STRIKE_FIXING_UNAVAILABLE",
                    "message": "Le deal ne possède pas de fixing initial enregistré à cette date."})
            history = replace(history, strike=legacy_strike,
                              evidence={**history.evidence, "strike_authority": "LEGACY_UNVERIFIED"})
        updates = {
            "deal_contract_version": deal.contract_version,
            "user_params": canonical["user_params"], "constats": canonical["constats"],
            "frozen_schedule": canonical["frozen_schedule"],
        }
        if mtf:
            updates.update(product_id=deal.product_id, product_terms_version=deal.product_terms_version)
        prepared = req.model_copy(update=updates)
        prepared._booked_history = (history, provider)
        return prepared


def _snapshot_underlying(u: UnderlyingParams) -> dict:
    """Un sous-jacent de la requête, rendu dans les unités d'affichage.

    La requête arrive en unités moteur (σ = 0,3427) ; le rejeu reconstruit ses
    sous-jacents depuis un instantané de booking, qui lui est en unités
    d'écran (σ = 34,27). Ce n'est pas élégant, mais c'est le format que
    `_engine_underlyings` sait relire, et il vaut mieux s'y conformer que
    dupliquer sa logique de repli."""
    return {
        "name": u.name, "ticker": u.ticker, "ccy": u.ccy,
        "sigma": u.sigma * 100, "q": u.q * 100,
        "dividendCurve": [{"T": t, "rate": taux * 100} for t, taux in u.dividend_curve],
        "dividendDecay": u.dividend_decay * 100,
        "sigma_fx": u.sigma_fx * 100, "rho_sfx": u.rho_sfx * 100,
        "ccyh": u.ccyh * 10000,
        **({"fx_mode": u.fx_mode, "r_ccy": None if u.r_ccy is None else u.r_ccy * 100,
            "ccyCurve": [{"T": t, "rate": taux * 100} for t, taux in u.ccy_curve]}
           if u.fx_mode else {}),
        "v0": u.v0 * 100, "kappa": u.kappa, "theta": u.theta * 100, "xi": u.xi * 100,
        "rho_h": u.rho_h * 100, "rho_rS": u.rho_rS * 100,
        "vol_corr_share": u.vol_corr_share * 100,
        "alpha": u.alpha * 100, "beta": u.beta * 100,
        "rho": u.rho * 100, "nu": u.nu * 100,
        "skew": u.skew * 100, "curvature": u.curvature * 100,
        "vol_surface": u.vol_surface.model_dump() if u.vol_surface else None,
        "asset_class": u.asset_class,
        "smile_parameter_mode": u.smile_parameter_mode,
        "calibration_evidence": u.calibration_evidence,
    }


def _closes_at(prices: dict, dates_list: list, jour: str) -> dict:
    """Dernière clôture connue à `jour` pour chaque ticker."""
    idx = -1
    for i, d in enumerate(dates_list):
        if d <= jour:
            idx = i
        else:
            break
    if idx < 0:
        return {}
    return {tk: float(serie[idx]) for tk, serie in prices.items()
            if idx < len(serie) and serie[idx]}


class ResidualContext:
    """Le produit ramené à sa vie restante, prêt pour N'IMPORTE quelle analytique.

    Extrait de `price_in_life` pour que le profil de payoff, les chemins, les
    probabilités, le Mark-to-Future, le solveur et les scénarios voient le même
    produit que le prix. Sans ça chacun price le produit NEUF : sur une note
    dont le worst-of est à 34 % du strike, l'onglet Probabilités annonçait
    39 % de chance de rappel et 2,12 ans de durée espérée pour une vie
    restante de 1,10 an — des chiffres qui décrivent une autre note.

    `mc_kwargs` porte l'état que le rejeu a reconstitué : mémoire de coupons,
    extrema franchis, compteur de constatations. Ce sont des faits ; ils ne
    bougent ni avec un choc ni avec un bump.
    """

    def __init__(self, residuel, valuation, T_elapsed, T_remaining, niveaux,
                 corr_matrix, payment_t, produit=None, *, curves_at_valuation=False):
        self.residuel = residuel
        # Le produit d'origine : ses `underlyings` gardent nom et ticker, que la
        # jambe résiduelle ne porte plus.
        self.produit = produit
        self.valuation = valuation
        self.T_elapsed = T_elapsed
        self.T_remaining = T_remaining
        self.niveaux = niveaux
        self.corr_matrix = corr_matrix
        self.payment_t = payment_t
        self.curves_at_valuation = curves_at_valuation

    @property
    def script(self):
        return self.residuel.residual_script

    @property
    def underlyings(self):
        return self.residuel.engine_uls

    @property
    def r(self):
        return self.residuel.r_frac

    @property
    def user_params(self):
        """Les PARAM de la vie restante — ceux de la variante s'il y en a une.

        Les analytiques doivent lire ceci plutôt que `req.user_params` : sur un
        avenant, la barrière qui price le reliquat n'est plus celle sous
        laquelle le passé s'est déroulé."""
        return self.residuel.residual_user_params or self.residuel.user_params

    @property
    def script_text(self):
        """Le TEXTE du script qui price — celui de la variante s'il y en a une.

        Pour les analytiques qui repricent dans un processus séparé : elles
        reçoivent le script en texte et le recompilent, donc `script` (compilé)
        ne leur sert à rien."""
        return self.residuel.pricing_script_text

    @property
    def constats(self):
        """Le calendrier qui price, dans la forme que `resolve_constats` attend."""
        return self.residuel.pricing_constats

    @property
    def variant_state_check(self):
        """Ce que la variante fait de l'état repris. Vide hors variante."""
        return self.residuel.variant_state_check

    @property
    def mc_kwargs(self) -> dict:
        """Les arguments d'état à passer à run_mc pour repartir du bon produit."""
        etat = self.residuel.state
        spots = self.residuel.norm_spots
        return dict(
            spot_mult=spots, spot_base=spots,
            wof_min_init=etat["wof_min"], bof_max_init=etat["bof_max"], wof_max_init=etat.get("wof_max"),
            index_offset=etat["index"], memo_init=etat["memo"],
            accum_init=etat["accum"],
            s_min_init=etat["s_min"], s_max_init=etat["s_max"],
            s_prev_init=etat["s_prev"],
            wof0_init=min(spots) if spots else 1.0,
            realvol_state_init=etat["realvol_state"],
            fix_state_init=etat["fix_state"],
        )

    def sur_axe_residuel(self, courbe, *, funding=False):
        """Resolve the supplied rate curve or historical funding convention."""
        courbe = list(courbe or [])
        if self.curves_at_valuation and not funding:
            return courbe
        # Before the strike nothing has elapsed: the curve starts at the
        # valuation date, as the dividend curve and the deal MtM already do.
        ecoule = max(0.0, self.T_elapsed)
        residuelle = [[max(0.0, t - ecoule), niveau]
                      for t, niveau in courbe if t > ecoule]
        if residuelle or not courbe:
            return residuelle
        # Convention d'extrapolation du moteur : le dernier pilier reste plat.
        return [[self.T_remaining, courbe[-1][1]]]


@with_request_grid
def variant_terms_or_none(req) -> VariantTerms | None:
    """Les termes d'avenant portés par une requête, s'il y en a.

    Un seul endroit les construit, pour que le prix et les analytiques voient
    la même variante. Les laisser se reconstruire chacun de leur côté est
    exactement ce qui faisait décrire au profil de payoff un produit que le
    prix ne décrivait plus."""
    v = getattr(req, "variant", None)
    if v is None:
        return None
    if (v.mode or "avenant") != "avenant":
        raise HTTPException(
            422, "Une note neuve (roll) ne se valorise pas en cours de vie : elle "
                 "est strikée aujourd'hui, il n'y a pas de passé à rejouer. "
                 "Chargez-la comme un pricing à l'émission.")
    terms = VariantTerms(script=v.script, user_params=v.user_params,
                         constats=v.constats)
    return None if terms.est_vide() else terms


@with_request_grid
def build_request_residual(req, variant: VariantTerms | None = None, *, retain_terminated=False) -> ResidualContext:
    """Rejoue le passé d'une requête et rend le contexte résiduel.

    Lève HTTPException(422) avec un motif lisible plutôt que de rendre un
    nombre plausible et faux : valorisation hors de la vie du produit, ticker
    manquant, historique absent sur un payoff dépendant du chemin.

    `variant` porte les termes d'un avenant — script, PARAM et calendrier qui
    s'appliquent à partir de la valorisation. La requête, elle, continue de
    porter les termes d'ORIGINE : c'est sous eux que le passé est rejoué, et
    cette asymétrie est ce qui interdit à une variante de rappeler
    rétroactivement. Sans variante, le comportement est celui d'avant, à
    l'identique.
    """
    valuation = req.valuation_date or req.strike_date
    try:
        conventions = describe_request_curves(req, valuation)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    curves_at_valuation = conventions is not None and conventions["origin"] != "legacy"
    if valuation >= req.maturity_date and not retain_terminated:
        raise HTTPException(
            422, f"La date de valorisation ({valuation}) atteint la maturité "
                 f"({req.maturity_date}) : il n'y a plus d'optionnalité à valoriser.")
    # Before the initial fixing the product is not struck yet, but it does have
    # a value — the same regime as the MtM of a booked deal whose strike is to
    # come (core/inlife_valuation.build_residual): nothing is replayed, no S0 is
    # read, and every path fixes its own strike at the strike date. This route
    # used to refuse it while the deal MtM priced it, so the Pricer had no price
    # where Booking had one.
    pre_strike = valuation < req.strike_date

    tickers = [u.ticker for u in req.underlyings if u.ticker]
    if not tickers and not pre_strike:
        raise HTTPException(422, "Chaque sous-jacent doit porter un ticker pour "
                                  "qu'on puisse aller chercher son historique.")

    # Fenêtre J-7 avant le strike : une constatation initiale un week-end ou un
    # férié a besoin de la clôture qui la précède. Before the strike the window
    # would start after its own end, so it is bounded by the valuation date, as
    # in the deal MtM.
    debut = (min(req.strike_date, valuation) - timedelta(days=7)).isoformat()
    # No contractual fixing exists before StartDate. Market assumptions are
    # supplied by the request; an unavailable historical feed cannot block it.
    if not pre_strike:
        report_pricing_progress("history")
    booked = getattr(req, "_booked_history", None)
    if getattr(req, "deal_id", None) is not None and booked is None:
        raise HTTPException(409, "Le registre officiel du deal doit être chargé avant le calcul.")
    official_only = bool(booked and booked[0].evidence.get("authority") == "OFFICIAL_FIXINGS_ONLY")
    px = ({"dates": [], "prices": {}} if pre_strike or official_only else
          load_hist_prices(tickers, debut, valuation.isoformat(), **({"provider": booked[1]} if booked else {})))
    if "error" in px:
        raise HTTPException(422, px["error"])
    dates_list, prices = px.get("dates", []), px.get("prices", {})
    if not dates_list and not (pre_strike or official_only):
        raise HTTPException(
            422, "Aucun historique sur la période — vérifiez les tickers et la date "
                 "de constatation initiale.")

    # Un payoff qui dépend du chemin ne se reconstitue pas sans historique :
    # mieux vaut refuser que rendre un nombre plausible et faux.
    manquants = [tk for tk in tickers if not prices.get(tk)]
    if manquants and not (pre_strike or official_only):
        chemin = path_dependency_reasons(req.script)
        detail = (f"Historique absent pour {', '.join(manquants)}.")
        if chemin:
            detail += (f" Ce produit dépend du chemin ({', '.join(chemin)}) : sans les "
                       f"cours passés, sa valeur ne peut pas être reconstituée.")
        raise HTTPException(422, detail)

    niveaux = dict(getattr(req, "strike_levels", None) or {})
    if booked and not pre_strike:
        history = booked[0]
        prices, dates_list = history.overlay(prices, dates_list)
        niveaux = history.strike
    if not niveaux and not pre_strike:
        au_strike = _closes_at(prices, dates_list, req.strike_date.isoformat())
        for u in req.underlyings:
            niveau = au_strike.get(u.ticker)
            if not niveau:
                raise HTTPException(
                    422, f"Pas de clôture au {req.strike_date} pour {u.ticker} : "
                         f"saisissez le niveau initial du term sheet.")
            niveaux[u.name] = niveau

    market = {
        "constats": req.constats,
        "user_params": req.user_params,
        "r": req.r * 100,
        "model": req.model,
        "antithetic": getattr(req, "antithetic", True),
        # L'instantané complet, en unités d'affichage — c'est ce que
        # _engine_underlyings attend. Ne passer que name/sigma/q laissait
        # retomber sur les défauts la courbe de dividende ET toute la
        # calibration Heston / SABR / Dupire : changer l'une ou l'autre à
        # l'écran ne changeait rien au prix, sans aucun signe.
        "underlyings": [
            _snapshot_underlying(u) | ({"spot0": u.spot0} if pre_strike and u.spot0 is not None else {})
            for u in req.underlyings
        ],
    }
    produit = InLifeProduct(
        script_snapshot=req.script,
        underlyings=[{"name": u.name, "ticker": u.ticker, "ccy": u.ccy}
                     for u in req.underlyings],
        strike_levels=niveaux,
        strike_date=req.strike_date,
        value_date=req.value_date,
        tenor=round((req.maturity_date - req.strike_date).days / 365.25, 6),
        currency=(req.settlement_ccy or "").strip().upper(),
        payment_date=req.payment_date,
        market=market,
        frozen_schedule=req.frozen_schedule,
    )

    # Negative before the strike: build_residual shifts the constatations later
    # by the gap and returns the step at which each path fixes its strike.
    T_elapsed = (valuation - req.strike_date).days / 365.25
    report_pricing_progress("preparing" if pre_strike else "replay")
    try:
        residuel = build_residual(produit, prices, dates_list, T_elapsed,
                                  valuation, variant=variant, retain_terminated=retain_terminated,
                                  dividends_at_valuation=curves_at_valuation)
    except ValuationError as exc:
        raise HTTPException(422, str(exc))

    recall_date = booked[0].evidence.get("applied_recall_date") if booked else None
    if recall_date is not None:
        replayed = (produit.strike_date + timedelta(days=round(residuel.T_actual * 365.25))).isoformat() \
            if residuel.replay.get("early_recall") and residuel.T_actual is not None else None
        if replayed != recall_date:
            raise HTTPException(409, {"code": "OFFICIAL_RECALL_REPLAY_MISMATCH",
                "message": "Le rejeu des fixings ne confirme pas le rappel officiel du deal."})


    T_remaining = (req.maturity_date - valuation).days / 365.25
    # Une variante qui prolonge la maturité déplace l'horizon de simulation :
    # la maturité de la REQUÊTE est celle du parent, et s'y tenir laisserait les
    # constatations prolongées hors du Monte Carlo — le remboursement final ne
    # serait jamais versé, pour un prix qui reste plausible.
    if residuel.T_residual_max:
        T_remaining = max(T_remaining, residuel.T_residual_max)
    paiement = ((req.payment_date - valuation).days / 365.25
                if req.payment_date else None)
    return ResidualContext(residuel, valuation, T_elapsed, T_remaining, niveaux,
                            getattr(req, "corr_matrix", None), paiement, produit,
                            curves_at_valuation=curves_at_valuation)


@router.post("/price/in-life", responses=returns(InLifeResult))
@with_request_grid
def price_in_life(
    req: InLifePricingRequest,
    current: Annotated[User, Depends(get_current_pricer)],
):
    req = prepare_booked_history(req, current)
    ctx = build_request_residual(req, variant_terms_or_none(req))
    residuel = ctx.residuel
    produit = ctx.produit
    valuation = ctx.valuation
    T_elapsed = ctx.T_elapsed
    niveaux = ctx.niveaux

    if residuel.early_recall:
        return {
            "early_recall": True,
            "message": "Le rejeu des cours détecte un rappel anticipé : le produit "
                       "n'était plus vivant à cette date.",
            "T_actual": residuel.T_actual,
            "valuation_date": valuation.isoformat(),
        }

    T_remaining = ctx.T_remaining
    paiement_residuel = ctx.payment_t
    etat = residuel.state
    # Explicit market curves already use residual tenors. Archived inputs
    # without a declared origin retain the historical pillar convention.
    courbe_residuelle = ctx.sur_axe_residuel(req.yield_curve)
    funding_residuel = ctx.sur_axe_residuel(req.funding_curve, funding=True)
    acquired = [flow for flow in residual_contract_flows(ctx, contractual_payment=req.payment_date is not None)
                if flow['payment_t'] > 1e-9 and flow['amount'] != 0.]
    try:
        validate_compiled_dates(residuel.residual_script)
        from ..core.valuation_context import valuation_context_from_request
        valuation_context = valuation_context_from_request(req, residuel.residual_script, residual=ctx)
        dividend_dates = [t for u in residuel.engine_uls for t, _ in u.get("dividend_curve", [])]
        calculation_budget = estimate_pricing_request(
            corr_matrix=req.corr_matrix,
            maturity_years=T_remaining,
            underlyings=len(residuel.engine_uls),
            paths=req.N,
            model=req.model,
            antithetic=req.antithetic,
            continuous_monitoring=req.barrier_monitoring == "continuous",
            stochastic_rates=req.sigma_r > 0,
            selected_greeks=(req.selected_greeks
                             if req.compute_greeks else None),
            expanded_dates=count_compiled_dates(residuel.residual_script),
            steps_per_year=req.steps_per_year,
            simulation_steps=_simulation_axis(T_remaining, residuel.residual_script, dividend_dates,
                                              steps_per_year=req.steps_per_year)[0])
        if req.model == "lsv" and valuation_context.local_vol_anchor is not None:
            from ..core.payscript.lsv_leverage import CONTROL_PATHS, supports_frozen_lsv
            from .pricing import _lsv_qualification_work

            if supports_frozen_lsv(valuation_context.underlyings,
                                   yield_curve=valuation_context.yield_curve, sigma_r=req.sigma_r,
                                   barrier_monitoring=req.barrier_monitoring, strike_set_t=valuation_context.strike_set_t,
                                   allow_deterministic_curves=True):
                fit_work = _lsv_qualification_work(calculation_budget.steps, len(residuel.engine_uls), residual=True)
                calculation_budget = replace(
                    calculation_budget, work_units=calculation_budget.work_units + fit_work,
                    estimated_peak_bytes=max(calculation_budget.estimated_peak_bytes, 1536 * CONTROL_PATHS))
        ensure_budget(calculation_budget)
        report_pricing_progress("lsv_pricing" if req.model == "lsv" else "pricing")
        res = run_valuation(residuel.residual_script, valuation_context, acquired_cashflows=acquired)
    except ValueError as exc:
        raise HTTPException(422, f"Monte Carlo résiduel impossible : {exc}")

    # Sensibilités du MtM : on bumpe la jambe RÉSIDUELLE, pas le produit neuf.
    # Le rejeu du passé n'est fait qu'une fois et son état est injecté dans
    # chaque jambe bumpée — extrema franchis, mémoire accumulée, compteur de
    # constatations sont des faits, pas des sorties de modèle, et ils ne
    # bougent pas avec le choc. Les spots, eux, sont bumpés autour de leur
    # niveau du jour : un sous-jacent à 34 % du strike est choqué de 1 % de là
    # où il traite, pas de son niveau d'émission.
    greeks: dict = {}
    if req.compute_greeks and req.selected_greeks:
        report_pricing_progress("greeks")
        try:
            greeks = compute_greeks(
                residuel.residual_script, residuel.engine_uls, req.corr_matrix,
                residuel.r_frac, T_remaining, req.N, req.model, seed=req.seed,
                user_params=ctx.user_params, selected=req.selected_greeks,
                sigma_r=req.sigma_r, a_r=req.a_r, yield_curve=courbe_residuelle,
                funding_curve=funding_residuel, funding_spread=req.funding_spread,
                barrier_monitoring=req.barrier_monitoring,
                antithetic=req.antithetic,
                maturity_payment_t=paiement_residuel,
                strike_set_t=residuel.strike_set_t,
                acquired_cashflows=acquired,
                state={
                    "spot_base": residuel.norm_spots,
                    "wof_min": etat["wof_min"], "bof_max": etat["bof_max"], "wof_max": etat.get("wof_max"),
                    "index": etat["index"], "memo": etat["memo"],
                    "accum": etat["accum"],
                    "s_min": etat["s_min"], "s_max": etat["s_max"],
                    "s_prev": etat["s_prev"],
                    "realvol_state": etat["realvol_state"],
                    "fix_state": etat["fix_state"],
                },
            steps_per_year=req.steps_per_year, local_vol_anchor=valuation_context.local_vol_anchor)
        except ValueError as exc:
            raise HTTPException(422, f"Greeks résiduels impossibles : {exc}")

    # Before the initial fixing, ``norm_spots == [1, ...]`` is only the
    # engine's simulation base.  It is not an observed performance and must
    # not be presented as a factual "current level = 100% of strike".
    perfs = ({}
             if residuel.pre_strike else
             {u["name"]: round(niveau, 6) for u, niveau
              in zip(produit.underlyings, residuel.norm_spots)})

    # L'environnement du moteur mêle les PARAM du script aux variables que le
    # passé a réellement écrites. Les renvoyer ensemble sous le nom de
    # « mémoire » invite à les additionner : sur un Athena, COUPON 8 % +
    # barrière 100 % + barrière 60 % faisaient un solde de 168 % de coupons
    # accumulés, sur un produit qui en vaut 75. Seules les variables écrites
    # après la constatation initiale sont un état.
    noms_params = {p.name for p in (residuel.compiled.params if residuel.compiled else [])}
    etat_repris = {k: v for k, v in etat["memo"].items() if k not in noms_params and not k.startswith('__')}
    schedule = (residuel.compiled.echeancier.to_dict()
                if residuel.compiled and residuel.compiled.echeancier else None)
    from ..core.p0_reconciliation import pricing_provenance
    from ..core.product.calendar import freeze_calendar
    return {
        "price": res["price"],
        "acquired_pv": res.get("acquired_pv", 0.),
        "valuation_context": valuation_context.to_dict(),
        "curve_conventions": valuation_context.curve_conventions,
        "frozen_calendar": freeze_calendar(residuel.compiled),
        "T_elapsed": T_elapsed,
        "steps_per_year": req.steps_per_year,
        "surface_context": res.get("surface_context"),
        "lsv_calibration": res.get("lsv_calibration"),
        "lsv_frozen_leverage": res.get("lsv_frozen_leverage"),
        "lsv_limits": res.get("lsv_limits"),
        "time_axis": res.get("time_axis"),
        "barrier_monitoring": res.get("barrier_monitoring", req.barrier_monitoring),
        "barrier_monitoring_note": res.get("barrier_monitoring_note"),
        "barrier_monitoring_details": res.get("barrier_monitoring_details"),
        "grid_notice": smile_grid_notice(req.model, req.steps_per_year),
        "local_vol_wings": res.get("local_vol_wings"),
        "ic95": res["ic95"],
        # Les mêmes statistiques que /api/price. Elles ne partaient pas d'ici,
        # si bien que médiane, VaR, P(retour > 100 %), spread inter-quartile,
        # temps de calcul et distribution des payoffs restaient à « — » sur
        # toute valorisation en cours de vie.
        "median": res["median"],
        "var5": res["var5"],
        "prob_gt100": res["prob_gt100"],
        "payoffs": res["payoffs"],
        "calculation_budget": calculation_budget.to_dict(),
        "elapsed_ms": res["elapsed_ms"],
        "greeks": greeks,
        "n_paths": res["n_paths"],
        # Horizon effectivement simulé — la vie restante, pas la maturité
        # d'origine : c'est lui qui donne son échelle à l'écran.
        "t_max_effective": round(T_remaining, 4),
        # Même mise en forme que /api/price : sans elle la table part brute,
        # sans facteur d'actualisation, et la colonne DF de l'écran reste vide
        # — on ne peut plus expliquer le prix ligne à ligne, ce qui est
        # précisément ce qu'on attend d'une valorisation en cours de vie.
        "flux_table": _clean_flux(res["flux_table"]),
        # L'échéancier contractuel complet reste visible même lorsque toutes
        # les trajectoires ont été rappelées avant une date future. La table
        # de flux seule ne contient que les PAY effectivement exécutés.
        "schedule": schedule,
        "n_eff": res["n_eff"],
        "fugit": res.get("fugit"),
        "valuation_date": valuation.isoformat(),
        "in_life": T_elapsed > 0,
        # Valued before its initial fixing: the strike is simulated path by path.
        "pre_strike": bool(residuel.pre_strike),
        # Ce que la variante fait de l'état repris du passé. Vide hors variante.
        # Affiché à côté du prix : un avenant qui n'utilise plus une variable de
        # mémoire fait disparaître ce que le client a accumulé, et ce fait doit
        # se lire plutôt que se deviner.
        "variant_state_check": ctx.variant_state_check,
        "pricing_receipt": signed_receipt(
            build_pricing_receipt(req, res["price"]),
            secret=receipt_signing_secret(),
            result={
                "price": res["price"], "ic95": res["ic95"],
                "median": res["median"], "var5": res["var5"],
                "prob_gt100": res["prob_gt100"],
                "reconciliation_provenance": pricing_provenance(
                    valuation_context, residuel.residual_script, res, acquired),
            }),
        # De quoi écrire le bandeau d'état sans le recalculer côté écran.
        "past": {
            "years_elapsed": round(max(0.0, T_elapsed), 4),
            "years_remaining": round(T_remaining, 4),
            "observations_done": etat["index"],
            "realized_flows": residuel.realized_flows,
            "memory": etat_repris,
            "worst_of": (None if residuel.pre_strike else
                         round(min(residuel.norm_spots), 6)
                         if residuel.norm_spots else None),
            "performances": perfs,
            "strike_levels": niveaux,
            **({"fixing_registry": req._booked_history[0].evidence} if req._booked_history else {}),
        },
    }


class ImpliedFundingRequest(InLifePricingRequest):
    """La même valorisation, mais à l'envers : on donne le prix, on cherche le
    spread émetteur qui le reproduit."""
    # Prix cible en fraction de nominal — 0.45065 pour un bid à 450,65 sur
    # 1 000. C'est le chiffre du marché, pas un pourcentage d'écran.
    target_price: float = Field(..., gt=0.0, lt=10.0)
    lo: float = Field(default=-0.02, ge=-0.10, le=0.50)
    hi: float = Field(default=0.30, ge=-0.10, le=1.00)
    tol: float = Field(default=1e-4, gt=0.0)
    max_iter: int = Field(default=30, ge=5, le=80)


@router.post("/price/implied-funding")
@with_request_grid
def implied_funding(
    req: ImpliedFundingRequest,
    current: Annotated[User, Depends(get_current_pricer)],
):
    """Spread émetteur implicite d'un prix de marché.

    La question qu'on se pose vraiment devant une opportunité de secondaire
    n'est pas « que vaut cette note pour moi » mais « à quel spread le marché
    la traite-t-il ». C'est le même calcul dans l'autre sens : le prix décroît
    de façon monotone avec le spread — il n'entre que dans l'actualisation,
    donc chaque flux positif ne peut que baisser — ce qui rend la bissection
    sûre, sans risque de racine multiple.

    Les autres hypothèses (vol, dividendes, corrélation, courbe de taux) sont
    celles de la requête : le spread rendu absorbe donc TOUT ce que le modèle
    ne capture pas, smile en tête. C'est un spread implicite au sens propre,
    pas une mesure de crédit pure — et il faut le lire comme tel.
    """
    req = prepare_booked_history(req, current)
    base = InLifePricingRequest(**req.model_dump(exclude={"target_price", "lo", "hi", "tol", "max_iter"}))
    base._booked_history = req._booked_history

    def prix(spread: float) -> float:
        sonde = base.model_copy(update={"funding_spread": spread,
                                        "funding_curve": [],
                                        "compute_greeks": False,
                                        "selected_greeks": []})
        res = price_in_life(sonde, current)
        if res.get("early_recall"):
            raise HTTPException(422, res["message"])
        return res["price"]

    lo, hi = req.lo, req.hi
    p_lo, p_hi = prix(lo), prix(hi)
    if not (min(p_lo, p_hi) <= req.target_price <= max(p_lo, p_hi)):
        raise HTTPException(
            422,
            f"Prix cible {req.target_price:.4f} hors d'atteinte : le spread varie "
            f"de {lo:+.2%} à {hi:+.2%} pour un prix de {p_lo:.4f} à {p_hi:.4f}. "
            f"Élargissez les bornes, ou revoyez les hypothèses de marché — un "
            f"prix inatteignable par le seul crédit dit que c'est ailleurs que "
            f"le modèle s'écarte.")

    iterations = []
    for _ in range(req.max_iter):
        mid = 0.5 * (lo + hi)
        p_mid = prix(mid)
        iterations.append({"spread": round(mid, 6), "price": round(p_mid, 6)})
        if abs(p_mid - req.target_price) < req.tol:
            break
        # Monotone décroissant : au-dessus de la cible, il faut plus de spread.
        if (p_mid > req.target_price) == (p_lo > p_hi):
            lo = mid
        else:
            hi = mid

    dernier = iterations[-1]
    return {
        "funding_spread": dernier["spread"],
        "price": dernier["price"],
        "target_price": req.target_price,
        "residual": round(dernier["price"] - req.target_price, 8),
        "converged": abs(dernier["price"] - req.target_price) < req.tol,
        "iterations": iterations,
        "valuation_date": (req.valuation_date or req.strike_date).isoformat(),
    }
