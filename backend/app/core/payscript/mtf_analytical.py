"""Prove and reprice mono-asset European PayScript cash flows under GBM."""

import ast
import math
import operator
from collections.abc import Mapping
from dataclasses import dataclass
from functools import reduce
from typing import Callable

import numpy as np
from scipy.special import ndtr

from .bindings import effective_parameters
from .exact_event_gbm import prepare_event_gbm
from .rates import build_payment_discount


class _Ineligible(ValueError):
    pass


@dataclass(frozen=True)
class _Band:
    start: float
    end: float
    slope: float
    offset: float


@dataclass(frozen=True)
class _Payoff:
    bands: tuple[_Band, ...]
    at: Callable[[float], float]
    reads_spot: bool = False
    boolean: bool = False


def _literal(value):
    return _Payoff((_Band(0., math.inf, 0., value),), lambda _: value, boolean=isinstance(value, bool))


_SPOT = _Payoff((_Band(0., math.inf, 1., 0.),), lambda s: s, reads_spot=True)
_PAY = ast.parse("if not _c['done'] and not _st['done']: pass").body[0].test
_SPOT_ARRAYS = (ast.parse("_c['spots']", mode='eval').body,
                ast.parse("_asset_values(_c, 'yield')", mode='eval').body)
_BARE_BASKET = ast.parse("sum(_c['spots']) / max(1, len(_c['spots']))", mode='eval').body
_MEMO = ast.parse("_c['memo']", mode='eval').body
_FLOW_APPEND = ast.parse("_st['flows'].append", mode='eval').body
_CMP = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
        ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}


def _same(node, pattern):
    return ast.dump(node) == ast.dump(pattern)


def _constant(node, kind):
    return isinstance(node, ast.Constant) and type(node.value) in kind


def _build_payoff(bands, at, reads_spot, *, boolean=False):
    merged = []
    for band in bands:
        if not math.isfinite(band.slope) or not math.isfinite(band.offset):
            raise _Ineligible('Coefficients de payoff non finis.')
        if merged and (band.slope, band.offset) == (merged[-1].slope, merged[-1].offset):
            merged[-1] = _Band(merged[-1].start, band.end, band.slope, band.offset)
        else:
            merged.append(band)
    if len(merged) > 256:
        raise _Ineligible('Payoff affine par morceaux trop complexe.')
    return _Payoff(tuple(merged), at, reads_spot, boolean)


def _combine(left, right, operation, coefficients, *, boolean=False):
    """Overlay two complete partitions of the positive spot axis."""
    def bands():
        i = j = 0
        while i < len(left.bands) and j < len(right.bands):
            a, b = left.bands[i], right.bands[j]
            start, end = max(a.start, b.start), min(a.end, b.end)
            yield from coefficients(start, end, a.slope, a.offset, b.slope, b.offset)
            i += a.end <= b.end
            j += b.end <= a.end

    return _build_payoff(bands(), lambda s: operation(left.at(s), right.at(s)),
                         left.reads_spot or right.reads_spot, boolean=boolean)


def _arithmetic(left, right, op):
    if op is operator.truediv and (right.reads_spot or right.at(0.) == 0.):
        raise _Ineligible('Le dénominateur doit être une constante non nulle.')

    def coefficients(a, b, m, c, n, d):
        if op is operator.mul:
            if m and n:
                raise _Ineligible('Produit de deux expressions sensibles au spot.')
            yield _Band(a, b, m*d + n*c, c*d)
        elif op is operator.truediv:
            yield _Band(a, b, m/d, c/d)
        else:
            yield _Band(a, b, op(m, n), op(c, d))

    return _combine(left, right, op, coefficients)


def _select(left, right, predicate, *, indicator=False, operation=None):
    """Split each pair of affine expressions at its only possible crossing."""
    def coefficients(a, b, m, c, n, d):
        slope = m - n
        if not slope:
            regions = ((a, b, predicate(c, d)),)
        else:
            root = (d - c) / slope
            regions = ((a, min(b, root), predicate(-slope, 0.)),
                       (max(a, root), b, predicate(slope, 0.)))
        for start, end, choose_left in regions:
            if start < end:
                if indicator:
                    yield _Band(start, end, 0., float(choose_left))
                else:
                    yield _Band(start, end, m, c) if choose_left else _Band(start, end, n, d)

    return _combine(left, right, predicate if indicator else operation, coefficients, boolean=indicator)


def _truth(value):
    return value if value.boolean else _select(value, _literal(0.), operator.ne, indicator=True)


