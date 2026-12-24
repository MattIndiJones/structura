"""Explain published P&L with the pair of valuation archives frozen in the closes."""

from collections import defaultdict
from dataclasses import dataclass
from math import ceil, fsum, isclose
from typing import Callable

from sqlmodel import Session, select

from ..core.archived_valuation_attribution import explain_archived_valuations
from ..db.fund_models import FundPublication, FundRun
from ..db.models import ValuationRun
from .fund_marks import json_dict, mark_context, number
from .fund_pnl_attribution import pnl_attribution


MARKET_EFFECTS = ("time_state", "spot", "dividends", "volatility", "correlation", "rates_funding", "model_settings")
EFFECTS = (*MARKET_EFFECTS, "fx", "position_change", "mark_adjustment", "cash", "claims")
_MAX_LINES = 200
_MAX_PATH_STEPS_PER_PRICE = 25_000_000
_MAX_PATH_STEPS_PER_REQUEST = 3_000_000_000
_AMOUNT_TOLERANCE = 0.005
_PRICE_TOLERANCE = 1e-8


class ExplainPositionNotFound(ValueError):
    pass


class ExplainInterrupted(Exception):
    pass


def _zero(value):
    return 0.0 if abs(value) < 1e-9 else value


def _known_sum(values):
    known = [value for value in values if value is not None]
    return fsum(known) if known else None


def _sum_complete(values):
    values = list(values)
    return fsum(values) if all(value is not None for value in values) else None


def _residual(total, explicit):
    return None if total is None else _zero(total - (explicit or 0))


def _reconciled(residual):
    return residual is not None and abs(residual) < _AMOUNT_TOLERANCE


def _position_key(row):
    return row["portfolio_id"], row["position_key"]


def _evidence(row):
    return row.get("internal_evidence") or {}


@dataclass(frozen=True)
class _Close:
    snapshot: dict
    positions: dict
    day: str
    currency: str

    @classmethod
    def archived(cls, run: FundRun):
        snapshot = json_dict(run.result_json)
        day = run.as_of_date.isoformat()
        if (snapshot.get("as_of") != day or snapshot.get("fund_id") != run.fund_id
                or not snapshot.get("currency") or not isinstance(snapshot.get("positions"), list)):
            raise ValueError("La photographie archivée de l’arrêté est incomplète.")
        positions = {_position_key(position): position for position in snapshot["positions"]}
        if len(positions) != len(snapshot["positions"]):
            raise ValueError("Deux positions se confondent dans un arrêté source.")
        return cls(snapshot, positions, day, snapshot["currency"])

    def fx(self, currency):
        if currency == self.currency:
            return 1.0
        quote = (self.snapshot.get("fx") or {}).get(currency) or {}
        rate = number(quote.get("rate"))
        if (quote.get("qualified") is not True or quote.get("requested_asof") != self.day
                or quote.get("from_ccy") != currency or quote.get("to_ccy") != self.currency
                or rate is None or rate <= 0):
            raise ValueError("Le taux de change qualifié de l’arrêté est absent.")
        return rate


@dataclass(frozen=True)
class _Mark:
    run_id: int
    contract_version: int
    price: float
    context: dict
    work: int
    coupon_adjustable: bool


