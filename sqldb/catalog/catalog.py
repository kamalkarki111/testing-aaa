"""System catalog: tables, columns, indexes, foreign keys."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from sqldb.types import ColumnDef, Schema, SqlType
from sqldb.storage.buffer import BufferPool
from sqldb.storage.heap import HeapFile
from sqldb.storage.btree import BPlusTree
from sqldb.sql.expr_sql import expr_to_sql, parse_expr_sql
from sqldb.sql import ast as A


TYPE_MAP = {
    "int": SqlType.INT,
    "integer": SqlType.INT,
    "bigint": SqlType.BIGINT,
    "float": SqlType.FLOAT,
    "double": SqlType.DOUBLE,
    "real": SqlType.FLOAT,
    "text": SqlType.TEXT,
    "varchar": SqlType.VARCHAR,
    "char": SqlType.VARCHAR,
    "boolean": SqlType.BOOLEAN,
    "bool": SqlType.BOOLEAN,
}


def parse_type(type_name: str) -> SqlType:
    base = type_name.lower().split("(")[0].strip()
    if base not in TYPE_MAP:
        raise ValueError(f"Unsupported type: {type_name}")
    return TYPE_MAP[base]


@dataclass
class IndexInfo:
    name: str
    table: str
    columns: List[str]
    unique: bool
    root_page: int


@dataclass
class ForeignKeyInfo:
    name: str
    table: str
    columns: List[str]
    ref_table: str
    ref_columns: List[str]
    on_delete: str = "NO ACTION"
    on_update: str = "NO ACTION"

    def to_meta(self) -> dict:
        return {
            "name": self.name,
            "table": self.table,
            "columns": self.columns,
            "ref_table": self.ref_table,
            "ref_columns": self.ref_columns,
            "on_delete": self.on_delete,
            "on_update": self.on_update,
        }

    @staticmethod
    def from_meta(meta: dict) -> "ForeignKeyInfo":
        return ForeignKeyInfo(
            meta["name"],
            meta["table"],
            list(meta["columns"]),
            meta["ref_table"],
            list(meta["ref_columns"]),
            meta.get("on_delete", "NO ACTION"),
            meta.get("on_update", "NO ACTION"),
        )


@dataclass
class CheckConstraint:
    name: str
    expr_sql: str
    # runtime parsed expression
    expr: Optional[A.Expr] = field(default=None, repr=False)

    def ensure_expr(self) -> A.Expr:
        if self.expr is None:
            self.expr = parse_expr_sql(self.expr_sql)
        return self.expr

    def to_meta(self) -> dict:
        return {"name": self.name, "expr_sql": self.expr_sql}

    @staticmethod
    def from_meta(meta: dict) -> "CheckConstraint":
        return CheckConstraint(meta["name"], meta["expr_sql"])


@dataclass
class TableInfo:
    name: str
    schema: Schema
    heap_page: int
    indexes: Dict[str, IndexInfo] = field(default_factory=dict)
    foreign_keys: List[ForeignKeyInfo] = field(default_factory=list)
    # next value to assign for each AUTO_INCREMENT column (internal sequences)
    sequences: Dict[str, int] = field(default_factory=dict)
    check_constraints: List[CheckConstraint] = field(default_factory=list)
    # runtime
    heap: Optional[HeapFile] = field(default=None, repr=False)
    btree_indexes: Dict[str, BPlusTree] = field(default_factory=dict, repr=False)

    def column_index(self, name: str) -> int:
        return self.schema.index_of(name)

    def next_auto_increment(self, column: str) -> int:
        """Allocate and return the next sequence value for an AUTO_INCREMENT column."""
        key = column.lower()
        if key not in self.sequences:
            self.sequences[key] = 1
        val = self.sequences[key]
        self.sequences[key] = val + 1
        return val

    def note_explicit_auto_value(self, column: str, value: int) -> None:
        """Bump sequence so future auto values stay above an explicit insert."""
        key = column.lower()
        nxt = int(value) + 1
        cur = self.sequences.get(key, 1)
        if nxt > cur:
            self.sequences[key] = nxt

    def to_meta(self) -> dict:
        return {
            "name": self.name,
            "heap_page": self.heap_page,
            "columns": [
                {
                    "name": c.name,
                    "type": c.sql_type.name,
                    "nullable": c.nullable,
                    "primary_key": c.primary_key,
                    "max_length": c.max_length,
                    "auto_increment": c.auto_increment,
                }
                for c in self.schema.columns
            ],
            "indexes": {
                k: {
                    "name": v.name,
                    "table": v.table,
                    "columns": v.columns,
                    "unique": v.unique,
                    "root_page": v.root_page,
                }
                for k, v in self.indexes.items()
            },
            "foreign_keys": [fk.to_meta() for fk in self.foreign_keys],
            "sequences": dict(self.sequences),
            "check_constraints": [c.to_meta() for c in self.check_constraints],
        }

    @staticmethod
    def from_meta(meta: dict) -> "TableInfo":
        cols = []
        for c in meta["columns"]:
            cols.append(
                ColumnDef(
                    c["name"],
                    SqlType[c["type"]],
                    c.get("nullable", True),
                    c.get("primary_key", False),
                    c.get("max_length"),
                    c.get("auto_increment", False),
                )
            )
        t = TableInfo(meta["name"], Schema(cols), meta["heap_page"])
        for k, v in meta.get("indexes", {}).items():
            t.indexes[k] = IndexInfo(v["name"], v["table"], v["columns"], v["unique"], v["root_page"])
        for fk in meta.get("foreign_keys", []):
            t.foreign_keys.append(ForeignKeyInfo.from_meta(fk))
        t.sequences = {k: int(v) for k, v in meta.get("sequences", {}).items()}
        for c in t.schema.columns:
            if c.auto_increment and c.name not in t.sequences:
                t.sequences[c.name] = 1
        for ch in meta.get("check_constraints", []):
            t.check_constraints.append(CheckConstraint.from_meta(ch))
        return t


class Catalog:
    def __init__(self, path: Path, pool: BufferPool):
        self.path = Path(path)
        self.pool = pool
        self.tables: Dict[str, TableInfo] = {}
        self._load()

    def _load(self):
        if self.path.exists():
            data = json.loads(self.path.read_text())
            for name, meta in data.get("tables", {}).items():
                t = TableInfo.from_meta(meta)
                t.heap = HeapFile(self.pool, t.heap_page, t.schema)
                for iname, iinfo in t.indexes.items():
                    t.btree_indexes[iname] = BPlusTree(
                        self.pool, iinfo.root_page, unique=iinfo.unique
                    )
                self.tables[name.lower()] = t

    def save(self):
        data = {"tables": {n: t.to_meta() for n, t in self.tables.items()}}
        self.path.write_text(json.dumps(data, indent=2))

    def create_table(
        self,
        name: str,
        columns: List[ColumnDef],
        foreign_keys: Optional[List[ForeignKeyInfo]] = None,
        check_constraints: Optional[List[CheckConstraint]] = None,
    ) -> TableInfo:
        key = name.lower()
        if key in self.tables:
            raise ValueError(f"Table already exists: {name}")
        fks = foreign_keys or []
        for fk in fks:
            self._validate_fk_definition(key, columns, fk)
        page = self.pool.new_page()
        heap_page = page.page_id
        page.init_as(1)  # PT_HEAP
        self.pool.unpin(heap_page, True)
        schema = Schema(columns)
        t = TableInfo(key, schema, heap_page)
        t.heap = HeapFile(self.pool, heap_page, schema)
        t.foreign_keys = list(fks)
        t.check_constraints = list(check_constraints or [])
        # internal sequence counters for AUTO_INCREMENT columns (start at 1)
        for c in columns:
            if c.auto_increment:
                if c.sql_type not in (SqlType.INT, SqlType.BIGINT):
                    raise ValueError(f"AUTO_INCREMENT only supported on INT/BIGINT ({c.name})")
                t.sequences[c.name] = 1
        # auto index on primary key columns
        pk_cols = [c.name for c in columns if c.primary_key]
        if pk_cols:
            self._create_index(t, f"pk_{key}", pk_cols, unique=True)
        # index FK columns for cascade lookups
        for i, fk in enumerate(fks):
            iname = f"fk_{key}_{i}_{'_'.join(fk.columns)}"
            if iname not in t.indexes:
                try:
                    self._create_index(t, iname, fk.columns, unique=False)
                except ValueError:
                    pass
        self.tables[key] = t
        self.save()
        return t

    def _validate_fk_definition(self, table: str, columns: List[ColumnDef], fk: ForeignKeyInfo):
        col_names = {c.name for c in columns}
        for c in fk.columns:
            if c not in col_names:
                raise ValueError(f"FK column {c} not in table {table}")
        ref = self.get_table(fk.ref_table)
        for c in fk.ref_columns:
            ref.schema.index_of(c)
        if len(fk.columns) != len(fk.ref_columns):
            raise ValueError("FK column count must match referenced columns")
        action_ok = {"CASCADE", "NO ACTION", "RESTRICT"}
        if fk.on_delete.upper() not in action_ok or fk.on_update.upper() not in action_ok:
            raise ValueError(f"Unsupported FK action on {fk.name}")

    def drop_table(self, name: str):
        key = name.lower()
        if key not in self.tables:
            raise ValueError(f"Table not found: {name}")
        # reject drop if referenced by other tables
        for t in self.tables.values():
            if t.name == key:
                continue
            for fk in t.foreign_keys:
                if fk.ref_table == key:
                    raise ValueError(
                        f"cannot drop table {name}: referenced by {t.name}.{fk.name}"
                    )
        del self.tables[key]
        self.save()

    def get_table(self, name: str) -> TableInfo:
        key = name.lower()
        if key not in self.tables:
            raise ValueError(f"Table not found: {name}")
        return self.tables[key]

    def create_index(self, name: str, table: str, columns: List[str], unique: bool = False) -> IndexInfo:
        t = self.get_table(table)
        return self._create_index(t, name, columns, unique)

    def _create_index(self, t: TableInfo, name: str, columns: List[str], unique: bool) -> IndexInfo:
        iname = name.lower()
        if iname in t.indexes:
            raise ValueError(f"Index exists: {name}")
        page = self.pool.new_page()
        root = page.page_id
        page.init_as(3)  # PT_BTREE_LEAF
        self.pool.unpin(root, True)
        info = IndexInfo(iname, t.name, [c.lower() for c in columns], unique, root)
        tree = BPlusTree(self.pool, root, unique=unique)
        col_idxs = [t.schema.index_of(c) for c in info.columns]
        for _, _, row in t.heap.scan():
            if len(col_idxs) == 1:
                key = row.values[col_idxs[0]]
            else:
                key = json.dumps([row.values[i] for i in col_idxs])
            tree.insert(key, row.row_id)
        info.root_page = tree.root_page
        t.indexes[iname] = info
        t.btree_indexes[iname] = tree
        self.save()
        return info

    def referencing_fks(self, parent_table: str) -> List[tuple]:
        """Return list of (child_table_info, fk) that reference parent_table."""
        parent = parent_table.lower()
        out = []
        for t in self.tables.values():
            for fk in t.foreign_keys:
                if fk.ref_table.lower() == parent:
                    out.append((t, fk))
        return out

    def cascade_table_set(self, root_table: str, action: str = "DELETE") -> List[str]:
        """All tables that may be written when cascading from root_table (incl. root)."""
        seen = set()
        order = []

        def walk(table: str):
            key = table.lower()
            if key in seen:
                return
            seen.add(key)
            for child, fk in self.referencing_fks(key):
                act = fk.on_delete if action == "DELETE" else fk.on_update
                if act.upper() == "CASCADE":
                    walk(child.name)
            order.append(key)

        walk(root_table)
        return order