def _not(value):
    complement = _arithmetic(_literal(1.), value, operator.sub)
    return _Payoff(complement.bands, lambda s: not value.at(s), value.reads_spot, boolean=True)


def _gate(condition, payoff):
    product = _arithmetic(condition, payoff, operator.mul)
    return _Payoff(product.bands, lambda s: payoff.at(s) if condition.at(s) else 0.,
                   product.reads_spot, boolean=payoff.boolean)


def _expression(node, params):
    if _constant(node, (int, float, bool)) and math.isfinite(node.value):
        return _literal(node.value)
    if _same(node, _BARE_BASKET):
        return _SPOT
    if isinstance(node, ast.BinOp):
        op = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
              ast.Div: operator.truediv}.get(type(node.op))
        if op is not None:
            return _arithmetic(_expression(node.left, params), _expression(node.right, params), op)
    if isinstance(node, ast.UnaryOp):
        value = _expression(node.operand, params)
        if isinstance(node.op, ast.UAdd):
            return value
        if isinstance(node.op, ast.USub):
            return _arithmetic(_literal(0.), value, operator.sub)
        if isinstance(node.op, ast.Not):
            return _not(_truth(value))
    if isinstance(node, ast.Compare) and all(type(op) in _CMP for op in node.ops):
        values = [_expression(expr, params) for expr in [node.left, *node.comparators]]
        comparisons = [_select(left, right, _CMP[type(op)], indicator=True)
                       for left, right, op in zip(values, values[1:], node.ops)]
        return reduce(_gate, comparisons) if len(comparisons) > 1 else comparisons[0]
    if isinstance(node, ast.BoolOp):
        values = [_expression(expr, params) for expr in node.values]
        # Python and/or return one operand, which is an indicator only when
        # both operands were already proved to be booleans.
        if all(value.boolean for value in values):
            return reduce(_gate, values) if isinstance(node.op, ast.And) else _not(reduce(_gate, map(_not, values)))
    if isinstance(node, ast.Call) and not node.keywords:
        return _call(node, params)
    raise _Ineligible('Expression PayScript hors des payoffs européens affines par morceaux.')


def _call(node, params):
    fn, args = node.func, node.args
    if isinstance(fn, ast.Attribute) and fn.attr == 'get' and _same(fn.value, _MEMO):
        if len(args) == 2 and _constant(args[0], (str,)) and args[0].value in params:
            return _literal(params[args[0].value])
    if isinstance(fn, ast.Name):
        if fn.id == '_sidx' and len(args) == 3 and _same(args[0], _SPOT_ARRAYS[0]):
            if _constant(args[1], (int, float)) and args[1].value == 1:
                return _SPOT
        if fn.id in ('min', 'max', '_average'):
            if len(args) == 1 and any(_same(args[0], pattern) for pattern in _SPOT_ARRAYS):
                return _SPOT
            if fn.id in ('min', 'max') and len(args) >= 2:
                predicate, operation = (operator.le, min) if fn.id == 'min' else (operator.ge, max)
                return reduce(lambda a, b: _select(a, b, predicate, operation=operation),
                              (_expression(arg, params) for arg in args))
        if fn.id == 'abs' and len(args) == 1:
            value = _expression(args[0], params)
            negative = _arithmetic(_literal(0.), value, operator.sub)
            return _select(value, negative, operator.ge, operation=max)
        if fn.id == 'int' and len(args) == 1:
            value = _expression(args[0], params)
            if value.boolean or not value.reads_spot:
                return value if value.boolean else _literal(int(value.at(0.)))
    raise _Ineligible('Fonction ou paramètre PayScript hors du périmètre analytique.')


def _cashflows(statements, params, condition=None):
    for node in statements:
        if isinstance(node, ast.Pass):
            continue
        if not isinstance(node, ast.If):
            raise _Ineligible('Instruction de mémoire, arrêt ou état PayScript hors du périmètre analytique.')
        if _same(node.test, _PAY) and not node.orelse and len(node.body) == 1:
            statement = node.body[0]
            call = statement.value if isinstance(statement, ast.Expr) else None
            if (isinstance(call, ast.Call) and _same(call.func, _FLOW_APPEND)
                    and not call.keywords and len(call.args) == 1 and isinstance(call.args[0], ast.Dict)):
                flow = call.args[0]
                if [key.value if _constant(key, (str,)) else None for key in flow.keys] == ['v', 'lbl', 'leg']:
                    amount, label, leg = flow.values
                    if _constant(label, (str,)) and _constant(leg, (int,)):
                        payoff = _expression(amount, params)
                        yield label.value, _gate(condition, payoff) if condition is not None else payoff
                        continue
            raise _Ineligible('Flux PayScript non reconnu.')
        test = _truth(_expression(node.test, params))
        yield from _cashflows(node.body, params, test if condition is None else _gate(condition, test))
        opposite = _not(test)
        yield from _cashflows(node.orelse, params, opposite if condition is None else _gate(condition, opposite))


