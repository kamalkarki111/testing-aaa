"""Expression evaluation."""
from __future__ import annotations

import re
from typing import Optional

from sqldb.sql import ast as A
from sqldb.types import Row, Schema, Value


class EvalError(Exception):
    pass


def resolve_column(schema: Schema, ref: A.ColumnRef, row: Row, alt_schemas=None) -> Value:
    name = ref.name.lower()
    # try exact unqualified name
    try:
        return row.values[schema.index_of(name)]
    except KeyError:
        pass
    if ref.table:
        qual = f"{ref.table.lower()}.{name}"
        try:
            return row.values[schema.index_of(qual)]
        except KeyError:
            pass
        # qualified ref but schema only has bare names (common after rewrite)
        try:
            return row.values[schema.index_of(name)]
        except KeyError:
            pass
    # fuzzy: endswith .name or case-insensitive match
    for i, c in enumerate(schema.columns):
        cn = c.name.lower()
        if cn == name or cn.endswith("." + name) or cn.split(".")[-1] == name:
            return row.values[i]
    raise EvalError(f"Unknown column {ref}")


def eval_expr(expr: A.Expr, row: Row, schema: Schema) -> Value:
    if isinstance(expr, A.Literal):
        return expr.value
    if isinstance(expr, A.ColumnRef):
        return resolve_column(schema, expr, row)
    if isinstance(expr, A.Star):
        raise EvalError("Cannot evaluate *")
    if isinstance(expr, A.UnaryOp):
        if expr.op == "NOT":
            v = eval_expr(expr.operand, row, schema)
            return not bool(v)
        if expr.op == "-":
            v = eval_expr(expr.operand, row, schema)
            return None if v is None else -v
        if expr.op == "IS NULL":
            return eval_expr(expr.operand, row, schema) is None
        if expr.op == "IS NOT NULL":
            return eval_expr(expr.operand, row, schema) is not None
        raise EvalError(expr.op)
    if isinstance(expr, A.BinaryOp):
        if expr.op == "AND":
            return bool(eval_expr(expr.left, row, schema)) and bool(eval_expr(expr.right, row, schema))
        if expr.op == "OR":
            return bool(eval_expr(expr.left, row, schema)) or bool(eval_expr(expr.right, row, schema))
        if expr.op == "IN":
            left = eval_expr(expr.left, row, schema)
            if isinstance(expr.right, A.FuncCall) and expr.right.name == "__list__":
                vals = [eval_expr(a, row, schema) for a in expr.right.args]
                return left in vals
            return False
        if expr.op == "LIKE":
            left = eval_expr(expr.left, row, schema)
            right = eval_expr(expr.right, row, schema)
            if left is None or right is None:
                return False
            pat = "^" + re.escape(str(right)).replace("%", ".*").replace("_", ".") + "$"
            return re.match(pat, str(left), re.IGNORECASE) is not None
        lhs = eval_expr(expr.left, row, schema)
        rhs = eval_expr(expr.right, row, schema)
        if lhs is None or rhs is None:
            return None
        if expr.op == "=":
            return lhs == rhs
        if expr.op == "!=":
            return lhs != rhs
        if expr.op == "<":
            return lhs < rhs
        if expr.op == ">":
            return lhs > rhs
        if expr.op == "<=":
            return lhs <= rhs
        if expr.op == ">=":
            return lhs >= rhs
        if expr.op == "+":
            return lhs + rhs
        if expr.op == "-":
            return lhs - rhs
        if expr.op == "*":
            return lhs * rhs
        if expr.op == "/":
            return lhs / rhs if rhs != 0 else None
        if expr.op == "%":
            return lhs % rhs if rhs != 0 else None
        raise EvalError(expr.op)
    if isinstance(expr, A.FuncCall):
        # non-aggregate functions only here
        if expr.name == "abs":
            v = eval_expr(expr.args[0], row, schema)
            return None if v is None else abs(v)
        if expr.name == "upper":
            v = eval_expr(expr.args[0], row, schema)
            return None if v is None else str(v).upper()
        if expr.name == "lower":
            v = eval_expr(expr.args[0], row, schema)
            return None if v is None else str(v).lower()
        if expr.name == "length":
            v = eval_expr(expr.args[0], row, schema)
            return None if v is None else len(str(v))
        # aggregates handled by Aggregate operator
        raise EvalError(f"Function {expr.name} not in scalar context")
    raise EvalError(type(expr))


def eval_predicate(expr: Optional[A.Expr], row: Row, schema: Schema) -> bool:
    if expr is None:
        return True
    v = eval_expr(expr, row, schema)
    return bool(v)
