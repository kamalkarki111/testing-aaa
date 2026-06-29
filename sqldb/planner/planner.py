"""Cost-based query planner producing physical plans (incl. subquery → semi/anti-join rewrite)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from sqldb.sql import ast as A
from sqldb.catalog.catalog import Catalog, TableInfo
from sqldb.types import Schema, ColumnDef, SqlType
from . import cost as C


@dataclass
class PlanNode:
    kind: str
    cost: C.Cost
    schema: Schema
    children: List["PlanNode"] = field(default_factory=list)
    props: Dict[str, Any] = field(default_factory=dict)

    def explain(self, indent: int = 0) -> str:
        pad = "  " * indent
        lines = [
            f"{pad}{self.kind}  (cost={self.cost.startup:.2f}..{self.cost.total:.2f} rows={self.cost.rows:.0f})"
        ]
        for k, v in self.props.items():
            if k.startswith("_"):
                continue
            lines.append(f"{pad}  {k}: {v}")
        for ch in self.children:
            lines.append(ch.explain(indent + 1))
        return "\n".join(lines)


@dataclass
class _SubqueryJoin:
    """Rewrite target: semi-join or anti-join derived from IN/EXISTS subquery."""
    kind: str  # SemiJoin | AntiJoin
    subquery: A.SelectStmt
    # equijoin pairs (outer_expr, inner_expr) — typically ColumnRefs
    join_pairs: List[Tuple[A.Expr, A.Expr]] = field(default_factory=list)
    # residual predicates on the combined row (rare)
    residual: Optional[A.Expr] = None


def _and_split(expr: Optional[A.Expr]) -> List[A.Expr]:
    if expr is None:
        return []
    if isinstance(expr, A.BinaryOp) and expr.op == "AND":
        return _and_split(expr.left) + _and_split(expr.right)
    return [expr]


def _and_combine(parts: List[A.Expr]) -> Optional[A.Expr]:
    if not parts:
        return None
    out = parts[0]
    for p in parts[1:]:
        out = A.BinaryOp("AND", out, p)
    return out


def _collect_column_refs(expr: Optional[A.Expr]) -> List[A.ColumnRef]:
    if expr is None:
        return []
    if isinstance(expr, A.ColumnRef):
        return [expr]
    if isinstance(expr, A.BinaryOp):
        return _collect_column_refs(expr.left) + _collect_column_refs(expr.right)
    if isinstance(expr, A.UnaryOp):
        return _collect_column_refs(expr.operand)
    if isinstance(expr, A.FuncCall):
        out = []
        for a in expr.args:
            out.extend(_collect_column_refs(a))
        return out
    if isinstance(expr, (A.InSubquery, A.ExistsExpr, A.SubqueryExpr)):
        return []
    return []


def _subquery_aliases(sub: A.SelectStmt) -> Set[str]:
    aliases: Set[str] = set()
    if sub.from_table is not None:
        aliases.add((sub.from_table.alias or sub.from_table.name).lower())
        for j in sub.joins:
            aliases.add((j.table.alias or j.table.name).lower())
    return aliases


def _is_outer_ref(ref: A.ColumnRef, inner_aliases: Set[str], outer_aliases: Set[str]) -> bool:
    if ref.table:
        t = ref.table.lower()
        if t in inner_aliases:
            return False
        if t in outer_aliases:
            return True
        # unknown qualifier: treat as outer if not inner
        return t not in inner_aliases
    # unqualified: if name only exists on outer, it's outer; if only on inner, inner.
    # Ambiguous → prefer inner (standard correlation uses qualification or unique names).
    return False


def _split_correlated_preds(
    where: Optional[A.Expr],
    inner_aliases: Set[str],
    outer_aliases: Set[str],
) -> Tuple[List[A.BinaryOp], Optional[A.Expr]]:
    """Split WHERE into equijoin correlation predicates vs pure inner predicates."""
    corr: List[A.BinaryOp] = []
    inner_parts: List[A.Expr] = []
    for term in _and_split(where):
        if (
            isinstance(term, A.BinaryOp)
            and term.op == "="
            and isinstance(term.left, A.ColumnRef)
            and isinstance(term.right, A.ColumnRef)
        ):
            lt = term.left.table.lower() if term.left.table else None
            rt = term.right.table.lower() if term.right.table else None
            l_outer = lt is not None and lt in outer_aliases
            r_outer = rt is not None and rt in outer_aliases
            l_inner = lt is not None and lt in inner_aliases
            r_inner = rt is not None and rt in inner_aliases
            # Correlated equijoin: one side outer alias, other side inner (or unqualified inner)
            if (l_outer and (r_inner or rt is None)) or (r_outer and (l_inner or lt is None)):
                corr.append(term)
                continue
            if l_outer or r_outer:
                corr.append(term)
                continue
        refs = _collect_column_refs(term)
        if any(ref.table and ref.table.lower() in outer_aliases for ref in refs):
            if isinstance(term, A.BinaryOp) and term.op == "=":
                corr.append(term)  # type: ignore
                continue
        inner_parts.append(term)
    return corr, _and_combine(inner_parts)


def _corr_to_pairs(corr: List[A.BinaryOp], outer_aliases: Set[str], inner_aliases: Set[str]) -> List[Tuple[A.Expr, A.Expr]]:
    pairs = []
    for term in corr:
        left, right = term.left, term.right
        l_is_outer = (
            isinstance(left, A.ColumnRef)
            and left.table
            and left.table.lower() in outer_aliases
        )
        r_is_outer = (
            isinstance(right, A.ColumnRef)
            and right.table
            and right.table.lower() in outer_aliases
        )
        if l_is_outer and not r_is_outer:
            pairs.append((left, right))
        elif r_is_outer and not l_is_outer:
            pairs.append((right, left))
        else:
            # default: left=outer, right=inner
            pairs.append((left, right))
    return pairs


def _extract_subquery_joins(
    where: Optional[A.Expr],
    outer_aliases: Set[str],
) -> Tuple[Optional[A.Expr], List[_SubqueryJoin]]:
    """Rewrite IN/EXISTS subquery predicates into semi/anti-join descriptors."""
    remaining: List[A.Expr] = []
    joins: List[_SubqueryJoin] = []

    for term in _and_split(where):
        if isinstance(term, A.InSubquery):
            sub = term.subquery
            inner_aliases = _subquery_aliases(sub)
            # correlation predicates inside subquery WHERE
            corr_terms, inner_where = _split_correlated_preds(sub.where, inner_aliases, outer_aliases)
            pairs = _corr_to_pairs(corr_terms, outer_aliases, inner_aliases)
            # IN adds outer_expr = first projected column of subquery
            if not sub.items:
                raise ValueError("IN subquery must project at least one column")
            # Use first select item as inner key (column or alias)
            first = sub.items[0].expr
            if isinstance(first, A.ColumnRef):
                inner_key: A.Expr = first
            elif sub.items[0].alias:
                inner_key = A.ColumnRef(sub.items[0].alias)
            else:
                inner_key = first
            pairs.append((term.expr, inner_key))
            # rewrite subquery with only inner predicates
            sub2 = A.SelectStmt(
                items=sub.items,
                from_table=sub.from_table,
                joins=list(sub.joins),
                where=inner_where,
                group_by=list(sub.group_by),
                having=sub.having,
                order_by=list(sub.order_by),
                limit=sub.limit,
                offset=sub.offset,
                distinct=sub.distinct,
            )
            joins.append(
                _SubqueryJoin(
                    kind="AntiJoin" if term.negated else "SemiJoin",
                    subquery=sub2,
                    join_pairs=pairs,
                )
            )
            continue

        if isinstance(term, A.ExistsExpr):
            sub = term.subquery
            inner_aliases = _subquery_aliases(sub)
            corr_terms, inner_where = _split_correlated_preds(sub.where, inner_aliases, outer_aliases)
            pairs = _corr_to_pairs(corr_terms, outer_aliases, inner_aliases)
            # If no correlation pairs, EXISTS is true if subquery non-empty (cross semi)
            sub2 = A.SelectStmt(
                items=sub.items if sub.items else [A.SelectItem(A.Literal(1), "one")],
                from_table=sub.from_table,
                joins=list(sub.joins),
                where=inner_where,
                group_by=list(sub.group_by),
                having=sub.having,
                order_by=[],
                limit=sub.limit,
                offset=sub.offset,
                distinct=sub.distinct,
            )
            joins.append(
                _SubqueryJoin(
                    kind="AntiJoin" if term.negated else "SemiJoin",
                    subquery=sub2,
                    join_pairs=pairs,
                )
            )
            continue

        # NOT (EXISTS ...) already handled by ExistsExpr.negated
        if isinstance(term, A.UnaryOp) and term.op == "NOT" and isinstance(term.operand, A.ExistsExpr):
            ex = term.operand
            ex2 = A.ExistsExpr(ex.subquery, negated=True)
            rw, js = _extract_subquery_joins(ex2, outer_aliases)
            joins.extend(js)
            if rw:
                remaining.append(rw)
            continue

        remaining.append(term)

    return _and_combine(remaining), joins


class Planner:
    def __init__(self, catalog: Catalog, stats: Optional[Dict[str, Dict]] = None):
        self.catalog = catalog
        self.stats = stats or {}
        self._subq_counter = 0

    def plan(self, stmt: A.SelectStmt) -> PlanNode:
        if stmt.from_table is None:
            schema = Schema([ColumnDef(it.alias or f"col{i}", SqlType.TEXT) for i, it in enumerate(stmt.items)])
            return PlanNode("Result", C.Cost(0, 0.01, 1), schema, props={"items": stmt.items})

        tables: Dict[str, TableInfo] = {}
        aliases: Dict[str, str] = {}  # alias -> table name (base)
        outer_aliases: Set[str] = set()

        def register(ref: A.TableRef):
            alias = (ref.alias or ref.name).lower()
            outer_aliases.add(alias)
            if ref.subquery is None:
                t = self.catalog.get_table(ref.name)
                tables[alias] = t
                aliases[alias] = t.name
            else:
                aliases[alias] = alias

        register(stmt.from_table)
        for j in stmt.joins:
            register(j.table)

        # Rewrite WHERE subquery predicates → semi/anti joins
        remaining_where, sub_joins = _extract_subquery_joins(stmt.where, outer_aliases)

        # FROM item (table or subquery)
        base_alias = (stmt.from_table.alias or stmt.from_table.name).lower()
        plan = self._plan_from_item(stmt.from_table, remaining_where if not stmt.joins and not sub_joins else None)

        for j in stmt.joins:
            right = self._plan_from_item(j.table, None)
            plan = self._plan_join(plan, right, j, tables)

        # Apply semi/anti joins from subquery rewrite
        for sj in sub_joins:
            right = self._plan_subquery_branch(sj.subquery)
            on_expr = self._pairs_to_on(sj.join_pairs)
            sel = 0.3 if sj.kind == "SemiJoin" else 0.7
            # cost like hash semi-join
            join_cost = C.cost_hash_join(plan.cost, right.cost, sel)
            # output rows only from left
            join_cost.rows = max(1.0, plan.cost.rows * sel)
            plan = PlanNode(
                sj.kind,
                join_cost,
                plan.schema,  # semi/anti preserve left schema
                [plan, right],
                {
                    "on": on_expr,
                    "join_pairs": sj.join_pairs,
                    "method": "hash_semi" if sj.kind == "SemiJoin" else "hash_anti",
                    "rewrite": "subquery",
                },
            )

        if remaining_where:
            plan = PlanNode(
                "Filter",
                C.Cost(plan.cost.startup, plan.cost.total + plan.cost.rows * C.CPU_OPERATOR_COST,
                       plan.cost.rows * 0.5),
                plan.schema,
                [plan],
                {"predicate": remaining_where},
            )

        has_agg = any(self._is_agg(it.expr) for it in stmt.items)
        if stmt.group_by or has_agg:
            plan = self._plan_aggregate(plan, stmt)

        out_schema, proj = self._projection_schema(plan.schema, stmt.items, tables)
        plan = PlanNode(
            "Project",
            C.Cost(plan.cost.startup, plan.cost.total + plan.cost.rows * C.CPU_OPERATOR_COST, plan.cost.rows),
            out_schema,
            [plan],
            {"items": stmt.items, "proj": proj},
        )

        if stmt.distinct:
            plan = PlanNode(
                "Distinct",
                C.cost_sort(plan.cost, plan.cost.rows),
                plan.schema,
                [plan],
            )

        if stmt.having:
            plan = PlanNode(
                "Filter",
                C.Cost(plan.cost.startup, plan.cost.total + plan.cost.rows * C.CPU_OPERATOR_COST,
                       plan.cost.rows * 0.5),
                plan.schema,
                [plan],
                {"predicate": stmt.having},
            )

        if stmt.order_by:
            plan = PlanNode(
                "Sort",
                C.cost_sort(plan.cost, plan.cost.rows),
                plan.schema,
                [plan],
                {"order_by": stmt.order_by},
            )

        if stmt.limit is not None or stmt.offset is not None:
            rows = plan.cost.rows
            if stmt.offset:
                rows = max(0, rows - stmt.offset)
            if stmt.limit is not None:
                rows = min(rows, stmt.limit)
            plan = PlanNode(
                "Limit",
                C.Cost(plan.cost.startup, plan.cost.total, rows),
                plan.schema,
                [plan],
                {"limit": stmt.limit, "offset": stmt.offset or 0},
            )

        return plan

    def _pairs_to_on(self, pairs: List[Tuple[A.Expr, A.Expr]]) -> Optional[A.Expr]:
        if not pairs:
            return None
        parts = [A.BinaryOp("=", a, b) for a, b in pairs]
        return _and_combine(parts)

    def _plan_from_item(self, ref: A.TableRef, where: Optional[A.Expr]) -> PlanNode:
        alias = (ref.alias or ref.name).lower()
        if ref.subquery is not None:
            subplan = self.plan(ref.subquery)
            # wrap as SubqueryScan with alias-qualified schema optional
            schema = subplan.schema
            return PlanNode(
                "SubqueryScan",
                subplan.cost,
                schema,
                [subplan],
                {"alias": alias},
            )
        table = self.catalog.get_table(ref.name)
        return self._plan_scan(alias, table, where)

    def _plan_subquery_branch(self, sub: A.SelectStmt) -> PlanNode:
        """Plan rewritten subquery body for semi/anti-join.

        Use SELECT * when there is no GROUP BY so join/correlation keys remain
        visible on the right input (EXISTS often projects a constant).
        """
        if not sub.group_by and not any(
            isinstance(it.expr, A.FuncCall) and it.expr.name in ("count", "sum", "avg", "min", "max")
            for it in sub.items
        ):
            sub = A.SelectStmt(
                items=[A.SelectItem(A.Star())],
                from_table=sub.from_table,
                joins=list(sub.joins),
                where=sub.where,
                group_by=[],
                having=None,
                order_by=[],
                limit=sub.limit,
                offset=sub.offset,
                distinct=False,
            )
        return self.plan(sub)

    def _table_stats(self, t: TableInfo) -> Tuple[float, float]:
        st = self.stats.get(t.name, {})
        rows = float(st.get("rows", 1000))
        pages = float(st.get("pages", max(1, rows / 100)))
        return rows, pages

    def _plan_scan(self, alias: str, table: TableInfo, where: Optional[A.Expr]) -> PlanNode:
        rows, pages = self._table_stats(table)
        idx_plan = self._try_index_scan(alias, table, where, rows, pages)
        seq = PlanNode(
            "SeqScan",
            C.cost_seq_scan(pages, rows, 1.0),
            self._alias_schema(table, alias),
            props={"table": table.name, "alias": alias, "filter": where},
        )
        if idx_plan is None:
            return seq
        if idx_plan.kind == "IndexScan" and idx_plan.props.get("value") is not None:
            if idx_plan.cost.total <= seq.cost.total * 1.5 or rows < 10000:
                return idx_plan
        if idx_plan.cost.total < seq.cost.total:
            return idx_plan
        return seq

    def _try_index_scan(self, alias: str, table: TableInfo, where: Optional[A.Expr],
                        rows: float, pages: float) -> Optional[PlanNode]:
        if where is None:
            return None
        candidates = self._extract_eq_preds(where, alias)
        best = None
        for col, lit in candidates:
            for iname, iinfo in table.indexes.items():
                if len(iinfo.columns) == 1 and iinfo.columns[0] == col.lower():
                    sel = 0.1
                    nd = self.stats.get(table.name, {}).get("ndistinct", {}).get(col.lower())
                    if nd:
                        sel = 1.0 / max(1, nd)
                    matched = rows * sel
                    cost = C.cost_index_scan(max(1, pages * 0.1), matched, 1.0, pages)
                    node = PlanNode(
                        "IndexScan",
                        cost,
                        self._alias_schema(table, alias),
                        props={
                            "table": table.name,
                            "alias": alias,
                            "index": iname,
                            "column": col.lower(),
                            "value": lit,
                            "filter": where,
                        },
                    )
                    if best is None or node.cost.total < best.cost.total:
                        best = node
        return best

    def _extract_eq_preds(self, expr: A.Expr, alias: str) -> List[Tuple[str, Any]]:
        out = []
        if isinstance(expr, A.BinaryOp):
            if expr.op == "AND":
                out.extend(self._extract_eq_preds(expr.left, alias))
                out.extend(self._extract_eq_preds(expr.right, alias))
            elif expr.op == "=":
                col, lit = None, None
                if isinstance(expr.left, A.ColumnRef) and isinstance(expr.right, A.Literal):
                    if expr.left.table is None or expr.left.table.lower() == alias:
                        col, lit = expr.left.name, expr.right.value
                elif isinstance(expr.right, A.ColumnRef) and isinstance(expr.left, A.Literal):
                    if expr.right.table is None or expr.right.table.lower() == alias:
                        col, lit = expr.right.name, expr.left.value
                if col is not None:
                    out.append((col, lit))
        return out

    def _alias_schema(self, table: TableInfo, alias: str) -> Schema:
        return Schema([ColumnDef(c.name, c.sql_type, c.nullable) for c in table.schema.columns])

    def _plan_join(self, left: PlanNode, right: PlanNode, join: A.JoinClause,
                   tables: Dict[str, TableInfo]) -> PlanNode:
        sel = 0.1 if join.on else 1.0
        equi = self._is_equijoin(join.on)
        nl = PlanNode(
            "NestedLoop",
            C.cost_nested_loop(left.cost, right.cost, sel),
            self._merge_schema(left.schema, right.schema),
            [left, right],
            {"join_type": join.join_type, "on": join.on, "method": "nested_loop"},
        )
        if equi and join.join_type in ("INNER", "LEFT"):
            if right.cost.rows <= left.cost.rows:
                build, probe = right, left
                swap = True
            else:
                build, probe = left, right
                swap = False
            hj_cost = C.cost_hash_join(probe.cost, build.cost, sel)
            hj = PlanNode(
                "HashJoin",
                hj_cost,
                self._merge_schema(left.schema, right.schema),
                [left, right],
                {"join_type": join.join_type, "on": join.on, "method": "hash", "swap": swap},
            )
            return hj if hj.cost.total < nl.cost.total else nl
        return nl

    def _is_equijoin(self, on: Optional[A.Expr]) -> bool:
        if on is None:
            return False
        if isinstance(on, A.BinaryOp) and on.op == "=":
            return isinstance(on.left, A.ColumnRef) and isinstance(on.right, A.ColumnRef)
        if isinstance(on, A.BinaryOp) and on.op == "AND":
            return self._is_equijoin(on.left) or self._is_equijoin(on.right)
        return False

    def _merge_schema(self, a: Schema, b: Schema) -> Schema:
        cols = list(a.columns)
        for c in b.columns:
            name = c.name
            if any(x.name == name for x in cols):
                name = f"{c.name}_r"
            cols.append(ColumnDef(name, c.sql_type, c.nullable))
        return Schema(cols)

    def _is_agg(self, expr: A.Expr) -> bool:
        if isinstance(expr, A.FuncCall) and expr.name in ("count", "sum", "avg", "min", "max"):
            return True
        if isinstance(expr, A.BinaryOp):
            return self._is_agg(expr.left) or self._is_agg(expr.right)
        return False

    def _plan_aggregate(self, child: PlanNode, stmt: A.SelectStmt) -> PlanNode:
        n_groups = child.cost.rows * 0.3 if stmt.group_by else 1.0
        cols = []
        for g in stmt.group_by:
            if isinstance(g, A.ColumnRef):
                try:
                    c = child.schema.column(g.name)
                    cols.append(ColumnDef(g.name, c.sql_type))
                except KeyError:
                    cols.append(ColumnDef(g.name, SqlType.TEXT))
        for it in stmt.items:
            if self._is_agg(it.expr):
                name = it.alias or (it.expr.name if isinstance(it.expr, A.FuncCall) else "agg")
                cols.append(ColumnDef(name, SqlType.DOUBLE))
            elif isinstance(it.expr, A.ColumnRef):
                if not any(c.name == it.expr.name for c in cols):
                    try:
                        c = child.schema.column(it.expr.name)
                        cols.append(ColumnDef(it.alias or it.expr.name, c.sql_type))
                    except KeyError:
                        cols.append(ColumnDef(it.alias or it.expr.name, SqlType.TEXT))
        if not cols:
            cols = [ColumnDef("count", SqlType.BIGINT)]
        schema = Schema(cols)
        return PlanNode(
            "Aggregate",
            C.cost_aggregate(child.cost, n_groups),
            schema,
            [child],
            {"group_by": stmt.group_by, "items": stmt.items},
        )

    def _projection_schema(self, child_schema: Schema, items: List[A.SelectItem],
                           tables: Dict[str, TableInfo]) -> Tuple[Schema, List]:
        cols = []
        proj = []
        for i, it in enumerate(items):
            if isinstance(it.expr, A.Star):
                for c in child_schema.columns:
                    cols.append(ColumnDef(c.name, c.sql_type, c.nullable))
                    proj.append(("col", c.name))
            elif isinstance(it.expr, A.ColumnRef):
                name = it.alias or it.expr.name
                try:
                    c = child_schema.column(it.expr.name)
                    cols.append(ColumnDef(name, c.sql_type, c.nullable))
                except KeyError:
                    cols.append(ColumnDef(name, SqlType.TEXT))
                proj.append(("col", it.expr.name))
            elif isinstance(it.expr, A.FuncCall):
                name = it.alias or it.expr.name
                cols.append(ColumnDef(name, SqlType.DOUBLE))
                proj.append(("expr", it.expr))
            else:
                name = it.alias or f"col{i}"
                cols.append(ColumnDef(name, SqlType.TEXT))
                proj.append(("expr", it.expr))
        return Schema(cols), proj
