"""SQL types, values, and row representations."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Any, Optional, Sequence, Union
import struct


class SqlType(Enum):
    INT = auto()
    BIGINT = auto()
    FLOAT = auto()
    DOUBLE = auto()
    TEXT = auto()
    VARCHAR = auto()
    BOOLEAN = auto()
    NULL = auto()


# Null sentinel
NULL = object()

Value = Union[int, float, str, bool, None]


def coerce_value(v: Any, sql_type: SqlType) -> Value:
    if v is None or v is NULL:
        return None
    if sql_type in (SqlType.INT, SqlType.BIGINT):
        return int(v)
    if sql_type in (SqlType.FLOAT, SqlType.DOUBLE):
        return float(v)
    if sql_type in (SqlType.TEXT, SqlType.VARCHAR):
        return str(v)
    if sql_type == SqlType.BOOLEAN:
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            return v.lower() in ("true", "1", "t", "yes")
        return bool(v)
    return v


def compare_values(a: Value, b: Value) -> int:
    """Three-way compare. NULL sorts last."""
    if a is None and b is None:
        return 0
    if a is None:
        return 1
    if b is None:
        return -1
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def values_equal(a: Value, b: Value) -> bool:
    return compare_values(a, b) == 0


@dataclass
class ColumnDef:
    name: str
    sql_type: SqlType
    nullable: bool = True
    primary_key: bool = False
    max_length: Optional[int] = None
    auto_increment: bool = False

    def __post_init__(self):
        self.name = self.name.lower()
        if self.auto_increment:
            self.primary_key = True
            self.nullable = False


@dataclass
class Schema:
    columns: list[ColumnDef]

    def __post_init__(self):
        self._by_name = {c.name: i for i, c in enumerate(self.columns)}

    def index_of(self, name: str) -> int:
        key = name.lower()
        if key not in self._by_name:
            raise KeyError(f"Unknown column: {name}")
        return self._by_name[key]

    def column(self, name: str) -> ColumnDef:
        return self.columns[self.index_of(name)]

    def names(self) -> list[str]:
        return [c.name for c in self.columns]

    def __len__(self) -> int:
        return len(self.columns)

    def project(self, names: Sequence[str]) -> Schema:
        return Schema([self.column(n) for n in names])

    def merge(self, other: Schema, left_prefix: str = "", right_prefix: str = "") -> Schema:
        cols = []
        for c in self.columns:
            name = f"{left_prefix}{c.name}" if left_prefix else c.name
            cols.append(ColumnDef(name, c.sql_type, c.nullable))
        for c in other.columns:
            name = f"{right_prefix}{c.name}" if right_prefix else c.name
            # qualify if collision
            if any(x.name == name for x in cols):
                name = f"{right_prefix or 'r_'}{c.name}"
            cols.append(ColumnDef(name, c.sql_type, c.nullable))
        return Schema(cols)


@dataclass
class Row:
    """Logical row with values and MVCC metadata."""
    values: list[Value]
    xmin: int = 0  # creating transaction id
    xmax: int = 0  # deleting transaction id (0 = not deleted)
    row_id: int = 0  # physical / logical row identifier

    def get(self, i: int) -> Value:
        return self.values[i]

    def copy(self) -> Row:
        return Row(list(self.values), self.xmin, self.xmax, self.row_id)

    def as_tuple(self) -> tuple:
        return tuple(self.values)


# Serialization helpers for storage
TYPE_CODES = {
    SqlType.INT: 1,
    SqlType.BIGINT: 2,
    SqlType.FLOAT: 3,
    SqlType.DOUBLE: 4,
    SqlType.TEXT: 5,
    SqlType.VARCHAR: 6,
    SqlType.BOOLEAN: 7,
}
CODE_TYPES = {v: k for k, v in TYPE_CODES.items()}


def serialize_value(v: Value, sql_type: SqlType) -> bytes:
    if v is None:
        return b"\x00"
    if sql_type in (SqlType.INT, SqlType.BIGINT):
        return b"\x01" + struct.pack("<q", int(v))
    if sql_type in (SqlType.FLOAT, SqlType.DOUBLE):
        return b"\x01" + struct.pack("<d", float(v))
    if sql_type in (SqlType.TEXT, SqlType.VARCHAR):
        data = str(v).encode("utf-8")
        return b"\x01" + struct.pack("<I", len(data)) + data
    if sql_type == SqlType.BOOLEAN:
        return b"\x01" + struct.pack("<?", bool(v))
    raise TypeError(sql_type)


def deserialize_value(buf: bytes, offset: int, sql_type: SqlType) -> tuple[Value, int]:
    flag = buf[offset]
    offset += 1
    if flag == 0:
        return None, offset
    if sql_type in (SqlType.INT, SqlType.BIGINT):
        (val,) = struct.unpack_from("<q", buf, offset)
        return val, offset + 8
    if sql_type in (SqlType.FLOAT, SqlType.DOUBLE):
        (val,) = struct.unpack_from("<d", buf, offset)
        return val, offset + 8
    if sql_type in (SqlType.TEXT, SqlType.VARCHAR):
        (n,) = struct.unpack_from("<I", buf, offset)
        offset += 4
        return buf[offset : offset + n].decode("utf-8"), offset + n
    if sql_type == SqlType.BOOLEAN:
        (val,) = struct.unpack_from("<?", buf, offset)
        return val, offset + 1
    raise TypeError(sql_type)


def serialize_row(row: Row, schema: Schema) -> bytes:
    parts = [struct.pack("<qqq", row.xmin, row.xmax, row.row_id)]
    for i, col in enumerate(schema.columns):
        parts.append(serialize_value(row.values[i], col.sql_type))
    return b"".join(parts)


def deserialize_row(buf: bytes, schema: Schema, offset: int = 0) -> tuple[Row, int]:
    xmin, xmax, row_id = struct.unpack_from("<qqq", buf, offset)
    offset += 24
    values = []
    for col in schema.columns:
        v, offset = deserialize_value(buf, offset, col.sql_type)
        values.append(v)
    return Row(values, xmin, xmax, row_id), offset
