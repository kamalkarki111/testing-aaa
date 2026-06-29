"""SQL AST nodes."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional, Union


@dataclass
class Expr:
    pass


@dataclass
class ColumnRef(Expr):
    name: str
    table: Optional[str] = None

    def __str__(self):
        return f"{self.table}.{self.name}" if self.table else self.name


@dataclass
class Literal(Expr):
    value: Any


@dataclass
class BinaryOp(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass
class UnaryOp(Expr):
    op: str
    operand: Expr


@dataclass
class FuncCall(Expr):
    name: str
    args: List[Expr]
    distinct: bool = False


@dataclass
class Star(Expr):
    table: Optional[str] = None


@dataclass
class SelectItem:
    expr: Expr
    alias: Optional[str] = None


@dataclass
class OrderByItem:
    expr: Expr
    asc: bool = True


@dataclass
class SelectStmt:
    items: List[SelectItem]
    from_table: Optional["TableRef"] = None
    joins: List["JoinClause"] = field(default_factory=list)
    where: Optional[Expr] = None
    group_by: List[Expr] = field(default_factory=list)
    having: Optional[Expr] = None
    order_by: List[OrderByItem] = field(default_factory=list)
    limit: Optional[int] = None
    offset: Optional[int] = None
    distinct: bool = False


@dataclass
class SubqueryExpr(Expr):
    """Scalar or general (SELECT ...) expression."""
    select: SelectStmt


@dataclass
class InSubquery(Expr):
    """expr [NOT] IN (SELECT ...)"""
    expr: Expr
    subquery: SelectStmt
    negated: bool = False


@dataclass
class ExistsExpr(Expr):
    """[NOT] EXISTS (SELECT ...)"""
    subquery: SelectStmt
    negated: bool = False


@dataclass
class TableRef:
    name: str  # base table name, or synthetic name for subquery
    alias: Optional[str] = None
    subquery: Optional[SelectStmt] = None  # FROM (SELECT ...) alias


@dataclass
class JoinClause:
    join_type: str  # INNER, LEFT, CROSS
    table: TableRef
    on: Optional[Expr] = None


@dataclass
class InsertStmt:
    table: str
    columns: Optional[List[str]]
    values: List[List[Expr]]  # multiple rows


@dataclass
class UpdateStmt:
    table: str
    assignments: List[tuple]  # (column, expr)
    where: Optional[Expr] = None


@dataclass
class DeleteStmt:
    table: str
    where: Optional[Expr] = None


@dataclass
class ForeignKeyAST:
    """FOREIGN KEY (columns) REFERENCES ref_table (ref_columns) ON DELETE/UPDATE ..."""
    columns: List[str]
    ref_table: str
    ref_columns: List[str]
    on_delete: str = "NO ACTION"  # CASCADE | NO ACTION | RESTRICT
    on_update: str = "NO ACTION"


@dataclass
class ColumnDefAST:
    name: str
    type_name: str
    nullable: bool = True
    primary_key: bool = False
    auto_increment: bool = False
    # optional inline REFERENCES
    references: Optional[ForeignKeyAST] = None
    # column-level CHECK (expr)
    check: Optional[Expr] = None


@dataclass
class CheckConstraintAST:
    expr: Expr
    name: Optional[str] = None


@dataclass
class CreateTableStmt:
    name: str
    columns: List[ColumnDefAST]
    if_not_exists: bool = False
    foreign_keys: List[ForeignKeyAST] = field(default_factory=list)
    checks: List[CheckConstraintAST] = field(default_factory=list)


@dataclass
class DropTableStmt:
    name: str
    if_exists: bool = False


@dataclass
class CreateIndexStmt:
    name: str
    table: str
    columns: List[str]
    unique: bool = False


@dataclass
class BeginStmt:
    pass


@dataclass
class CommitStmt:
    pass


@dataclass
class RollbackStmt:
    pass


@dataclass
class ExplainStmt:
    statement: Any


@dataclass
class CreateUserStmt:
    username: str
    password: str
    role: str  # admin | write | read


@dataclass
class DropUserStmt:
    username: str
    if_exists: bool = False


@dataclass
class AlterUserStmt:
    username: str
    password: Optional[str] = None
    role: Optional[str] = None


@dataclass
class LoginStmt:
    username: str
    password: str


@dataclass
class LogoutStmt:
    pass


Statement = Union[
    SelectStmt, InsertStmt, UpdateStmt, DeleteStmt,
    CreateTableStmt, DropTableStmt, CreateIndexStmt,
    BeginStmt, CommitStmt, RollbackStmt, ExplainStmt,
    CreateUserStmt, DropUserStmt, AlterUserStmt, LoginStmt, LogoutStmt,
]