def _normal_mass(lo, hi):
    return np.where(lo > 0., ndtr(-lo) - ndtr(-hi), ndtr(hi) - ndtr(lo))


def _moments(payoff, forward, variance, *, probabilities=False):
    if not payoff.reads_spot or variance == 0. or not np.any(forward):
        if payoff.reads_spot:
            values = np.fromiter((payoff.at(float(s)) for s in forward), dtype=float, count=len(forward))
        else:
            values = np.full_like(forward, payoff.at(0.))
        return values, (values != 0.).astype(float) if probabilities else None

    values, nonzero = np.zeros_like(forward), np.zeros_like(forward) if probabilities else None
    log_forward = np.full_like(forward, -np.inf)
    np.log(forward, where=forward > 0., out=log_forward)
    sd = math.sqrt(variance)
    # S_T = F exp(-v/2 + sqrt(v) Z). Multiplication by S_T tilts Z by sqrt(v).
    for band in payoff.bands:
        if not band.slope and not band.offset:
            continue
        lo = (math.log(band.start) - log_forward + variance/2.) / sd if band.start else -np.inf
        hi = (math.log(band.end) - log_forward + variance/2.) / sd if math.isfinite(band.end) else np.inf
        mass = _normal_mass(lo, hi)
        values += band.offset * mass
        if band.slope:
            values += band.slope * forward * _normal_mass(lo - sd, hi - sd)
        if probabilities:
            nonzero += mass
    if (zero := forward == 0.).any():
        values[zero] = payoff.at(0.)
        if probabilities:
            nonzero[zero] = values[zero] != 0.
    return values, np.clip(nonzero, 0., 1.) if probabilities else None


@dataclass(frozen=True)
class _Leg:
    observation: float
    payment: float
    label: str
    payoff: _Payoff


@dataclass(frozen=True)
class AnalyticalRepricing:
    legs: tuple[_Leg, ...]
    maturity: float
    underlying: dict
    rate: float
    curve: object
    gbm_atm_curve: bool
    discount_at: Callable[[float], float]

    def _active(self, mark):
        # Already observed amounts belong exclusively to the outer contract ledger.
        return (leg for leg in self.legs if leg.observation > mark + 1e-12
                and (leg.observation != self.maturity or mark < self.maturity - 1e-9))

    def _forward(self, mark, spot, needs_spot):
        if not needs_spot:
            return spot, 0.
        gbm = prepare_event_gbm([self.underlying], [[1.]], self.rate, [mark, self.maturity],
                                yield_curve=self.curve, gbm_atm_curve=self.gbm_atm_curve)
        variance = gbm.integrated_variance[0, 0]
        forward = spot * math.exp(gbm.log_drift[0, 0] + .5 * variance)
        if not np.isfinite(forward).all():
            raise ValueError('Niveaux forward non finis pour le repricing analytique.')
        return forward, variance

    def _rows(self, mark, spot, *, probabilities=False):
        active = tuple(self._active(mark))
        forward, variance = self._forward(mark, spot, any(leg.payoff.reads_spot for leg in active))
        for leg in active:
            df = self.discount_at(leg.payment) / self.discount_at(mark)
            amount, proba = _moments(leg.payoff, forward, variance, probabilities=probabilities)
            yield leg, df, amount, proba

    def value(self, mark, spot_over_fix):
        """Conditional value in nominal units, excluding the existing ledger."""
        spot = np.asarray(spot_over_fix, dtype=float)
        if not np.isfinite(spot).all() or (spot < 0.).any():
            raise ValueError('Le spot relatif doit être fini et positif ou nul.')
        flat = spot.ravel()
        value = np.zeros_like(flat)
        for _, df, amount, _ in self._rows(mark, flat):
            value += df * amount
        return value.reshape(spot.shape)

    def flow_rows(self, mark, spot_over_fix):
        """Conditional flow breakdown with amounts in percent of nominal."""
        spot = np.asarray([spot_over_fix], dtype=float)
        if not np.isfinite(spot).all() or (spot < 0.).any():
            raise ValueError('Le spot relatif doit être fini et positif ou nul.')
        rows = []
        for leg, df, amount, proba in self._rows(mark, spot, probabilities=True):
            expected, probability = float(amount[0]) * 100., float(proba[0])
            if not probability:
                continue
            rows.append({'t': round(leg.payment - mark, 6), 't_abs': round(leg.payment, 6),
                         'observation_t': leg.observation, 'payment_t': leg.payment,
                         'status': 'CONDITIONAL', 'lbl': leg.label, 'proba': round(probability * 100., 3),
                         'e_amount': round(expected, 6), 'amount_if_fires': round(expected / probability, 6),
                         'df': round(df, 6), 'pv': round(expected * df, 6)})
        return sorted(rows, key=lambda row: (row['t'], row['lbl']))