def _load_mark(position, archive, day):
    evidence = _evidence(position)
    if (archive is None or archive.run_type not in {"MTM", "GREEKS"} or archive.deal_id != position.get("deal_id")
            or archive.contract_version != evidence.get("contract_version")
            or archive.context_hash != evidence.get("context_hash") or evidence.get("valuation_date") != day):
        raise ValueError("Archive de valorisation PayScript qualifiée indisponible pour la position.")
    result = json_dict(archive.result_json)
    price = number(result.get("mtm", result.get("mtm_reference")))
    context = mark_context(archive)
    if result.get("valuation_date") != day or price is None or context is None:
        raise ValueError("La date, la marque ou l’intégrité du contexte archivé ne concorde pas.")
    if context.get("settlement_claim"):
        raise ValueError("La position a déjà été fixée et figure comme créance dans cette valorisation.")
    params = context.get("valuation_context") or {}
    n_paths, years = number(params.get("N")), number(params.get("T"))
    steps = number(params.get("steps_per_year", 52))
    underlyings = params.get("underlyings") or []
    if any(value is None or value <= 0 for value in (n_paths, years, steps)) or not underlyings:
        raise ValueError("La charge de rejeu de la valorisation archivée est inconnue.")
    grid = number(years * steps)
    grid_work = number(n_paths * ceil(grid) * len(underlyings)) if grid is not None else None
    if grid_work is None or grid_work > _MAX_PATH_STEPS_PER_PRICE:
        raise ValueError("Le produit dépasse la charge de rejeu unitaire de ce calcul.")
    coupon_adjustable = bool(result.get("settled_cash_flows") or result.get("unsettled_cash_flows"))
    return _Mark(archive.id, archive.contract_version, price, context, ceil(grid_work), coupon_adjustable)


def _identity(assets):
    return [(row.get("ticker"), row.get("name")) for row in assets]


def _matching_assets(before, after, before_mark, after_mark):
    old = _identity(before.get("underlyings") or [])
    new = after.get("underlyings") or []
    if not old or old != _identity(new):
        raise ValueError("Le panier de sous-jacents diffère entre les deux arrêtés.")
    for mark in (before_mark, after_mark):
        model = mark.context.get("valuation_context") or {}
        attached = _identity(model.get("underlyings") or [])
        if old != attached:
            raise ValueError("Le panier de l’arrêté ne concorde pas avec celui du modèle archivé.")
    return new


def _stored_local(position, fx):
    local, reporting = number(position.get("mtm_local")), number(position.get("mtm"))
    if local is None or reporting is None or not isclose(local * fx, reporting, rel_tol=0.0, abs_tol=_AMOUNT_TOLERANCE):
        raise ValueError("Le MtM local et sa conversion ne rapprochent pas l’arrêté publié.")
    return local


def _finish(row, reason=None, replayed=False):
    explicit = _known_sum(row["effects"].values())
    row["effects"]["residual"] = residual = _residual(row["pnl"], explicit)
    if reason is None and not _reconciled(residual):
        reason = "Les effets chiffrés laissent un écart avec le P&L archivé."
    row.update(status="COMPLETE" if reason is None else "PARTIAL" if explicit is not None else "UNAVAILABLE",
               reason=reason, replayed=replayed)
    return row


