"""Cost model for query plans."""
from __future__ import annotations

from dataclasses import dataclass


# Default costs (arbitrary units, PostgreSQL-inspired ratios)
SEQ_PAGE_COST = 1.0
RAND_PAGE_COST = 4.0
CPU_TUPLE_COST = 0.01
CPU_OPERATOR_COST = 0.0025
CPU_INDEX_TUPLE_COST = 0.005


@dataclass
class Cost:
    startup: float = 0.0
    total: float = 0.0
    rows: float = 0.0

    def __add__(self, other: "Cost") -> "Cost":
        return Cost(self.startup + other.startup, self.total + other.total, other.rows)


def cost_seq_scan(n_pages: float, n_rows: float, selectivity: float = 1.0) -> Cost:
    rows = max(1.0, n_rows * selectivity)
    total = n_pages * SEQ_PAGE_COST + n_rows * CPU_TUPLE_COST + rows * CPU_OPERATOR_COST
    return Cost(0.0, total, rows)


def cost_index_scan(n_index_pages: float, n_rows_matched: float, selectivity: float,
                    table_pages: float) -> Cost:
    rows = max(1.0, n_rows_matched * selectivity)
    # random I/O for index + heap fetches
    total = (n_index_pages * RAND_PAGE_COST +
             rows * RAND_PAGE_COST * 0.5 +  # correlation discount
             rows * CPU_INDEX_TUPLE_COST +
             rows * CPU_TUPLE_COST)
    return Cost(RAND_PAGE_COST, total, rows)


def cost_nested_loop(outer: Cost, inner: Cost, selectivity: float = 1.0) -> Cost:
    rows = max(1.0, outer.rows * inner.rows * selectivity)
    total = outer.total + outer.rows * inner.total + rows * CPU_OPERATOR_COST
    return Cost(outer.startup + inner.startup, total, rows)


def cost_hash_join(outer: Cost, inner: Cost, selectivity: float = 1.0) -> Cost:
    rows = max(1.0, outer.rows * inner.rows * selectivity)
    build = inner.total + inner.rows * CPU_TUPLE_COST * 2
    probe = outer.total + outer.rows * CPU_OPERATOR_COST
    startup = inner.total + build * 0.1
    total = build + probe + rows * CPU_OPERATOR_COST
    return Cost(startup, total, rows)


def cost_sort(input_cost: Cost, n_rows: float) -> Cost:
    # n log n cpu
    import math
    cpu = n_rows * math.log2(max(2.0, n_rows)) * CPU_OPERATOR_COST
    return Cost(input_cost.total + cpu, input_cost.total + cpu, n_rows)


def cost_aggregate(input_cost: Cost, n_groups: float) -> Cost:
    return Cost(input_cost.total, input_cost.total + input_cost.rows * CPU_TUPLE_COST, max(1.0, n_groups))