def _legs(script, maturity, maturity_payment_t, params):
    final_payment = maturity if maturity_payment_t is None else maturity_payment_t
    for event in script.events:
        if any(event.window_dates or ()) or any(event.releves_passes or ()):
            raise _Ineligible('Fenêtre de constatation hors du périmètre analytique.')
        body = getattr(event.fn, 'payoff_ast', None)
        if body is None:
            raise _Ineligible('Le payoff doit être issu du compilateur PayScript.')
        cashflows = tuple(_cashflows(body, params))
        if event.type == 'AT_MATURITY':
            dates = [(maturity, final_payment)]
        elif event.type == 'AT' and event.dates:
            payments = event.payment_dates or event.dates
            if len(payments) != len(event.dates):
                raise _Ineligible('Échéancier de règlement incomplet.')
            dates = [(observed, final_payment if maturity_payment_t is not None and abs(observed-maturity) < 1e-6 else paid)
                     for observed, paid in zip(event.dates, payments)]
        else:
            raise _Ineligible('Calendrier PayScript non résolu.')
        for observed, paid in dates:
            if not (math.isfinite(observed) and math.isfinite(paid) and 0. <= observed <= maturity and paid >= observed):
                raise _Ineligible('Date de constatation ou de règlement invalide.')
            for label, payoff in cashflows:
                if payoff.reads_spot and observed != maturity:
                    raise _Ineligible('Le payoff lit le spot avant la maturité.')
                yield _Leg(observed, paid, label, payoff)


def prepare_analytical_repricing(script, maturity, user_params, underlyings, *, model='constant',
                               strike_set_t=None, maturity_payment_t=None, gbm_atm_curve=False,
                               yield_curve=None, r=0., state=None, barrier_monitoring='weekly', sigma_r=0.):
    """Return a proven plan or a reason usable by automatic dispatch and diagnostics."""
    if model != 'constant' or len(underlyings) != 1 or sigma_r or barrier_monitoring != 'weekly':
        return None, 'Le repricing analytique requiert un GBM mono-sous-jacent, à taux déterministes et suivi discret.'
    if strike_set_t or script.strike_fix_dates or script.releves_realises:
        return None, 'Fixing initial différé ou fenêtre de fixing hors du périmètre analytique.'
    if script.init_fn is not None or script.has_stop:
        return None, 'Initialisation dynamique, arrêt ou exercice anticipé hors du périmètre analytique.'
    underlying = underlyings[0]
    if (underlying.get('fx_mode') not in (None, '', 'none') or underlying.get('ccyh')
            or underlying.get('sigma_fx', 0.) * underlying.get('rho_sfx', 0.)):
        return None, 'Configuration de change hors du périmètre analytique.'
    try:
        params = effective_parameters(script.params, user_params)
        memo = (state or {}).get('memo_init')
        if memo is not None and not isinstance(memo, Mapping):
            raise _Ineligible('Mémoire initiale propre à chaque trajectoire.')
        params = {name: (memo or {}).get(name, value) for name, value in params.items()}
        params = {name: float(value) for name, value in params.items()
                  if isinstance(value, (int, float)) and math.isfinite(value)}
        legs = tuple(_legs(script, maturity, maturity_payment_t, params))
        if not legs:
            raise _Ineligible('Aucun flux PayScript reconnu.')
    except (ValueError, OverflowError) as error:
        return None, str(error)
    return AnalyticalRepricing(legs, maturity, underlying, r, yield_curve, gbm_atm_curve,
                               build_payment_discount(r, yield_curve)), None