@dataclass
class _Line:
    row: dict
    before: dict | None
    after: dict | None
    old_fx: float | None = None
    new_fx: float | None = None
    old_mark: _Mark | None = None
    new_mark: _Mark | None = None
    assets: list | None = None
    reason: str | None = None

    @property
    def work(self):
        if self.old_mark is None or self.new_mark is None or self.reason is not None:
            return 0
        # Two basket orders share their last mark, for each of the three asset stages.
        basket_steps = 2 * len(self.assets) - 1
        return max(self.old_mark.work, self.new_mark.work) * (5 + 3 * basket_steps)

    def _explain(self, row, calculate):
        effects = row["effects"]
        if row["kind"] == "CASH":
            return _finish(row)
        if self.before is None or self.after is None:
            if not any((effects["cash"], effects["claims"])):
                return _finish(row, "L’entrée ou la sortie ne se rapproche pas d’un flux archivé.")
            effects["position_change"] = number(row["mtm_change"])
            return _finish(row)

        old_qty, new_qty = number(self.before.get("quantity")), number(self.after.get("quantity"))
        if old_qty is None or new_qty is None:
            raise ValueError("Le nominal signé ou la quantité à l’arrêté est indisponible.")
        old_local = _stored_local(self.before, self.old_fx)
        new_local = _stored_local(self.after, self.new_fx)
        effects["fx"] = old_local * (self.new_fx - self.old_fx)
        if old_qty != new_qty and not any((effects["cash"], effects["claims"])):
            return _finish(row, "La variation de quantité ou de nominal ne se rapproche pas d’un flux archivé.")
        weight = old_qty * self.new_fx
        if row["kind"] == "EQUITY":
            self._equity(row, old_qty, new_qty, old_local, new_local, weight)
            return _finish(row, replayed=True)

        old, new = self.old_mark, self.new_mark
        result = calculate(old.context, new.context)
        before_price, after_price = number(result.get("before")), number(result.get("after"))
        before_gap = None if before_price is None else (before_price - old.price) * old_qty * self.old_fx
        after_gap = None if after_price is None else (after_price - new.price) * new_qty * self.new_fx
        row["replay"] = {"before_run_id": old.run_id, "after_run_id": new.run_id,
                         "before_gap": before_gap, "after_gap": after_gap}
        if (before_price is None or after_price is None or abs(before_price - old.price) > _PRICE_TOLERANCE
                or abs(after_price - new.price) > _PRICE_TOLERANCE):
            return _finish(row, "Le rejeu ne reproduit pas les deux marques archivées.")
        model_effects = {key: number(result["effects"].get(key)) for key in MARKET_EFFECTS}
        explained_delta = _sum_complete(model_effects.values())
        if explained_delta is None or abs(explained_delta - (after_price - before_price)) > _PRICE_TOLERANCE:
            return _finish(row, "La cascade des effets ne rapproche pas la variation de prix rejouée.")
        legs = self._replayed_legs(result["underlyings"], model_effects, weight)
        effects.update({key: value * weight for key, value in model_effects.items()})
        effects["position_change"] = (new_qty - old_qty) * new.price * self.new_fx
        # A fund close lifts settled-coupon assumptions from the standalone mark.
        # Keep that reconciliation visible apart from both the model and cash.
        old_adjustment, new_adjustment = old_local - old_qty * old.price, new_local - new_qty * new.price
        row["underlyings"] = legs
        if any(abs(adjustment) >= _AMOUNT_TOLERANCE and not mark.coupon_adjustable
               for adjustment, mark in ((old_adjustment, old), (new_adjustment, new))):
            return _finish(row, "Un écart avec la marque du fonds subsiste sans coupon archivé pour l’expliquer.", replayed=True)
        effects["mark_adjustment"] = (new_adjustment - old_adjustment) * self.new_fx
        return _finish(row, replayed=True)

    def _replayed_legs(self, legs, effects, weight):
        factors = ("spot", "dividends", "volatility")
        if [row.get("index") for row in legs] != list(range(len(self.assets))):
            raise ValueError("Le détail par sous-jacent ne concorde pas avec le panier archivé.")
        prices = [{factor: number(leg.get(factor)) for factor in factors} for leg in legs]
        for factor in factors:
            total = _sum_complete(leg[factor] for leg in prices)
            if total is None or abs(total - effects[factor]) > _PRICE_TOLERANCE:
                raise ValueError("Le détail par sous-jacent ne rapproche pas l’effet agrégé du deal.")
        return [{"ticker": item.get("ticker"), "name": item.get("name"),
                 **{factor: value * weight for factor, value in leg.items()}}
                for item, leg in zip(self.assets, prices)]

    def _equity(self, row, old_qty, new_qty, old_local, new_local, weight):
        old_spot = number((self.before.get("underlyings") or [{}])[0].get("spot"))
        new_spot = number((self.after.get("underlyings") or [{}])[0].get("spot"))
        if old_spot is None or new_spot is None or old_spot <= 0 or new_spot <= 0:
            raise ValueError("Les cours de l’action à l’arrêté sont indisponibles.")
        if any(not isclose(mark, qty * spot, rel_tol=0.0, abs_tol=_AMOUNT_TOLERANCE)
               for mark, qty, spot in ((old_local, old_qty, old_spot), (new_local, new_qty, new_spot))):
            raise ValueError("Les cours et quantités ne rapprochent pas la marque de l’action.")
        impacts = {"spot": (new_spot - old_spot) * weight, "dividends": 0.0, "volatility": 0.0}
        row["effects"].update(dict.fromkeys(MARKET_EFFECTS, 0.0))
        row["effects"].update(spot=impacts["spot"], position_change=(new_qty - old_qty) * new_spot * self.new_fx,
                              mark_adjustment=0.0)
        row["underlyings"] = [{"ticker": self.after["instrument"], "name": row["name"], **impacts}]

    def explain(self, calculate):
        row = {**self.row, "effects": {**dict.fromkeys(EFFECTS), "cash": number(self.row.get("cash_change")),
                                      "claims": number(self.row.get("claims_change"))}, "underlyings": []}
        position = self.after or self.before or {}
        row.update(deal_id=position.get("deal_id"), before_archive_id=_evidence(self.before or {}).get("run_id"),
                   after_archive_id=_evidence(self.after or {}).get("run_id"))
        if self.reason:
            return _finish(row, self.reason)
        try:
            return self._explain(row, calculate)
        except (ArithmeticError, KeyError, TypeError, ValueError, IndexError, AssertionError, RuntimeError) as exc:
            reason = str(exc) if type(exc) is ValueError and str(exc) else "Le contexte du produit est incompatible avec le rejeu."
            return _finish(row, reason)


