"""Batch execution for a checked subset of the existing PayScript compiler."""

import ast
from dataclasses import dataclass
from functools import lru_cache
import math
import operator

import numpy as np


class UnsupportedBatch(ValueError):
    """The original scalar interpreter must handle this execution."""


@dataclass(frozen=True)
class RepeatedBatchMemo:
    """One inherited contract state for each group of inner paths."""

    states: list[dict]
    repetitions: int

    def expand(self):
        return [state for state in self.states for _ in range(self.repetitions)]


_ARITHMETIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}
_COMPARISON = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
               ast.GtE: operator.ge, ast.Eq: operator.eq, ast.NotEq: operator.ne}
_INTEGER_LIMIT = 2 ** 53 - 1
_MULTIPLICATION_LIMIT = 2 ** 26


def _literal(node, kind):
    if isinstance(node, ast.Constant) and type(node.value) is kind:
        return node.value
    raise UnsupportedBatch


def _subscript(node, name):
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == name:
        return _literal(node.slice, str)
    raise UnsupportedBatch


def _checked_number(value):
    if isinstance(value, (bool, np.bool_)):
        raise UnsupportedBatch
    if isinstance(value, (int, np.integer)):
        if abs(int(value)) <= _INTEGER_LIMIT:
            return value
    elif isinstance(value, (float, np.float64)) and math.isfinite(value):
        return value
    raise UnsupportedBatch


def _arithmetic(op, left, right):
    # NumPy integer arrays wrap. Refuse values outside a conservative exact range
    # before dispatching, including when a memo cell was updated by a subset.
    for value in (left, right):
        dtype = np.asarray(value).dtype
        if dtype == bool:
            raise UnsupportedBatch
        if op is operator.mul and np.issubdtype(dtype, np.integer) and np.any(
                np.abs(value) > _MULTIPLICATION_LIMIT):
            raise UnsupportedBatch
    answer = op(left, right)
    if np.any(np.abs(answer) > _INTEGER_LIMIT):
        raise UnsupportedBatch
    return answer


def _is_comparison(node):
    return isinstance(node, ast.Compare) or (
        isinstance(node, ast.BoolOp) and all(_is_comparison(value) for value in node.values)
    )


def _expression(node):
    if isinstance(node, ast.Constant):
        value = _checked_number(node.value)
        return lambda row, indices: value
    if isinstance(node, ast.Subscript):
        key = _subscript(node, "_c")
        if key == "index":
            return lambda row, indices: row.observation_ranks[indices]
        if key == "t":
            return lambda row, indices: row.when
        raise UnsupportedBatch
    if isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
        op = _ARITHMETIC[type(node.op)]
        left, right = _expression(node.left), _expression(node.right)
        return lambda row, indices: _arithmetic(op, left(row, indices), right(row, indices))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub, ast.Not)):
        unary = operator.pos if isinstance(node.op, ast.UAdd) else (
            operator.neg if isinstance(node.op, ast.USub) else np.logical_not
        )
        operand = _expression(node.operand)
        return lambda row, indices: unary(operand(row, indices))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _COMPARISON:
        compare = _COMPARISON[type(node.ops[0])]
        left, right = _expression(node.left), _expression(node.comparators[0])
        return lambda row, indices: compare(left(row, indices), right(row, indices))
    if isinstance(node, ast.BoolOp) and _is_comparison(node):
        combine = np.logical_and if isinstance(node.op, ast.And) else np.logical_or
        values = tuple(_expression(value) for value in node.values)

        def boolean(row, indices):
            answer = values[0](row, indices)
            for value in values[1:]:
                answer = combine(answer, value(row, indices))
            return answer

        return boolean
    if not isinstance(node, ast.Call) or node.keywords:
        raise UnsupportedBatch
    if isinstance(node.func, ast.Attribute):
        if node.func.attr == "get" and _subscript(node.func.value, "_c") == "memo" and len(node.args) == 2:
            name = _literal(node.args[0], str)
            if _literal(node.args[1], int) == 0:
                return lambda row, indices: row.memo_value(name, indices)
        raise UnsupportedBatch
    if not isinstance(node.func, ast.Name):
        raise UnsupportedBatch
    name = node.func.id
    if name in ("min", "max"):
        if len(node.args) == 1 and _subscript(node.args[0], "_c") == "spots":
            return lambda row, indices: row.basket_value(name, indices)
        if len(node.args) < 2:
            raise UnsupportedBatch
        expressions = tuple(_expression(arg) for arg in node.args)
        compare = operator.lt if name == "min" else operator.gt

        def extremum(row, indices):
            answer = expressions[0](row, indices)
            for expr in expressions[1:]:
                value = expr(row, indices)
                answer = np.where(compare(value, answer), value, answer)
            return answer

        return extremum
    if name == "int" and len(node.args) == 1 and _is_comparison(node.args[0]):
        operand = _expression(node.args[0])
        return lambda row, indices: np.asarray(operand(row, indices), dtype=np.int64)
    if name == "_pobs" and len(node.args) == 2 and isinstance(node.args[0], ast.Name) and node.args[0].id == "_c":
        name = _literal(node.args[1], str)
        return lambda row, indices: row.observation_parameter(name, indices)
    if name == "_sidx" and len(node.args) == 3 and _subscript(node.args[0], "_c") == "spots":
        position = _literal(node.args[1], int)
        if position >= 1:
            return lambda row, indices: row.spots[position - 1, indices]
    raise UnsupportedBatch


