"""Volcano-style iterator executor."""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, Iterator, List, Tuple

from sqldb.sql import ast as A
from sqldb.types import Row, Schema, Value
from sqldb.planner.planner import PlanNode
from sqldb.catalog.catalog import Catalog
from sqldb.txn.mvcc import Snapshot
from .expr import eval_expr, eval_predicate, resolve_column, EvalError


class Executor:
    def __init__(self, catalog: Catalog, snapshot: Snapshot):
        self.catalog = catalog
        self.snapshot = snapshot

    def execute(self, plan: PlanNode) -> Tuple[Schema, List[Row]]:
        rows = list(self._run(plan))
        return plan.schema, rows

    def _run(self, plan: PlanNode) -> Iterator[Row]:
        k = plan.kind
        if k == "Result":
            yield from self._result(plan)
        elif k == "SeqScan":
            yield from self._seq_scan(plan)
        elif k == "IndexScan":
            yield from self._index_scan(plan)
        elif k == "SubqueryScan":
            yield from self._run(plan.children[0])
        elif k == "Filter":
            yield from self._filter(plan)
        elif k == "NestedLoop":
            yield from self._nested_loop(plan)
        elif k == "HashJoin":
            yield from self._hash_join(plan)
        elif k == "SemiJoin":
            yield from self._semi_join(plan, anti=False)
        elif k == "AntiJoin":
            yield from self._semi_join(plan, anti=True)
        elif k == "Aggregate":
            yield from self._aggregate(plan)
        elif k == "Project":
            yield from self._project(plan)
        elif k == "Sort":
            yield from self._sort(plan)
        elif k == "Limit":
            yield from self._limit(plan)
        elif k == "Distinct":
            yield from self._distinct(plan)
        else:
            raise RuntimeError(f"Unknown plan node {k}")

    def _result(self, plan: PlanNode) -> Iterator[Row]:
        # constant select
        values = []
        # evaluate literals only
        row = Row([])
        empty_schema = Schema([])
        items = plan.props["items"]
        for it in items:
            if isinstance(it.expr, A.Literal):
                values.append(it.expr.value)
            else:
                try:
                    values.append(eval_expr(it.expr, row, empty_schema))
                except Exception:
                    values.append(None)
        yield Row(values)

    def _seq_scan(self, plan: PlanNode) -> Iterator[Row]:
        table = self.catalog.get_table(plan.props["table"])
        filt = plan.props.get("filter")
        # For multi-table, filter may reference other tables — only apply if evaluable
        for _, _, row in table.heap.scan():
            if not self.snapshot.visible(row):
                continue
            # remap to plan schema column order (unqualified)
            out = Row(list(row.values), row.xmin, row.xmax, row.row_id)
            if filt is not None:
                try:
                    if not eval_predicate(filt, out, plan.schema):
                        continue
                except EvalError:
                    # predicate needs join columns; defer
                    pass
            yield out

    def _index_scan(self, plan: PlanNode) -> Iterator[Row]:
        table = self.catalog.get_table(plan.props["table"])
        iname = plan.props["index"]
        tree = table.btree_indexes[iname]
        value = plan.props["value"]
        filt = plan.props.get("filter")
        rids = tree.search(value)
        for rid in rids:
            row = table.heap.get_by_row_id(rid)
            if row is None or not self.snapshot.visible(row):
                continue
            out = Row(list(row.values), row.xmin, row.xmax, row.row_id)
            if filt is not None:
                try:
                    if not eval_predicate(filt, out, plan.schema):
                        continue
                except EvalError:
                    pass
            yield out

    def _filter(self, plan: PlanNode) -> Iterator[Row]:
        pred = plan.props["predicate"]
        child = plan.children[0]
        for row in self._run(child):
            if eval_predicate(pred, row, child.schema):
                yield row

    def _nested_loop(self, plan: PlanNode) -> Iterator[Row]:
        left_p, right_p = plan.children
        on = plan.props.get("on")
        join_type = plan.props.get("join_type", "INNER")
        # Build combined schema for eval: left cols + right cols
        for lrow in self._run(left_p):
            matched = False
            for rrow in self._run(right_p):
                Row(lrow.values + rrow.values)
                # evaluate ON using a schema that has both — may have name collisions
                # Build temp schema with left names and right names (suffix)
                if on is None or self._eval_join_on(on, lrow, left_p.schema, rrow, right_p.schema):
                    matched = True
                    yield Row(lrow.values + rrow.values)
            if join_type == "LEFT" and not matched:
                nulls = [None] * len(right_p.schema.columns)
                yield Row(lrow.values + nulls)
            if join_type == "CROSS" and on is None:
                pass  # already emitted all

    def _eval_join_on(self, on: A.Expr, lrow: Row, lschema: Schema, rrow: Row, rschema: Schema) -> bool:
        # Resolve columns preferring table qualifier
        def eval_j(expr: A.Expr) -> Value:
            if isinstance(expr, A.Literal):
                return expr.value
            if isinstance(expr, A.ColumnRef):
                name = expr.name.lower()
                if expr.table:
                    # match alias — we only have unqualified schemas; try left then right
                    # Prefer left if column exists in left and table matches... heuristic:
                    try:
                        return lrow.values[lschema.index_of(name)]
                    except KeyError:
                        return rrow.values[rschema.index_of(name)]
                # try left first then right
                try:
                    return lrow.values[lschema.index_of(name)]
                except KeyError:
                    return rrow.values[rschema.index_of(name)]
            if isinstance(expr, A.BinaryOp):
                if expr.op == "AND":
                    return bool(eval_j(expr.left)) and bool(eval_j(expr.right))
                if expr.op == "OR":
                    return bool(eval_j(expr.left)) or bool(eval_j(expr.right))
                lhs = eval_j(expr.left)
                rhs = eval_j(expr.right)
                if lhs is None or rhs is None:
                    return False
                ops = {"=": lambda a, b: a == b, "!=": lambda a, b: a != b,
                       "<": lambda a, b: a < b, ">": lambda a, b: a > b,
                       "<=": lambda a, b: a <= b, ">=": lambda a, b: a >= b}
                return ops[expr.op](lhs, rhs)
            raise EvalError(expr)
        return bool(eval_j(on))

    def _hash_join(self, plan: PlanNode) -> Iterator[Row]:
        left_p, right_p = plan.children
        on = plan.props["on"]
        join_type = plan.props.get("join_type", "INNER")
        # extract equijoin keys
        pairs = self._equi_pairs(on)
        if not pairs:
            yield from self._nested_loop(plan)
            return
        # build hash on right; resolve each equi column to the side that owns it
        buckets: Dict[Any, List[Row]] = defaultdict(list)
        for rrow in self._run(right_p):
            key = tuple(self._join_key_part(p, lrow=None, lschema=left_p.schema,
                                            rrow=rrow, rschema=right_p.schema, side="right")
                        for p in pairs)
            buckets[key].append(rrow)
        for lrow in self._run(left_p):
            key = tuple(self._join_key_part(p, lrow=lrow, lschema=left_p.schema,
                                            rrow=None, rschema=right_p.schema, side="left")
                        for p in pairs)
            matches = buckets.get(key, [])
            if matches:
                for rrow in matches:
                    if self._eval_join_on(on, lrow, left_p.schema, rrow, right_p.schema):
                        yield Row(lrow.values + rrow.values)
            elif join_type == "LEFT":
                yield Row(lrow.values + [None] * len(right_p.schema.columns))

    def _equi_pairs(self, on: A.Expr) -> List[Tuple[A.ColumnRef, A.ColumnRef]]:
        out = []
        if isinstance(on, A.BinaryOp) and on.op == "=" and isinstance(on.left, A.ColumnRef) and isinstance(on.right, A.ColumnRef):
            out.append((on.left, on.right))
        elif isinstance(on, A.BinaryOp) and on.op == "AND":
            out.extend(self._equi_pairs(on.left))
            out.extend(self._equi_pairs(on.right))
        return out

    def _schema_has(self, schema: Schema, ref: A.ColumnRef) -> bool:
        name = ref.name.lower()
        for c in schema.columns:
            if c.name == name or c.name.endswith("." + name):
                return True
        return False

    def _join_key_part(self, pair, lrow, lschema, rrow, rschema, side: str) -> Value:
        a, b = pair
        if side == "left":
            if self._schema_has(lschema, a) and not (self._schema_has(rschema, a) and not self._schema_has(lschema, a)):
                # prefer left if column on left
                if self._schema_has(lschema, a):
                    try:
                        return resolve_column(lschema, a, lrow)
                    except EvalError:
                        pass
            if self._schema_has(lschema, a):
                return resolve_column(lschema, a, lrow)
            if self._schema_has(lschema, b):
                return resolve_column(lschema, b, lrow)
            raise EvalError(f"join key not on left: {a} / {b}")
        # right side
        if self._schema_has(rschema, b):
            return resolve_column(rschema, b, rrow)
        if self._schema_has(rschema, a):
            return resolve_column(rschema, a, rrow)
        raise EvalError(f"join key not on right: {a} / {b}")

    def _col_from(self, row: Row, schema: Schema, ref: A.ColumnRef) -> Value:
        return resolve_column(schema, ref, row)

    def _eval_side_expr(self, expr: A.Expr, row: Row, schema: Schema) -> Value:
        if isinstance(expr, A.ColumnRef):
            return resolve_column(schema, expr, row)
        if isinstance(expr, A.Literal):
            return expr.value
        return eval_expr(expr, row, schema)

    def _semi_join(self, plan: PlanNode, anti: bool = False) -> Iterator[Row]:
        """Hash semi-join / anti-join: preserve left rows that (do not) match right."""
        left_p, right_p = plan.children
        pairs: List[Tuple[A.Expr, A.Expr]] = plan.props.get("join_pairs") or []
        on = plan.props.get("on")

        # Uncorrelated EXISTS: empty pairs → match if right has any row
        if not pairs:
            right_rows = list(self._run(right_p))
            has_any = len(right_rows) > 0
            for lrow in self._run(left_p):
                if anti:
                    if not has_any:
                        yield lrow
                else:
                    if has_any:
                        yield lrow
            return

        # Build hash set of right keys (dedup)
        keys: set = set()
        for rrow in self._run(right_p):
            key = tuple(self._eval_side_expr(inner, rrow, right_p.schema) for _, inner in pairs)
            keys.add(key)

        for lrow in self._run(left_p):
            key = tuple(self._eval_side_expr(outer, lrow, left_p.schema) for outer, _ in pairs)
            matched = key in keys
            # residual ON if present (e.g. non-equality) — re-check with nested loop fallback
            if on is not None and matched and pairs:
                # key match is sufficient for equi semi-join
                pass
            if anti:
                if not matched:
                    yield lrow
            else:
                if matched:
                    yield lrow

    def _aggregate(self, plan: PlanNode) -> Iterator[Row]:
        child = plan.children[0]
        group_by: List[A.Expr] = plan.props.get("group_by") or []
        items: List[A.SelectItem] = plan.props["items"]
        groups: Dict[tuple, List[Row]] = defaultdict(list)
        for row in self._run(child):
            if group_by:
                key = tuple(eval_expr(g, row, child.schema) for g in group_by)
            else:
                key = ()
            groups[key].append(row)

        # SQL: aggregates without GROUP BY always return one row (e.g. COUNT(*) = 0)
        if not group_by and not groups:
            groups[()] = []

        for key, rows in groups.items():
            out_vals = []
            # Build output matching plan.schema / items
            # For each output column in plan.schema
            # Recompute from items and group_by
            emitted_names = []
            for g in group_by:
                if isinstance(g, A.ColumnRef):
                    out_vals.append(key[group_by.index(g)])
                    emitted_names.append(g.name.lower())
            for it in items:
                if isinstance(it.expr, A.FuncCall) and it.expr.name in ("count", "sum", "avg", "min", "max"):
                    out_vals.append(self._agg(it.expr, rows, child.schema))
                elif isinstance(it.expr, A.ColumnRef):
                    if it.expr.name.lower() in emitted_names:
                        continue  # already from group by
                    # take from first row
                    out_vals.append(resolve_column(child.schema, it.expr, rows[0]))
                elif isinstance(it.expr, A.Star):
                    continue
            # If only aggregates and no group — ensure schema length
            if not out_vals and items:
                for it in items:
                    if isinstance(it.expr, A.FuncCall):
                        out_vals.append(self._agg(it.expr, rows, child.schema))
            yield Row(out_vals)

    def _agg(self, fn: A.FuncCall, rows: List[Row], schema: Schema) -> Value:
        name = fn.name
        if name == "count":
            if not fn.args or isinstance(fn.args[0], A.Star):
                return len(rows)
            vals = [eval_expr(fn.args[0], r, schema) for r in rows]
            return sum(1 for v in vals if v is not None)
        vals = [eval_expr(fn.args[0], r, schema) for r in rows]
        vals = [v for v in vals if v is not None]
        if not vals:
            return None
        if name == "sum":
            return sum(vals)
        if name == "avg":
            return sum(vals) / len(vals)
        if name == "min":
            return min(vals)
        if name == "max":
            return max(vals)
        raise EvalError(name)

    def _project(self, plan: PlanNode) -> Iterator[Row]:
        child = plan.children[0]
        items: List[A.SelectItem] = plan.props["items"]
        # If child is Aggregate, rows already projected-ish
        if child.kind == "Aggregate":
            # Map child schema to output
            for row in self._run(child):
                # If lengths match, pass through
                if len(row.values) == len(plan.schema.columns):
                    yield row
                    continue
                # rebuild from items using child row as context — limited
                yield row
            return
        for row in self._run(child):
            values = []
            for it in items:
                if isinstance(it.expr, A.Star):
                    values.extend(row.values)
                elif isinstance(it.expr, A.ColumnRef):
                    values.append(resolve_column(child.schema, it.expr, row))
                elif isinstance(it.expr, A.FuncCall) and it.expr.name in ("count", "sum", "avg", "min", "max"):
                    # should have been handled by aggregate
                    values.append(None)
                else:
                    values.append(eval_expr(it.expr, row, child.schema))
            yield Row(values)

    def _sort(self, plan: PlanNode) -> Iterator[Row]:
        child = plan.children[0]
        order: List[A.OrderByItem] = plan.props["order_by"]
        rows = list(self._run(child))

        def keyfn(r: Row):
            keys = []
            for ob in order:
                v = eval_expr(ob.expr, r, child.schema)
                # NULLS LAST
                keys.append((v is None, v if v is not None else 0))
            return keys

        # multi-key sort with mixed directions
        for i in range(len(order) - 1, -1, -1):
            ob = order[i]
            rows.sort(key=lambda r, o=ob: (
                eval_expr(o.expr, r, child.schema) is None,
                eval_expr(o.expr, r, child.schema) if eval_expr(o.expr, r, child.schema) is not None else 0
            ), reverse=not ob.asc)
        for r in rows:
            yield r

    def _limit(self, plan: PlanNode) -> Iterator[Row]:
        child = plan.children[0]
        limit = plan.props.get("limit")
        offset = plan.props.get("offset") or 0
        n = 0
        emitted = 0
        for row in self._run(child):
            if n < offset:
                n += 1
                continue
            yield row
            emitted += 1
            n += 1
            if limit is not None and emitted >= limit:
                break

    def _distinct(self, plan: PlanNode) -> Iterator[Row]:
        seen = set()
        for row in self._run(plan.children[0]):
            t = tuple(row.values)
            if t not in seen:
                seen.add(t)
                yield row