def _prepare_line(row, before, after, archives):
    key = _position_key(row)
    old, new = before.positions.get(key), after.positions.get(key)
    plan = _Line(row, old, new)
    if row["kind"] == "CASH" or old is None or new is None:
        return plan
    try:
        if old.get("currency") != new.get("currency"):
            raise ValueError("La devise de la position diffère entre les arrêtés.")
        currency = new.get("currency")
        plan.old_fx, plan.new_fx = before.fx(currency), after.fx(currency)
        if row["kind"] == "DEAL":
            plan.old_mark = _load_mark(old, archives.get(_evidence(old).get("run_id")), before.day)
            plan.new_mark = _load_mark(new, archives.get(_evidence(new).get("run_id")), after.day)
            if plan.old_mark.contract_version != plan.new_mark.contract_version:
                raise ValueError("Les termes contractuels diffèrent entre les deux versions de valorisation.")
            if any(mark.context.get("settlement_ccy") != currency for mark in (plan.old_mark, plan.new_mark)):
                raise ValueError("La devise de règlement archivée diffère de la devise de la position.")
            plan.assets = _matching_assets(old, new, plan.old_mark, plan.new_mark)
    except ValueError as exc:
        plan.reason = str(exc)
    return plan


def _summarize(rows, pnl):
    effects = {key: _known_sum(row["effects"][key] for row in rows) for key in EFFECTS}
    attributed = _known_sum(effects.values())
    effects["residual"] = residual = _residual(pnl, attributed)
    return {"pnl": pnl, "attributed_pnl": attributed, "residual": residual, "effects": effects}