_GUARD = ast.parse("not _c['done'] and not _st['done']", mode="eval").body
_STOP = ast.parse("_st['done'] = True\nreturn").body


def _instruction(node):
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
        if isinstance(target, ast.Subscript) and _subscript(target.value, "_c") == "memo":
            return ("set", _literal(target.slice, str), _expression(node.value))
    if isinstance(node, ast.If):
        if ast.dump(node.test) == ast.dump(_GUARD) and not node.orelse:
            if [ast.dump(stmt) for stmt in node.body] == [ast.dump(stmt) for stmt in _STOP]:
                return ("stop",)
            if len(node.body) == 1 and isinstance(node.body[0], ast.Expr):
                call = node.body[0].value
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "append" and _subscript(call.func.value, "_st") == "flows"
                        and len(call.args) == 1 and isinstance(call.args[0], ast.Dict)):
                    payload = {_literal(key, str): value for key, value in
                               zip(call.args[0].keys, call.args[0].values, strict=True)}
                    return ("pay", _expression(payload["v"]), _literal(payload["lbl"], str),
                            _literal(payload["leg"], int))
        return ("if", _expression(node.test), _body(node.body), _body(node.orelse))
    if isinstance(node, ast.Pass):
        return ("pass",)
    raise UnsupportedBatch


def _body(nodes):
    return tuple(_instruction(node) for node in nodes)


@lru_cache(maxsize=256)
def payoff_ast(body):
    """Transpiled statements from the trusted parser, shared by payoff analyses."""
    return tuple(ast.parse(body).body)


@lru_cache(maxsize=256)
def compile_batch_program(body):
    """Compile only grammar emitted by the existing compiler, with no new eval."""
    try:
        return _body(payoff_ast(body))
    except (UnsupportedBatch, SyntaxError):
        return None


