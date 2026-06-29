"""Serialize / parse SQL expressions (for CHECK constraints persistence)."""
from __future__ import annotations

from sqldb.sql import ast as A
from sqldb.sql.parser import Parser


def expr_to_sql(expr: A.Expr) -> str:
    if isinstance(expr, A.Literal):
        if expr.value is None:
            return "NULL"
        if isinstance(expr.value, bool):
            return "TRUE" if expr.value else "FALSE"
        if isinstance(expr.value, str):
            return "'" + expr.value.replace("'", "''") + "'"
        return str(expr.value)
    if isinstance(expr, A.ColumnRef):
        if expr.table:
            return f"{expr.table}.{expr.name}"
        return expr.name
    if isinstance(expr, A.UnaryOp):
        if expr.op in ("IS NULL", "IS NOT NULL"):
            return f"({expr_to_sql(expr.operand)} {expr.op})"
        if expr.op == "NOT":
            return f"(NOT {expr_to_sql(expr.operand)})"
        if expr.op == "-":
            return f"(-{expr_to_sql(expr.operand)})"
        return f"({expr.op} {expr_to_sql(expr.operand)})"
    if isinstance(expr, A.BinaryOp):
        if expr.op == "IN" and isinstance(expr.right, A.FuncCall) and expr.right.name == "__list__":
            items = ", ".join(expr_to_sql(a) for a in expr.right.args)
            return f"({expr_to_sql(expr.left)} IN ({items}))"
        return f"({expr_to_sql(expr.left)} {expr.op} {expr_to_sql(expr.right)})"
    if isinstance(expr, A.FuncCall):
        args = ", ".join(expr_to_sql(a) for a in expr.args)
        return f"{expr.name}({args})"
    if isinstance(expr, A.Star):
        return "*"
    raise TypeError(type(expr))


def parse_expr_sql(text: str) -> A.Expr:
    return Parser(text).parse_expr()