@dataclass
class ArchivedPnlExplain:
    attribution: dict
    position_key: str | None
    plans: list[_Line]

    def events(self, calculate=explain_archived_valuations, should_stop: Callable[[], bool] | None = None):
        """Yield the progress and final result using only the prepared evidence."""
        total = len(self.plans)
        yield {"type": "progress", "phase": {"completed": 0, "total": total}}
        rows = []
        for index, plan in enumerate(self.plans, 1):
            if should_stop and should_stop():
                raise ExplainInterrupted()
            row = plan.explain(calculate)
            rows.append(row)
            yield {"type": "progress", "phase": {"completed": index, "total": total, "reference": row["reference"]}}
        if should_stop and should_stop():
            raise ExplainInterrupted()
        yield {"type": "result", "data": self._result(rows)}

    def _result(self, rows):
        original = self.attribution
        diagnostics = [*original["diagnostics"]]
        by_portfolio = defaultdict(list)
        for row in rows:
            by_portfolio[row["portfolio_id"]].append(row)
            if row["reason"]:
                diagnostics.append({"code": "POSITION_EXPLAIN_PARTIAL", "message": row["reason"],
                                    "portfolio_id": row["portfolio_id"], "position_key": row["position_key"]})
        portfolios = []
        for portfolio in original["portfolios"]:
            lines = by_portfolio[portfolio["portfolio_id"]]
            if self.position_key is not None and not lines:
                continue
            pnl = portfolio["pnl"] if self.position_key is None else _sum_complete(row["pnl"] for row in lines)
            summary = _summarize(lines, pnl)
            complete = (all(line["status"] == "COMPLETE" for line in lines) and _reconciled(summary["residual"])
                        and (self.position_key is not None or portfolio["status"] == "COMPLETE"))
            portfolios.append({"portfolio_id": portfolio["portfolio_id"], "name": portfolio["name"],
                               "status": "COMPLETE" if complete else "PARTIAL", "lines": lines, **summary})
        reported = original["totals"]
        pnl = reported["pnl"] if self.position_key is None else None
        if self.position_key is not None and rows:
            pnl = _sum_complete(row["pnl"] for row in rows)
        summary = _summarize(rows, pnl)
        status = original["status"]
        if status != "UNAVAILABLE":
            complete = (all(row["status"] == "COMPLETE" for row in portfolios) and _reconciled(summary["residual"])
                        and (self.position_key is not None or original["status"] == "COMPLETE"))
            status = "COMPLETE" if complete else "PARTIAL"
        coverage = {"positions": sum(row["kind"] != "CASH" for row in rows), "replayed": sum(row["replayed"] for row in rows)}
        return {"context": {**original["context"], "position_key": self.position_key}, "status": status,
                "totals": {**summary, "published_pnl": reported["pnl"],
                           "accounting_residual": reported["residual"] if self.position_key is None else None,
                           "external_flows": reported["external_flows"] if self.position_key is None else None,
                           "internal_transfers": reported["internal_transfers"] if self.position_key is None else None},
                "portfolios": portfolios, "coverage": coverage, "diagnostics": diagnostics}


def prepare_pnl_explain(session: Session, publication: FundPublication, run: FundRun, position_key: str | None = None):
    """Resolve the complete as-of basis, then detach the numerical work from the DB."""
    attribution = pnl_attribution(session, publication, run)
    if attribution["status"] == "UNAVAILABLE":
        return ArchivedPnlExplain(attribution, position_key, [])
    rows = attribution["lines"]
    if position_key is not None:
        rows = [row for row in rows if row["position_key"] == position_key]
        if not rows:
            raise ExplainPositionNotFound("Position absente des arrêtés comparés.")
    if len(rows) > _MAX_LINES:
        raise ValueError("Le fonds dépasse le périmètre de calcul interactif. Sélectionnez un deal.")
    previous_run = session.get(FundRun, attribution["context"]["previous_run_id"])
    before, after = _Close.archived(previous_run), _Close.archived(run)
    keys = {_position_key(row) for row in rows}
    ids = {run_id for close in (before, after) for key in keys
           if (run_id := _evidence(close.positions.get(key) or {}).get("run_id")) is not None}
    archives = {row.id: row for row in session.exec(select(ValuationRun).where(ValuationRun.id.in_(ids))).all()} if ids else {}
    plans = [_prepare_line(row, before, after, archives) for row in rows]
    if sum(plan.work for plan in plans) > _MAX_PATH_STEPS_PER_REQUEST:
        raise ValueError("Le budget de rejeu interactif est dépassé. Sélectionnez un deal.")
    return ArchivedPnlExplain(attribution, position_key, plans)