class _Batch:
    def __init__(self, count, params, inherited):
        self.count = count
        self.params = params
        self.inherited = inherited
        self.memo = {}
        self.parameter_tables = {}
        self.ranks = np.zeros(count, dtype=np.int64)
        self.observation_ranks = self.ranks.copy()
        self.active = np.ones(count, dtype=bool)
        self.cash = np.zeros(count)
        self.pv = np.zeros(count)
        self.when = 0.
        self.disc = 1.
        self.basket = {}

    def memo_value(self, name, indices):
        if name not in self.memo:
            default = self.params.get(name, 0)
            if isinstance(self.inherited, RepeatedBatchMemo):
                group_values = [_checked_number(state.get(name, default)) for state in self.inherited.states]
                values = np.repeat(group_values, self.inherited.repetitions)
            elif isinstance(self.inherited, (list, tuple)):
                values = np.asarray([_checked_number(state.get(name, default) if state else default)
                                     for state in self.inherited])
            else:
                value = self.inherited.get(name, default) if self.inherited else default
                values = np.full(self.count, _checked_number(value))
            self.memo[name] = values
        return self.memo[name][indices]

    def memo_write(self, name, indices, values):
        if np.asarray(values).dtype == bool:
            raise UnsupportedBatch
        self.memo_value(name, indices)
        current = self.memo[name]
        dtype = np.result_type(current.dtype, np.asarray(values).dtype)
        if dtype != current.dtype:
            current = self.memo[name] = current.astype(dtype)
        current[indices] = values

    def observation_parameter(self, name, indices):
        if name in self.memo:
            return self.memo[name][indices]
        if name not in self.parameter_tables:
            value = self.params.get(name)
            if isinstance(self.inherited, RepeatedBatchMemo):
                if any(name in state for state in self.inherited.states):
                    raise UnsupportedBatch
            elif isinstance(self.inherited, (list, tuple)):
                # Per-path replacements can be heterogeneous schedules. Only
                # treat a shared input as one table without copying the rest.
                if any(state and name in state for state in self.inherited):
                    raise UnsupportedBatch
            elif self.inherited:
                value = self.inherited.get(name, value)
            if isinstance(value, (list, tuple)):
                if not value:
                    raise UnsupportedBatch
                value = np.asarray([_checked_number(item) for item in value])
            else:
                value = _checked_number(value)
            self.parameter_tables[name] = value
        value = self.parameter_tables[name]
        if isinstance(value, np.ndarray):
            return value[np.clip(self.observation_ranks[indices] - 1, 0, len(value) - 1)]
        return value

    def basket_value(self, name, indices):
        if name not in self.basket:
            compare = operator.lt if name == "min" else operator.gt
            levels = self.spots[0]
            for next_levels in self.spots[1:]:
                levels = np.where(compare(next_levels, levels), next_levels, levels)
            self.basket[name] = levels
        return self.basket[name][indices]

    def execute(self, program, indices):
        for op, *args in program:
            if not len(indices):
                break
            if op == "set":
                name, value = args
                self.memo_write(name, indices, value(self, indices))
            elif op == "pay":
                value = args[0](self, indices)
                discount = self.disc[indices] if np.ndim(self.disc) else self.disc
                self.pv[indices] += value * discount
                self.cash[indices] += value
            elif op == "stop":
                self.active[indices] = False
                return
            elif op == "if":
                condition, yes, no = args
                mask = np.broadcast_to(np.asarray(condition(self, indices), dtype=bool), indices.shape)
                self.execute(yes, indices[mask])
                self.execute(no, indices[~mask])
                indices = indices[self.active[indices]]


def evaluate_batch(initializer, events, params, inherited, index_offset, initial_spots, count, *,
                   array_payoffs=False):
    """Inputs contain actual observation levels, dated discounts and schedule ranks."""
    batch = _Batch(count, params, None)
    paths = np.arange(count)
    if initializer:
        batch.spots = initial_spots
        batch.execute(initializer, paths)
    ranks = np.asarray(index_offset)
    if not np.issubdtype(ranks.dtype, np.integer) or np.any((ranks > _INTEGER_LIMIT) | (ranks < -_INTEGER_LIMIT)):
        raise UnsupportedBatch
    batch.ranks[:] = ranks
    batch.inherited = inherited
    batch.parameter_tables.clear()
    if inherited:
        for name, defaults in batch.memo.items():
            if isinstance(inherited, RepeatedBatchMemo):
                overrides = [(_checked_number(state[name]) if name in state else None)
                             for state in inherited.states]
                if all(value is not None for value in overrides):
                    values = np.repeat(overrides, inherited.repetitions)
                elif all(value is None for value in overrides):
                    values = defaults
                else:
                    present = np.repeat([value is not None for value in overrides], inherited.repetitions)
                    data = np.repeat([0 if value is None else value for value in overrides], inherited.repetitions)
                    values = np.where(present, data, defaults)
            else:
                override = inherited if isinstance(inherited, (list, tuple)) else [inherited] * count
                values = np.asarray([_checked_number(state.get(name, defaults[i]) if state else defaults[i])
                                     for i, state in enumerate(override)])
            batch.memo[name] = values
    for program, when, observation, increment, rank, spots, discount in events:
        paths = paths[batch.active[paths]]
        if not len(paths):
            break
        if increment:
            batch.ranks[paths] += 1
        if observation:
            if rank is not None and not isinstance(rank, (int, np.integer)):
                raise UnsupportedBatch
            batch.observation_ranks[paths] = batch.ranks[paths] if rank is None else rank
        batch.when, batch.spots, batch.disc = when, spots, discount
        batch.basket.clear()
        batch.execute(program, paths)
    if array_payoffs:
        return batch.pv, batch.cash
    return batch.pv.tolist(), batch.cash.tolist()
