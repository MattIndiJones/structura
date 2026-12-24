"""Read-only market stress against the exact captured marks of a fund close."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from math import ceil, fsum, isclose
from threading import BoundedSemaphore
from time import monotonic

from sqlmodel import Session, select

from ..core.compute.executor import ambient_cancel
from ..core.compute.pricers.var_scenario import price_var_scenario_job
from ..core.compute.scenario_pool import ScenarioPoolError, run_scenario_pool
from ..db.fund_models import FundPublication, FundRun
from ..db.models import ValuationRun
from .fund_marks import json_dict, mark_context, number
from .fund_native_stress import native_archive_ids, native_capabilities, native_family, native_position_stress
from .fund_stress_explain import explain_stress


SPOT_RANGE = (-95, 100)
VOL_RANGE = (-30, 50)
FX_RANGE = (-95, 100)
MAX_OVERRIDES = 50
# A 50-line fund needs a baseline and a shocked replay per affected deal.
_MAX_REPRICES = 120
_MAX_PATH_STEPS = 160_000_000
_MAX_CELL_PATH_STEPS = 25_000_000
_TIMEOUT_SECONDS = 100
_SLOT = BoundedSemaphore(1)
_MODELS = {"constant", "heston", "sabr", "localvol", "lsv"}
_GREEK_UNITS = {
    "delta": "+1 % spot",
    "gamma": "Convexité à 1 % spot",
    "vega": "+1 point de volatilité",
}
_STRESS_LIMIT = ("Trop de repricings pour un calcul interactif. Ciblez moins de sous-jacents, choisissez "
                 "un arrêté de portefeuille ou désactivez les mono-chocs.")
_GREEK_LIMIT = "Le budget de rejeu des sensibilités est dépassé pour cette position."


def _ticker(value):
    return value.upper() if isinstance(value, str) and value else None


def _positive(value):
    value = number(value)
    return value if value is not None and value > 0 else None


def _rows(payload, key):
    result = payload.get(key)
    return result if isinstance(result, list) else []


class StressCapacityError(Exception):
    """The bounded interactive repricing pool is occupied or unavailable."""

    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code


class StressScenario:
    def __init__(self, spot_pct, vol_points, overrides, include_mono_shocks, *, fx_shocks=None,
                 rates_curve_bps=0, credit_spread_bps=0):
        self.global_move = spot_pct, vol_points
        self.fx_shocks = {currency: move for currency, move in (fx_shocks or {}).items() if move}
        self.overrides = {}
        for row in overrides:
            ticker = _ticker(row["ticker"])
            if ticker in self.overrides:
                raise ValueError(f"Le sous-jacent {ticker} possède plusieurs chocs individuels.")
            if row.get("spot_pct") is None and row.get("vol_points") is None:
                raise ValueError(f"Renseignez un choc de spot ou de volatilité pour {ticker}.")
            self.overrides[ticker] = {**row, "ticker": ticker}
        self.include_mono = include_mono_shocks
        self.active = any(self.global_move) or any(any(self.move(ticker)) for ticker in self.overrides)
        self.native_moves = {"rates": rates_curve_bps, "credit": credit_spread_bps}

    def move(self, ticker):
        override = self.overrides.get(_ticker(ticker)) or {}
        return tuple(self.global_move[i] if override.get(key) is None else override[key]
                     for i, key in enumerate(("spot_pct", "vol_points")))

    def output(self):
        return {"spot_pct": self.global_move[0], "vol_points": self.global_move[1],
                "overrides": list(self.overrides.values()), "include_mono_shocks": self.include_mono,
                **({"fx_shocks": self.fx_shocks} if self.fx_shocks else {}),
                **({"rates_curve_bps": self.native_moves["rates"]} if self.native_moves["rates"] else {}),
                **({"credit_spread_bps": self.native_moves["credit"]} if self.native_moves["credit"] else {})}


def _price_cell(payload):
    """Pure worker job. A bad archived line does not abort every other line."""
    try:
        return {"price": number(price_var_scenario_job(payload).get("price"))}
    except (ArithmeticError, KeyError, TypeError, ValueError, RuntimeError, IndexError, AssertionError):
        return {"price": None}


def _run_cells(cells):
    if not cells:
        return {}
    if not _SLOT.acquire(blocking=False):
        raise StressCapacityError(429, "Un calcul de chocs est déjà en cours. Réessayez à sa fin.")
    previous_cancel = ambient_cancel.get()
    deadline = monotonic() + _TIMEOUT_SECONDS
    marker = ambient_cancel.set(lambda: monotonic() >= deadline or (previous_cancel is not None and previous_cancel()))
    try:
        results, _ = run_scenario_pool(cells, 2, lambda *_: None, cell_timeout=35, price=_price_cell)
        return {key: item.get("price") for key, item in results.items()}
    except ScenarioPoolError as exc:
        if exc.status_code in {499, 504}:
            raise StressCapacityError(504, "Le rejeu a dépassé son temps de calcul. Réduisez le périmètre du choc.") from exc
        raise StressCapacityError(503, "Le moteur de scénarios est indisponible pour le moment.") from exc
    finally:
        ambient_cancel.reset(marker)
        _SLOT.release()


class _Jobs:
    def __init__(self, limit_message=_STRESS_LIMIT):
        self.cells = []
        self.work = 0
        self.limit_message = limit_message

    def add(self, context, moves, work):
        if len(self.cells) >= _MAX_REPRICES or self.work + work > _MAX_PATH_STEPS:
            raise ValueError(self.limit_message)
        self.work += work
        payload = dict(context)
        if moves is not None:
            payload.update(spot_mult=[1 + spot / 100 for spot, _ in moves], vol_add=[vol / 100 for _, vol in moves])
        job_id = len(self.cells)
        self.cells.append((job_id, payload))
        return job_id


@dataclass
class _Plan:
    row: dict
    base_cell: int
    shock_cell: int
    mono_cells: dict[str, int]
    archived_value: float
    signed_weight: float
    include_mono: bool

    def complete(self, prices):
        base = prices.get(self.base_cell)
        stressed = prices.get(self.shock_cell)
        if base is None or not isclose(base, self.archived_value, rel_tol=0.0, abs_tol=1e-8):
            return _unavailable(self.row, "Le rejeu sans choc ne reproduit pas la valeur interne archivée.")
        if stressed is None:
            return _unavailable(self.row, "Le moteur n’a pas valorisé ce produit sous le choc demandé.")
        pnl = number((stressed - base) * self.signed_weight)
        value = number(self.row["base_mtm"] + pnl) if pnl is not None else None
        if value is None:
            return _unavailable(self.row, "La valorisation choquée n’est pas finie.")
        self.row.update(status="REPRICED", stressed_mtm=value, pnl=pnl)
        if self.include_mono:
            for idx, detail in enumerate(self.row["underlyings"]):
                cell = self.mono_cells.get(_group_key(detail, idx))
                if cell is not None:
                    result = prices.get(cell)
                    detail["mono_pnl"] = number((result - base) * self.signed_weight) if result is not None else None
                else:
                    detail["mono_pnl"] = 0.0
            terms = [detail["mono_pnl"] for detail in self.row["underlyings"]]
            if all(value is not None for value in terms):
                self.row["interaction_pnl"] = pnl - fsum(terms)
        return self.row


def _vol_scope(model):
    if model in {"localvol", "lsv"}:
        return "EFFECTIVE_LOCAL_VOL"
    return {"heston": "INDEPENDENT_SPOT_LEG", "spot": "NONE"}.get(model, "MODEL_VOL")


def _greek_bumps(jobs, context, moves, indexes, work):
    # Compose the extra shock around the actual scenario level. Keep the
    # archive's original model and surface anchor for every price cell.
    def bumped(spot_bump, vol_bump):
        return [(spot + (100 + spot) * spot_bump / 100, vol + vol_bump)
                if index in indexes else (spot, vol) for index, (spot, vol) in enumerate(moves)]

    return {measure: tuple(jobs.add(context, bumped(sign * spot, sign * vol), work) for sign in (1, -1))
            for measure, (spot, vol) in {"delta": (1, 0), "gamma": (3, 0), "vega": (0, 1)}.items()}


def _greek_values(prices, center, pairs, weight):
    if center is None:
        return {}
    values = {}
    for measure, (up_id, down_id) in pairs.items():
        up, down = prices.get(up_id), prices.get(down_id)
        if up is not None and down is not None:
            # Gamma is the quadratic P&L contribution for a 1% move. Its
            # symmetric finite difference follows the native ±3% bump.
            try:
                difference = fsum((up, down, -center, -center)) / 18 if measure == "gamma" else (up - down) / 2
            except (OverflowError, ValueError):
                continue
            values[measure] = number(difference * weight)
    return values


def _greek_detail(detail, base, stressed, reason=None, *, status=None):
    scope = detail.get("vol_scope")
    applicable = [measure for measure in _GREEK_UNITS if measure != "vega" or scope != "NONE"]
    if status is None:
        observations = [side.get(measure) is not None for side in (base, stressed) for measure in applicable]
        status = "COMPLETE" if all(observations) else "PARTIAL" if any(observations) else "UNAVAILABLE"
    measures = []
    for measure, unit in _GREEK_UNITS.items():
        before, after = base.get(measure), stressed.get(measure)
        measures.append({"measure": measure, "unit": unit, "vega_scope": scope if measure == "vega" else None,
                         "base": before, "stressed": after,
                         "change": number(after - before) if before is not None and after is not None else None})
    if reason is None and status in {"PARTIAL", "UNAVAILABLE"}:
        reason = "Certaines sensibilités n’ont pas pu être rejouées." if status == "PARTIAL" else "Sensibilités indisponibles."
    return {"ticker": detail.get("ticker"), "name": detail.get("name"), "status": status,
            "reason": reason, "measures": measures}


@dataclass
class _GreekPlan:
    row: dict
    base_cell: int
    shock_cell: int
    legs: dict
    archived_value: float
    signed_weight: float
    fx_factor: float = 1.0

    def complete(self, prices):
        baseline = prices.get(self.base_cell)
        stressed = prices.get(self.shock_cell)
        if baseline is None or not isclose(baseline, self.archived_value, rel_tol=0.0, abs_tol=1e-8):
            return [_greek_detail(detail, {}, {}, "Le rejeu sans choc ne reproduit pas la valeur interne archivée.")
                    for detail in self.row["underlyings"]]
        details = []
        for index, detail in enumerate(self.row["underlyings"]):
            cells = self.legs.get(index)
            if cells is None:
                details.append(_greek_detail(detail, {}, {}, "Sous-jacent hors du périmètre de sensibilité qualifié."))
                continue
            before, after = cells
            details.append(_greek_detail(
                detail, _greek_values(prices, baseline, before, self.signed_weight),
                _greek_values(prices, stressed, after, self.signed_weight * self.fx_factor),
                "La valeur sous choc n’a pas pu être rejouée." if stressed is None else None,
            ))
        return details


def _detail(underlying, move, model=None):
    spot, vol = move
    before = _positive(underlying.get("spot"))
    return {"ticker": _ticker(underlying.get("ticker")), "name": underlying.get("name") or underlying.get("ticker"),
            "spot_pct": spot, "vol_points": vol, "spot_before": before,
            "spot_after": before * (1 + spot / 100) if before is not None else None,
            "vol_scope": _vol_scope(model) if model else None, "mono_pnl": None}


def _group_key(detail, idx):
    return detail.get("ticker") or f"#{idx}"


def _unavailable(row, reason):
    row.update(status="UNAVAILABLE", reason=reason, pnl=None, stressed_mtm=None, interaction_pnl=None)
    for underlying in row["underlyings"]:
        underlying["spot_after"] = None
    return row


def _unchanged(row, scenario, reason=None):
    if row["base_mtm"] is None:
        return _unavailable(row, "Valorisation interne indisponible dans cet arrêté.")
    row.update(status="UNCHANGED", reason=reason, pnl=0.0, stressed_mtm=row["base_mtm"])
    if scenario.include_mono:
        row["interaction_pnl"] = 0.0
        for underlying in row["underlyings"]:
            underlying["mono_pnl"] = 0.0
    return row


def _position_row(position, scenario):
    evidence = position.get("internal_evidence") or {}
    details = [_detail(item, scenario.move(item.get("ticker"))) for item in _rows(position, "underlyings")]
    return {**{k: position.get(k) for k in ("position_key", "kind", "instrument", "reference", "name",
                                            "portfolio_id", "deal_id", "currency")},
            "archive_id": evidence.get("run_id"), "status": None, "reason": None,
            "base_mtm": number(position.get("mtm")), "stressed_mtm": None, "pnl": None,
            "interaction_pnl": None, "model": None, "market_provider": evidence.get("provider"), "underlyings": details}


def _equity(position, row, scenario):
    ticker = position.get("instrument")
    spot, _ = scenario.move(ticker)
    row["underlyings"] = [_detail(item, (spot, 0), "spot") for item in _rows(position, "underlyings")]
    row["model"] = "spot"
    if row["base_mtm"] is None:
        return _unavailable(row, "Cours de l’action ou conversion indisponible dans cet arrêté.")
    pnl = row["base_mtm"] * spot / 100
    if not spot:
        return _unchanged(row, scenario, "Action au comptant sans sensibilité directe à la volatilité.")
    if scenario.include_mono:
        row["interaction_pnl"] = 0.0
        for detail in row["underlyings"]:
            detail["mono_pnl"] = pnl
    row.update(status="REPRICED", stressed_mtm=row["base_mtm"] + pnl, pnl=pnl)
    return row


class FundStress:
    def __init__(self, run: FundRun, publication: FundPublication | None):
        self.snapshot = json_dict(run.result_json)
        self.as_of = run.as_of_date.isoformat()
        self.currency = self.snapshot.get("currency")
        if not self.currency or self.snapshot.get("as_of") != self.as_of or not isinstance(self.snapshot.get("positions"), list):
            raise ValueError("L’arrêté choisi ne contient pas une photographie exploitable.")
        self.portfolios = [{"id": row["id"], "name": row["name"]} for row in _rows(self.snapshot, "portfolios")]
        self.positions = self.snapshot["positions"]
        try:
            cutoff = datetime.fromisoformat(self.snapshot.get("market_cutoff") or "")
            self.market_cutoff = cutoff if cutoff.tzinfo else None
        except ValueError:
            self.market_cutoff = None
        self.context = {"fund_id": run.fund_id, "run_id": run.id, "as_of": self.as_of,
                        "currency": self.currency, "portfolio_id": run.portfolio_id,
                        "publication_id": publication.id if publication else None,
                        "version": publication.version if publication else None}

    def _underlyings(self):
        distinct = {}
        for row in self.positions:
            seen = set()
            for item in _rows(row, "underlyings"):
                ticker = _ticker(item.get("ticker"))
                if not ticker or ticker in seen:
                    continue
                seen.add(ticker)
                target = distinct.setdefault(ticker, {"ticker": ticker, "name": item.get("name") or ticker, "positions_count": 0})
                target["positions_count"] += 1
        return distinct

    def capabilities(self):
        return {"context": self.context, "portfolios": self.portfolios,
                "underlyings": sorted(self._underlyings().values(), key=lambda row: row["ticker"]),
                "native_risk": native_capabilities(self.positions),
                "fx_currencies": [
                    {"currency": currency, "rate": self._fx(currency)}
                    for currency in self._foreign_currencies()
                ] if isinstance(self.snapshot.get("cash"), list) else [],
                "bounds": {"spot_pct": dict(zip(("min", "max"), SPOT_RANGE)),
                           "vol_points": dict(zip(("min", "max"), VOL_RANGE)),
                           "fx_pct": dict(zip(("min", "max"), FX_RANGE))}}

    def _foreign_currencies(self):
        exposures = [*self.positions, *_rows(self.snapshot, "cash")]
        return sorted({row["currency"] for row in exposures if row.get("currency")
                       and row["currency"] != self.currency})

    def _fx(self, currency):
        if currency == self.currency:
            return 1.0
        evidence = (self.snapshot.get("fx") or {}).get(currency) or {}
        return _positive(evidence.get("rate")) if (evidence.get("qualified") is True
               and evidence.get("requested_asof") == self.as_of
               and evidence.get("from_ccy") == currency and evidence.get("to_ccy") == self.currency) else None

    def _archive(self, position, row, archive):
        evidence = position.get("internal_evidence") or {}
        if (archive is None or archive.run_type not in {"MTM", "GREEKS"} or archive.deal_id != row["deal_id"]
                or archive.contract_version != evidence.get("contract_version")
                or archive.context_hash != evidence.get("context_hash") or evidence.get("valuation_date") != self.as_of):
            return None, None
        result = json_dict(archive.result_json)
        value = number(result.get("mtm", result.get("mtm_reference")))
        if result.get("valuation_date") != self.as_of or value is None:
            return None, None
        return mark_context(archive), value

    def _structured(self, position, row, archive, scenario, jobs, *, greeks=False):
        if row["base_mtm"] is None:
            return _unavailable(row, "Valeur interne indisponible dans cet arrêté.")
        if not scenario.active and not greeks:
            return _unchanged(row, scenario)
        context, archived_mark = self._archive(position, row, archive)
        if context is None:
            return _unavailable(row, "Archive de valorisation PayScript qualifiée indisponible pour cette ligne.")
        if context.get("settlement_claim"):
            return _unchanged(row, scenario, "Créance fixée. Les courbes d’actualisation restent aux valeurs de l’arrêté.")
        parameters = context.get("valuation_context") or {}
        model = parameters.get("model")
        market = json_dict(archive.market_data_json)
        data = (market.get("market_used") or {}).get("data") or {}
        row.update(model=model, market_provider=data.get("provider") or (data.get("contractual_history") or {}).get("provider"))
        underlying = _rows(parameters, "underlyings")
        spots = _rows(context, "norm_spots")
        if (model not in _MODELS or not underlying or len(underlying) != len(spots)
                or any(_positive(spot) is None for spot in spots)):
            return _unavailable(row, "Modèle ou grille de sous-jacents archivée incompatible avec le choc.")
        if any(not _ticker(item.get("ticker")) for item in underlying) and scenario.overrides:
            return _unavailable(row, "Un sous-jacent archivé n’a pas d’identifiant pour appliquer le ciblage demandé.")
        moves = [scenario.move(item.get("ticker")) for item in underlying]
        has_move = any(any(move) for move in moves)
        if not has_move and not greeks:
            return _unchanged(row, scenario)
        if any(item.get("asset_class") not in {"equity", "index"} and any(move) for item, move in zip(underlying, moves)):
            return _unavailable(row, "La qualification couvre les actions et les indices modélisés dans PayScript.")
        elapsed = number(context.get("T_elapsed"))
        fixing_dates = (context.get("frozen_calendar") or {}).get("strike_fix_dates") or []
        definitive = number(context.get("passe_jusqu_a"))
        boundary = definitive if definitive is not None else elapsed
        if (elapsed is None or elapsed < 0 or bool(parameters.get("strike_set_t"))
                or any(t > boundary + 1e-6 for t in fixing_dates)):
            return _unavailable(row, "Le fixing initial non terminé n’est pas qualifié pour ces chocs.")
        nominal = number(position.get("quantity"))
        fx = self._fx(position.get("currency"))
        if nominal is None or fx is None or context.get("settlement_ccy") != position.get("currency"):
            return _unavailable(row, "Nominal signé, devise de règlement ou change archivé incompatible.")
        n_paths, years = _positive(parameters.get("N")), _positive(parameters.get("T"))
        steps = _positive(parameters.get("steps_per_year", 52))
        if not n_paths or not years or not steps:
            return _unavailable(row, "Charge de simulation non identifiable dans l’archive.")
        grid = _positive(years * steps)
        work = _positive(n_paths * ceil(grid) * len(underlying)) if grid else None
        if work is None or work > _MAX_CELL_PATH_STEPS:
            return _unavailable(row, "Cette archive dépasse la charge interactive qualifiée par produit.")
        work = ceil(work)
        observations = {item.get("name"): item for item in _rows(market, "observations")}
        details = []
        grouped_indexes = defaultdict(list)
        greek_indexes = defaultdict(set)
        indexes_by_label = {}
        for index, (item, move) in enumerate(zip(underlying, moves)):
            ticker = _ticker(item.get("ticker"))
            spot = _positive((observations.get(item.get("name")) or {}).get("effective_spot"))
            if ticker in indexes_by_label:
                idx = indexes_by_label[ticker]
                if details[idx]["spot_before"] != spot:
                    details[idx].update(spot_before=None, spot_after=None)
            else:
                idx = len(details)
                details.append(_detail({**item, "spot": spot}, move, model))
                if ticker is not None:
                    indexes_by_label[ticker] = idx
            if any(move):
                grouped_indexes[_group_key(details[idx], idx)].append(index)
            if greeks:
                greek_indexes[idx].add(index)
        row["underlyings"] = details
        base = jobs.add(context, None, work)
        shock = jobs.add(context, moves, work) if has_move else base
        if greeks:
            legs = {}
            flat_moves = [(0.0, 0.0)] * len(moves)
            for idx, indexes in greek_indexes.items():
                if all(underlying[index].get("asset_class") in {"equity", "index"} for index in indexes):
                    before = _greek_bumps(jobs, context, flat_moves, indexes, work)
                    after = _greek_bumps(jobs, context, moves, indexes, work) if has_move else before
                    legs[idx] = (before, after)
            return _GreekPlan(row, base, shock, legs, archived_mark, nominal * fx)
        mono = {}
        if scenario.include_mono:
            for label, indexes in grouped_indexes.items():
                if len(grouped_indexes) == 1:
                    mono[label] = shock
                else:
                    solo = [(0.0, 0.0)] * len(moves)
                    for index in indexes:
                        solo[index] = moves[index]
                    mono[label] = jobs.add(context, solo, work)
        return _Plan(row, base, shock, mono, archived_mark, nominal * fx, scenario.include_mono)

    def _validate_overrides(self, scenario):
        unknown = set(scenario.overrides) - self._underlyings().keys()
        if unknown:
            raise ValueError(f"Sous-jacent absent de cet arrêté : {', '.join(sorted(unknown))}.")
        families = {native_family(position) for position in self.positions}
        if scenario.native_moves["rates"] and "rates" not in families:
            raise ValueError("Aucune position de taux FRN ou IRS dans cet arrêté.")
        if scenario.native_moves["credit"] and "credit" not in families:
            raise ValueError("Aucune position de crédit CDS ou CLN dans cet arrêté.")
        if scenario.fx_shocks and not isinstance(self.snapshot.get("cash"), list):
            raise ValueError("Ventilation des devises de trésorerie absente de cet arrêté.")
        unknown_fx = set(scenario.fx_shocks) - set(self._foreign_currencies())
        if unknown_fx:
            raise ValueError(f"Devise étrangère absente de cet arrêté : {', '.join(sorted(unknown_fx))}.")

    def _apply_fx(self, row, scenario):
        currency = row["currency"]
        if scenario.fx_shocks and not currency:
            return _unavailable(row, "Devise de la position absente de cet arrêté.")
        move = scenario.fx_shocks.get(currency)
        if move is None:
            return row
        row.update(fx_pct=move, fx_pnl=None, pnl_before_fx=row["pnl"])
        if self._fx(currency) is None:
            return _unavailable(row, "Change de l’arrêté indisponible ou non qualifié.")
        if row["stressed_mtm"] is not None:
            fx_pnl = row["stressed_mtm"] * move / 100
            row.update(status="REPRICED", fx_pnl=fx_pnl, pnl=row["pnl"] + fx_pnl,
                       stressed_mtm=row["stressed_mtm"] + fx_pnl)
        return row

    def _cash_fx(self, scenario):
        rows = []
        for cash in _rows(self.snapshot, "cash"):
            currency = cash.get("currency")
            move = scenario.fx_shocks.get(currency)
            if move is None:
                continue
            value = number(cash.get("nav_amount"))
            rate = self._fx(currency)
            rows.append({"portfolio_id": cash["portfolio_id"], "currency": currency, "base_nav": value,
                         "pnl": value * move / 100 if value is not None and rate is not None else None})
        return rows

    def prepare(self, session: Session, scenario: StressScenario):
        self._validate_overrides(scenario)
        ids = {(p.get("internal_evidence") or {}).get("run_id") for p in self.positions} - {None} if scenario.active else set()
        ids.update(archive_id for position in self.positions if scenario.native_moves.get(native_family(position))
                   for archive_id in native_archive_ids(position))
        archives = {row.id: row for row in session.exec(select(ValuationRun).where(ValuationRun.id.in_(ids)))} if ids else {}
        jobs = _Jobs()
        prepared = []
        for position in self.positions:
            row = _position_row(position, scenario)
            if position.get("kind") == "EQUITY":
                prepared.append(_equity(position, row, scenario))
            elif (family := native_family(position)) is not None and scenario.native_moves[family]:
                row["native_scenario"] = native_position_stress(
                    position, archives, self.as_of, self.market_cutoff, family, scenario.native_moves[family],
                )
                prepared.append(_unavailable(row, "Valeur interne officielle indisponible pour cette position."))
            else:
                archive = archives.get(row["archive_id"])
                prepared.append(self._structured(position, row, archive, scenario, jobs))
        return jobs.cells, prepared

    def prepare_position_greeks(self, session, scenario, portfolio_id, position_key):
        self._validate_overrides(scenario)
        position = next((row for row in self.positions if row["portfolio_id"] == portfolio_id
                         and row["position_key"] == position_key), None)
        if position is None:
            return None
        row = _position_row(position, scenario)
        jobs = _Jobs(_GREEK_LIMIT)
        if position.get("kind") == "EQUITY":
            return jobs.cells, self._apply_fx(_equity(position, row, scenario), scenario)
        fx_move = scenario.fx_shocks.get(row["currency"])
        if fx_move is not None and self._fx(row["currency"]) is None:
            return jobs.cells, _unavailable(row, "Change de l’arrêté indisponible ou non qualifié.")
        archive = session.get(ValuationRun, row["archive_id"]) if row["archive_id"] is not None else None
        plan = self._structured(position, row, archive, scenario, jobs, greeks=True)
        if isinstance(plan, _GreekPlan) and fx_move is not None:
            plan.fx_factor = 1 + fx_move / 100
        return jobs.cells, plan

    def position_greeks(self, scenario, cells, plan):
        row = plan.row if isinstance(plan, _GreekPlan) else plan
        if isinstance(plan, _GreekPlan):
            details = plan.complete(_run_cells(cells))
        elif row["kind"] == "EQUITY":
            base, stressed = row["base_mtm"], row["stressed_mtm"]
            before = {"delta": base / 100, "gamma": 0.0} if base is not None else {}
            after = {"delta": stressed / 100, "gamma": 0.0} if stressed is not None else {}
            stocks = row["underlyings"] or [{"ticker": _ticker(row["instrument"]), "name": row["name"],
                                              "vol_scope": "NONE"}]
            details = [_greek_detail(detail, before, after, row["reason"] if stressed is None else None) for detail in stocks]
        else:
            status = "NOT_APPLICABLE" if row["status"] == "UNCHANGED" else "UNAVAILABLE"
            details = [_greek_detail(detail, {}, {}, row["reason"], status=status) for detail in row["underlyings"]]
        return {"context": self.context, "scenario": scenario.output(), "portfolio_id": row["portfolio_id"],
                "position_key": row["position_key"], "reason": row["reason"] if not details else None,
                "underlyings": details}

    def _pocket_nav(self, portfolio_id):
        entry = next((row for row in _rows(self.snapshot, "portfolio_statuses") if row["portfolio_id"] == portfolio_id), None)
        if entry is not None:
            return number(entry.get("nav"))
        values = [number(row.get("mtm")) for row in self.positions if row["portfolio_id"] == portfolio_id]
        cash = _rows(self.snapshot, "cash")
        values.extend(number(row.get("nav_amount")) for row in cash if row["portfolio_id"] == portfolio_id)
        return fsum(values) if all(value is not None for value in values) and "cash" in self.snapshot else None

    def run(self, scenario, cells, prepared):
        prices = _run_cells(cells)
        rows = [item.complete(prices) if isinstance(item, _Plan) else item for item in prepared]
        rows = [self._apply_fx(row, scenario) for row in rows] if scenario.fx_shocks else rows
        cash_fx = self._cash_fx(scenario) if scenario.fx_shocks else []
        cash_by_portfolio = defaultdict(list)
        for row in cash_fx:
            cash_by_portfolio[row["portfolio_id"]].append(row)
        by_portfolio = defaultdict(list)
        for row in rows:
            by_portfolio[row["portfolio_id"]].append(row)
        nav = number((self.snapshot.get("totals") or {}).get("nav"))
        pockets = [{"portfolio_id": item["id"], "name": item["name"],
                    **_totals(by_portfolio[item["id"]], self._pocket_nav(item["id"]),
                              cash_by_portfolio[item["id"]])} for item in self.portfolios]
        totals = _totals(rows, nav, cash_fx)
        fx_terms = [row.get("fx_pnl") for row in rows if "fx_pct" in row] + [row["pnl"] for row in cash_fx]
        fx_pnl = fsum(fx_terms) if all(value is not None for value in fx_terms) else None
        market_pnl = totals["pnl"] - fx_pnl if totals["pnl"] is not None and fx_pnl is not None else None
        explain = explain_stress(rows, _rows(self.snapshot, "risk_by_factor"), market_pnl)
        return {"context": self.context, "scenario": scenario.output(), "totals": totals,
                "portfolios": pockets, "positions": rows, "explain": explain,
                **({"fx_pnl": fx_pnl, "cash_fx": cash_fx} if scenario.fx_shocks else {})}


def _totals(rows, nav, cash=()):
    known = [row["pnl"] for row in rows if row["pnl"] is not None]
    missing = len(rows) - len(known)
    cash_known = [row["pnl"] for row in cash if row["pnl"] is not None]
    values = known + cash_known
    partial = fsum(values) if values or not (rows or cash) else None
    gross_partial = fsum(map(abs, values)) if values or not (rows or cash) else None
    complete = not missing and len(cash_known) == len(cash) and nav is not None
    status = ("NOT_APPLICABLE" if not (rows or cash) and complete else "COMPLETE" if complete else
              "PARTIAL" if values else "UNAVAILABLE")
    pnl = partial if complete else None
    return {"status": status, "base_nav": nav, "stressed_nav": nav + pnl if complete else None,
            "pnl": pnl, "pnl_partial": partial, "gross_pnl": gross_partial if complete else None,
            "gross_pnl_partial": gross_partial, "pct_nav": pnl / nav * 100 if complete and nav > 0 else None,
            "positions_count": len(rows), "covered_count": len(known), "missing_count": missing,
            **({"cash_count": len(cash), "cash_covered_count": len(cash_known)} if cash else {})}
