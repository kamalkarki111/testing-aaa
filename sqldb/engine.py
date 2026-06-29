"""SQL database engine: storage + catalog + MVCC + WAL + planner + executor."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from sqldb.types import ColumnDef, Row, Schema, SqlType, Value, serialize_row
from sqldb.storage.buffer import DiskManager, BufferPool
from sqldb.storage.wal import WAL, LogRecord, RecType
from sqldb.txn.mvcc import TransactionManager, Snapshot
from sqldb.txn.transaction import Transaction
from sqldb.txn.locks import LockManager
from sqldb.catalog.catalog import Catalog, parse_type, ForeignKeyInfo, CheckConstraint
from sqldb.sql.expr_sql import expr_to_sql
from sqldb.auth import AuthError, Role, UserStore, role_allows
from sqldb.sql.parser import parse_sql, parse_script
from sqldb.sql import ast as A
from sqldb.planner.planner import Planner
from sqldb.executor.executor import Executor
from sqldb.executor.expr import eval_expr, eval_predicate


@dataclass
class QueryResult:
    columns: List[str]
    rows: List[List[Value]]
    rowcount: int = 0
    message: str = ""
    plan: Optional[str] = None

    def __str__(self) -> str:
        if self.message and not self.columns:
            return self.message
        lines = [" | ".join(self.columns)]
        lines.append("-+-".join("-" * max(3, len(c)) for c in self.columns))
        for r in self.rows:
            lines.append(" | ".join("NULL" if v is None else str(v) for v in r))
        lines.append(f"({len(self.rows)} rows)")
        return "\n".join(lines)


class Database:
    def __init__(self, data_dir: str | Path, buffer_pages: int = 256):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.disk = DiskManager(self.data_dir / "data.db")
        self.pool = BufferPool(self.disk, buffer_pages)
        self.wal = WAL(self.data_dir / "wal.log")
        self.txn_mgr = TransactionManager()
        self.lock_mgr = LockManager()
        self.catalog = Catalog(self.data_dir / "catalog.json", self.pool)
        # users table: username, password_hash (argon2), role — never plaintext
        self.users = UserStore(self.data_dir / "users.json")
        self._txn: Optional[Transaction] = None
        self._auto_commit = True
        self._auth_user: Optional[str] = None
        self._auth_role: Optional[Role] = None
        # Require authentication for all operations except LOGIN
        self.require_auth: bool = True
        self._recover()

    def close(self):
        if getattr(self, "_closed", False):
            return
        if self._txn is not None:
            self.rollback()
        try:
            self.pool.flush_all()
        except ValueError:
            pass
        try:
            self.catalog.save()
        except Exception:
            pass
        try:
            self.wal.close()
        except Exception:
            pass
        try:
            self.disk.close()
        except Exception:
            pass
        self._closed = True

    def _recover(self):
        """WAL recovery: redo committed, undo uncommitted."""
        records = self.wal.read_all()
        if not records:
            return
        committed = set()
        aborted = set()
        begun = set()
        max_xid = 1
        for rec in records:
            max_xid = max(max_xid, rec.txn_id + 1)
            if rec.rec_type == RecType.BEGIN:
                begun.add(rec.txn_id)
            elif rec.rec_type == RecType.COMMIT:
                committed.add(rec.txn_id)
            elif rec.rec_type == RecType.ABORT:
                aborted.add(rec.txn_id)
            elif rec.rec_type == RecType.CREATE_TABLE:
                # catalog already on disk if flushed; ensure in-memory
                pass
        self.txn_mgr.restore_xid(max_xid)
        # Redo committed changes (idempotent by page images)
        for rec in records:
            if rec.txn_id not in committed:
                continue
            if rec.rec_type in (RecType.INSERT, RecType.UPDATE, RecType.DELETE):
                self._redo(rec)
        # Undo uncommitted (active at crash)
        for rec in reversed(records):
            if rec.txn_id in committed or rec.txn_id in aborted:
                continue
            if rec.rec_type in (RecType.INSERT, RecType.UPDATE, RecType.DELETE):
                self._undo(rec)
        self.pool.flush_all()

    def _redo(self, rec: LogRecord):
        if rec.table_name.lower() not in self.catalog.tables:
            return
        if rec.rec_type == RecType.INSERT and rec.after_image:
            page = self.pool.get(rec.page_id)
            # if slot empty, write after image
            try:
                off, length = page.get_slot(rec.slot)
                if length == 0xFFFF or length == 0:
                    # try set slot data — simplistic: re-insert via heap if missing
                    pass
            except Exception:
                pass
            self.pool.unpin(rec.page_id)
        elif rec.rec_type == RecType.UPDATE and rec.after_image:
            page = self.pool.get(rec.page_id)
            off, length = page.get_slot(rec.slot)
            if length != 0xFFFF and len(rec.after_image) <= length:
                page.data[off : off + len(rec.after_image)] = rec.after_image
                page.set_slot(rec.slot, off, len(rec.after_image))
                page.dirty = True
            self.pool.unpin(rec.page_id, True)
        elif rec.rec_type == RecType.DELETE:
            page = self.pool.get(rec.page_id)
            page.delete_record(rec.slot)
            self.pool.unpin(rec.page_id, True)

    def _undo(self, rec: LogRecord):
        if rec.table_name.lower() not in self.catalog.tables:
            return
        if rec.rec_type == RecType.INSERT:
            page = self.pool.get(rec.page_id)
            page.delete_record(rec.slot)
            self.pool.unpin(rec.page_id, True)
        elif rec.rec_type == RecType.UPDATE and rec.before_image:
            page = self.pool.get(rec.page_id)
            off, length = page.get_slot(rec.slot)
            if length != 0xFFFF and len(rec.before_image) <= max(length, len(rec.before_image)):
                if len(rec.before_image) <= length:
                    page.data[off : off + len(rec.before_image)] = rec.before_image
                    page.set_slot(rec.slot, off, len(rec.before_image))
                    page.dirty = True
            self.pool.unpin(rec.page_id, True)
        elif rec.rec_type == RecType.DELETE and rec.before_image:
            # restore
            page = self.pool.get(rec.page_id)
            off, length = page.get_slot(rec.slot)
            if length == 0xFFFF:
                # cannot easily restore into same slot if freed; best-effort
                pass
            self.pool.unpin(rec.page_id)

    def _current_snapshot(self) -> Snapshot:
        if self._txn is not None:
            return self._txn.snapshot
        # Auto-commit read: see all data whose xmax==0 (live) and xmin committed.
        # Use xmax=next_xid and empty active so all lower xids look committed.
        return Snapshot(
            xid=self.txn_mgr._next_xid,
            xmin=1,
            xmax=self.txn_mgr._next_xid,
            active=set(self.txn_mgr._active),
        )

    def begin(self):
        if self._txn is not None:
            raise RuntimeError("Transaction already active")
        snap = self.txn_mgr.begin()
        self._txn = Transaction(snap)
        self.wal.append(LogRecord(0, snap.xid, RecType.BEGIN))
        self.wal.flush()
        self._auto_commit = False

    def commit(self):
        if self._txn is None:
            return
        xid = self._txn.xid
        self.wal.append(LogRecord(0, xid, RecType.COMMIT))
        self.wal.flush()
        self.pool.flush_all()
        self.txn_mgr.commit(xid)
        self.lock_mgr.release_all(xid)
        self._txn = None
        self._auto_commit = True

    def rollback(self):
        if self._txn is None:
            return
        xid = self._txn.xid
        # undo in reverse
        for entry in reversed(self._txn.undo_log):
            op = entry[0]
            if op == "insert":
                _, table, page_id, slot, row_id, key_info = entry
                t = self.catalog.get_table(table)
                t.heap.delete_slot(page_id, slot)
                for iname, keys in key_info:
                    tree = t.btree_indexes[iname]
                    tree.delete(keys, row_id)
            elif op == "update":
                _, table, page_id, slot, before_row, np, ns, new_rid, new_keys = entry
                t = self.catalog.get_table(table)
                before_row.xmax = 0
                t.heap.update(page_id, slot, before_row)
                t.heap.delete_slot(np, ns)
                for iname, key in new_keys:
                    t.btree_indexes[iname].delete(key, new_rid)
                # restore old index entries
                for iname, iinfo in t.indexes.items():
                    tree = t.btree_indexes[iname]
                    if len(iinfo.columns) == 1:
                        key = before_row.values[t.schema.index_of(iinfo.columns[0])]
                    else:
                        key = json.dumps([before_row.values[t.schema.index_of(c)] for c in iinfo.columns])
                    tree.insert(key, before_row.row_id)
            elif op == "delete":
                _, table, page_id, slot, before_row = entry
                t = self.catalog.get_table(table)
                # clear xmax
                before_row.xmax = 0
                t.heap.update(page_id, slot, before_row)
        self.wal.append(LogRecord(0, xid, RecType.ABORT))
        self.wal.flush()
        self.txn_mgr.abort(xid)
        self.lock_mgr.release_all(xid)
        self._txn = None
        self._auto_commit = True

    def login(self, username: str, password: str) -> Role:
        """Authenticate; sets session user/role. Passwords verified via Argon2."""
        rec = self.users.authenticate(username, password)
        if rec is None:
            raise AuthError("authentication failed")
        self._auth_user = rec.username
        self._auth_role = rec.role
        return rec.role

    def logout(self):
        self._auth_user = None
        self._auth_role = None

    @property
    def current_user(self) -> Optional[str]:
        return self._auth_user

    @property
    def current_role(self) -> Optional[Role]:
        return self._auth_role

    def _require_role(self, minimum: Role):
        if not self.require_auth:
            return
        if self._auth_role is None:
            raise AuthError("not authenticated; run LOGIN user PASSWORD '...'")
        if not role_allows(self._auth_role, minimum):
            raise AuthError(
                f"permission denied: role {self._auth_role.value} "
                f"cannot perform action requiring {minimum.value}"
            )

    def _check_stmt_permission(self, stmt: A.Statement):
        """RBAC: read < write < admin."""
        if isinstance(stmt, (A.LoginStmt, A.LogoutStmt)):
            return
        if not self.require_auth:
            return
        if self._auth_role is None:
            raise AuthError("not authenticated; run LOGIN user PASSWORD '...'")
        # User management / DDL → admin
        if isinstance(
            stmt,
            (A.CreateUserStmt, A.DropUserStmt, A.AlterUserStmt,
             A.CreateTableStmt, A.DropTableStmt, A.CreateIndexStmt),
        ):
            self._require_role(Role.ADMIN)
            return
        # DML → write
        if isinstance(stmt, (A.InsertStmt, A.UpdateStmt, A.DeleteStmt)):
            self._require_role(Role.WRITE)
            return
        # SELECT / EXPLAIN / txn control → read
        if isinstance(stmt, (A.SelectStmt, A.ExplainStmt, A.BeginStmt, A.CommitStmt, A.RollbackStmt)):
            self._require_role(Role.READ)
            return

    def execute(self, sql: str) -> QueryResult:
        sql = sql.strip()
        if not sql:
            return QueryResult([], [], message="")
        # multi-statement
        if sql.count(";") > 1 or (sql.endswith(";") and sql[:-1].count(";") > 0):
            stmts = parse_script(sql)
            last = QueryResult([], [], message="OK")
            for st in stmts:
                last = self._execute_stmt(st)
            return last
        stmt = parse_sql(sql)
        return self._execute_stmt(stmt)

    def _execute_stmt(self, stmt: A.Statement) -> QueryResult:
        self._check_stmt_permission(stmt)

        if isinstance(stmt, A.LoginStmt):
            role = self.login(stmt.username, stmt.password)
            return QueryResult(
                [],
                [],
                message=f"LOGIN ok as {self._auth_user} role={role.value}",
            )
        if isinstance(stmt, A.LogoutStmt):
            self.logout()
            return QueryResult([], [], message="LOGOUT")

        if isinstance(stmt, A.CreateUserStmt):
            rec = self.users.create_user(stmt.username, stmt.password, Role.parse(stmt.role))
            return QueryResult([], [], message=f"CREATE USER {rec.username} ROLE {rec.role.value}")
        if isinstance(stmt, A.DropUserStmt):
            try:
                self.users.drop_user(stmt.username)
            except ValueError:
                if stmt.if_exists:
                    return QueryResult([], [], message="OK")
                raise
            return QueryResult([], [], message=f"DROP USER {stmt.username}")
        if isinstance(stmt, A.AlterUserStmt):
            if stmt.password is not None:
                self.users.set_password(stmt.username, stmt.password)
            if stmt.role is not None:
                self.users.set_role(stmt.username, Role.parse(stmt.role))
            return QueryResult([], [], message=f"ALTER USER {stmt.username}")

        if isinstance(stmt, A.ExplainStmt):
            if not isinstance(stmt.statement, A.SelectStmt):
                return QueryResult([], [], message="EXPLAIN only supports SELECT")
            planner = Planner(self.catalog, self._collect_stats())
            plan = planner.plan(stmt.statement)
            text = plan.explain()
            return QueryResult(["QUERY PLAN"], [[text]], plan=text)

        if isinstance(stmt, A.BeginStmt):
            self.begin()
            return QueryResult([], [], message="BEGIN")
        if isinstance(stmt, A.CommitStmt):
            self.commit()
            return QueryResult([], [], message="COMMIT")
        if isinstance(stmt, A.RollbackStmt):
            self.rollback()
            return QueryResult([], [], message="ROLLBACK")

        if isinstance(stmt, A.CreateTableStmt):
            # Prevent creating a heap table named users (system auth table)
            if stmt.name.lower() == "users":
                raise AuthError("table name 'users' is reserved for authentication")
            return self._create_table(stmt)
        if isinstance(stmt, A.DropTableStmt):
            if stmt.name.lower() == "users":
                raise AuthError("cannot drop system table users")
            return self._drop_table(stmt)
        if isinstance(stmt, A.CreateIndexStmt):
            return self._create_index(stmt)
        if isinstance(stmt, A.InsertStmt):
            if stmt.table.lower() == "users":
                raise AuthError("modify users via CREATE USER / ALTER USER")
            return self._insert(stmt)
        if isinstance(stmt, A.UpdateStmt):
            if stmt.table.lower() == "users":
                raise AuthError("modify users via ALTER USER")
            return self._update(stmt)
        if isinstance(stmt, A.DeleteStmt):
            if stmt.table.lower() == "users":
                raise AuthError("modify users via DROP USER")
            return self._delete(stmt)
        if isinstance(stmt, A.SelectStmt):
            return self._select(stmt)
        raise RuntimeError(f"Unsupported statement {type(stmt)}")

    def _ensure_write_txn(self) -> Transaction:
        if self._txn is None:
            self.begin()
            self._auto_commit = True  # will commit after statement
        return self._txn

    def _maybe_autocommit(self):
        if self._auto_commit and self._txn is not None:
            self.commit()

    def _create_table(self, stmt: A.CreateTableStmt) -> QueryResult:
        if stmt.if_not_exists and stmt.name.lower() in self.catalog.tables:
            return QueryResult([], [], message="OK (exists)")
        cols = []
        for c in stmt.columns:
            cols.append(
                ColumnDef(
                    c.name,
                    parse_type(c.type_name),
                    c.nullable,
                    c.primary_key,
                    auto_increment=c.auto_increment,
                )
            )
        fks: List[ForeignKeyInfo] = []
        for i, fk in enumerate(stmt.foreign_keys):
            fks.append(
                ForeignKeyInfo(
                    name=f"fk_{stmt.name.lower()}_{i}",
                    table=stmt.name.lower(),
                    columns=[c.lower() for c in fk.columns],
                    ref_table=fk.ref_table.lower(),
                    ref_columns=[c.lower() for c in fk.ref_columns],
                    on_delete=fk.on_delete.upper(),
                    on_update=fk.on_update.upper(),
                )
            )
        checks: List[CheckConstraint] = []
        for i, ch in enumerate(stmt.checks):
            cname = ch.name or f"check_{stmt.name.lower()}_{i}"
            checks.append(
                CheckConstraint(name=cname, expr_sql=expr_to_sql(ch.expr), expr=ch.expr)
            )
        t = self.catalog.create_table(stmt.name, cols, fks, checks)
        xid = self._txn.xid if self._txn else 0
        self.wal.append(LogRecord(0, xid, RecType.CREATE_TABLE, table_name=stmt.name,
                                  info=json.dumps(t.to_meta())))
        self.wal.flush()
        self.pool.flush_all()
        return QueryResult([], [], message=f"CREATE TABLE {stmt.name}")

    def _drop_table(self, stmt: A.DropTableStmt) -> QueryResult:
        if stmt.if_exists and stmt.name.lower() not in self.catalog.tables:
            return QueryResult([], [], message="OK")
        self.catalog.drop_table(stmt.name)
        return QueryResult([], [], message=f"DROP TABLE {stmt.name}")

    def _create_index(self, stmt: A.CreateIndexStmt) -> QueryResult:
        self.catalog.create_index(stmt.name, stmt.table, stmt.columns, stmt.unique)
        self.pool.flush_all()
        return QueryResult([], [], message=f"CREATE INDEX {stmt.name}")

    def _lock_tables_ordered(self, txn: Transaction, tables: List[str]) -> None:
        """Acquire exclusive locks in sorted table-name order (deadlock-safe)."""
        self.lock_mgr.acquire_ordered(txn.xid, tables)

    def _visible_rows(self, table_name: str, txn: Transaction):
        t = self.catalog.get_table(table_name)
        for page_id, slot, row in t.heap.scan():
            if txn.snapshot.visible(row):
                yield page_id, slot, row

    def _parent_key_exists(self, ref_table: str, ref_columns: List[str], key_vals: List[Value],
                           txn: Transaction) -> bool:
        if any(v is None for v in key_vals):
            return True  # NULL FK values do not require a match
        parent = self.catalog.get_table(ref_table)
        # Prefer unique/PK index on ref columns
        for iname, iinfo in parent.indexes.items():
            if iinfo.columns == ref_columns:
                tree = parent.btree_indexes[iname]
                key = key_vals[0] if len(key_vals) == 1 else json.dumps(key_vals)
                for rid in tree.search(key):
                    row = parent.heap.get_by_row_id(rid)
                    if row is not None and txn.snapshot.visible(row):
                        return True
                return False
        idxs = [parent.schema.index_of(c) for c in ref_columns]
        for _, _, row in self._visible_rows(ref_table, txn):
            if [row.values[i] for i in idxs] == key_vals:
                return True
        return False

    def _check_fk_on_row(self, table_name: str, row: Row, txn: Transaction) -> None:
        t = self.catalog.get_table(table_name)
        for fk in t.foreign_keys:
            vals = [row.values[t.schema.index_of(c)] for c in fk.columns]
            if all(v is None for v in vals):
                continue
            if not self._parent_key_exists(fk.ref_table, fk.ref_columns, vals, txn):
                raise ValueError(
                    f"foreign key violation on {table_name}({', '.join(fk.columns)}): "
                    f"no matching row in {fk.ref_table}({', '.join(fk.ref_columns)}) "
                    f"for values {vals}"
                )

    def _check_constraints_on_row(self, table_name: str, row: Row) -> None:
        """Validate CHECK constraints. Fail only when predicate is FALSE (SQL semantics)."""
        t = self.catalog.get_table(table_name)
        for ch in t.check_constraints:
            expr = ch.ensure_expr()
            try:
                result = eval_expr(expr, row, t.schema)
            except Exception as e:
                raise ValueError(
                    f"CHECK constraint '{ch.name}' evaluation error on table {table_name}: {e}"
                ) from e
            # NULL/unknown does not violate CHECK; only explicit False does
            if result is False:
                raise ValueError(
                    f"CHECK constraint failed on table {table_name}: {ch.name} "
                    f"({ch.expr_sql}) for row {list(row.values)}"
                )

    def _index_key(self, t, iinfo, row: Row):
        if len(iinfo.columns) == 1:
            return row.values[t.schema.index_of(iinfo.columns[0])]
        return json.dumps([row.values[t.schema.index_of(c)] for c in iinfo.columns])

    def _insert_row(self, table_name: str, values: List[Value], txn: Transaction) -> int:
        t = self.catalog.get_table(table_name)
        row = Row(list(values), xmin=txn.xid, xmax=0, row_id=0)
        self._check_constraints_on_row(table_name, row)
        self._check_fk_on_row(table_name, row, txn)
        page_id, slot = t.heap.insert(row)
        row.row_id = (page_id << 32) | slot
        key_info = []
        for iname, iinfo in t.indexes.items():
            tree = t.btree_indexes[iname]
            key = self._index_key(t, iinfo, row)
            tree.insert(key, row.row_id)
            iinfo.root_page = tree.root_page
            key_info.append((iname, key))
        after = serialize_row(row, t.schema)
        lsn = self.wal.append(LogRecord(0, txn.xid, RecType.INSERT, t.name, page_id, slot,
                                        after_image=after))
        txn.last_lsn = lsn
        txn.undo_log.append(("insert", t.name, page_id, slot, row.row_id, key_info))
        return row.row_id

    def _delete_row(self, table_name: str, page_id: int, slot: int, row: Row,
                    txn: Transaction, cascading: bool = False) -> None:
        """Delete one visible row and apply ON DELETE CASCADE to children."""
        t = self.catalog.get_table(table_name)
        # Cascade to children first (still within same multi-table lock set)
        for child, fk in self.catalog.referencing_fks(table_name):
            if fk.on_delete.upper() != "CASCADE":
                # RESTRICT / NO ACTION: reject if children exist
                child_idxs = [child.schema.index_of(c) for c in fk.columns]
                parent_vals = [row.values[t.schema.index_of(c)] for c in fk.ref_columns]
                for _, _, crow in list(self._visible_rows(child.name, txn)):
                    if [crow.values[i] for i in child_idxs] == parent_vals:
                        raise ValueError(
                            f"foreign key restrict: cannot delete from {table_name}; "
                            f"referenced by {child.name}"
                        )
                continue
            child_idxs = [child.schema.index_of(c) for c in fk.columns]
            parent_vals = [row.values[t.schema.index_of(c)] for c in fk.ref_columns]
            for cpid, cslot, crow in list(self._visible_rows(child.name, txn)):
                if [crow.values[i] for i in child_idxs] == parent_vals:
                    self._delete_row(child.name, cpid, cslot, crow, txn, cascading=True)

        before_img = serialize_row(row, t.schema)
        row.xmax = txn.xid
        t.heap.update(page_id, slot, row)
        for iname, iinfo in t.indexes.items():
            tree = t.btree_indexes[iname]
            key = self._index_key(t, iinfo, row)
            tree.delete(key, row.row_id)
        self.wal.append(LogRecord(0, txn.xid, RecType.DELETE, t.name, page_id, slot,
                                  before_image=before_img))
        txn.undo_log.append(("delete", t.name, page_id, slot, row.copy()))

    def _update_row(self, table_name: str, page_id: int, slot: int, row: Row,
                    new_values: List[Value], txn: Transaction,
                    skip_fk_check: bool = False) -> None:
        t = self.catalog.get_table(table_name)
        before = row.copy()
        new_row = Row(list(new_values), xmin=txn.xid, xmax=0, row_id=0)
        self._check_constraints_on_row(table_name, new_row)
        if not skip_fk_check:
            self._check_fk_on_row(table_name, new_row, txn)

        # Collect cascade / restrict work for children; apply parent update first
        # so ON UPDATE CASCADE children see the new parent key.
        cascade_jobs = []
        for child, fk in self.catalog.referencing_fks(table_name):
            old_parent_vals = [before.values[t.schema.index_of(c)] for c in fk.ref_columns]
            new_parent_vals = [new_values[t.schema.index_of(c)] for c in fk.ref_columns]
            if old_parent_vals == new_parent_vals:
                continue
            child_idxs = [child.schema.index_of(c) for c in fk.columns]
            if fk.on_update.upper() == "CASCADE":
                for cpid, cslot, crow in list(self._visible_rows(child.name, txn)):
                    if [crow.values[i] for i in child_idxs] == old_parent_vals:
                        updated = list(crow.values)
                        for i, idx in enumerate(child_idxs):
                            updated[idx] = new_parent_vals[i]
                        cascade_jobs.append((child.name, cpid, cslot, crow, updated))
            else:
                for _, _, crow in list(self._visible_rows(child.name, txn)):
                    if [crow.values[i] for i in child_idxs] == old_parent_vals:
                        raise ValueError(
                            f"foreign key restrict: cannot update {table_name}; "
                            f"referenced by {child.name}"
                        )

        before_img = serialize_row(before, t.schema)
        row.xmax = txn.xid
        t.heap.update(page_id, slot, row)
        np, ns = t.heap.insert(new_row)
        new_row.row_id = (np << 32) | ns
        new_keys = []
        for iname, iinfo in t.indexes.items():
            tree = t.btree_indexes[iname]
            old_k = self._index_key(t, iinfo, before)
            new_k = self._index_key(t, iinfo, new_row)
            tree.delete(old_k, before.row_id)
            tree.insert(new_k, new_row.row_id)
            iinfo.root_page = tree.root_page
            new_keys.append((iname, new_k))
        after_img = serialize_row(new_row, t.schema)
        self.wal.append(LogRecord(0, txn.xid, RecType.UPDATE, t.name, page_id, slot,
                                  before_image=before_img, after_image=after_img))
        txn.undo_log.append(("update", t.name, page_id, slot, before, np, ns, new_row.row_id, new_keys))

        for cname, cpid, cslot, crow, updated in cascade_jobs:
            # Parent key already updated; child FK check would pass.
            self._update_row(cname, cpid, cslot, crow, updated, txn, skip_fk_check=True)

    def _insert(self, stmt: A.InsertStmt) -> QueryResult:
        txn = self._ensure_write_txn()
        t = self.catalog.get_table(stmt.table)
        # Lock child + all referenced parents (sorted order)
        tables = {t.name}
        for fk in t.foreign_keys:
            tables.add(fk.ref_table.lower())
        self._lock_tables_ordered(txn, list(tables))
        # Default column list for INSERT without column list: non-auto_increment columns only
        # so skipped PK AUTO_INCREMENT columns get sequence values.
        if stmt.columns is None:
            cols = [c.name for c in t.schema.columns if not c.auto_increment]
            # If every column is auto_increment (unlikely), allow empty values → all auto
            if not cols and any(c.auto_increment for c in t.schema.columns):
                cols = []
            elif not cols:
                cols = t.schema.names()
        else:
            cols = stmt.columns
        col_idxs = [t.schema.index_of(c) for c in cols] if cols else []
        count = 0
        empty = Schema([])
        for value_exprs in stmt.values:
            values: List[Value] = [None] * len(t.schema.columns)
            for i, expr in enumerate(value_exprs):
                if i >= len(col_idxs):
                    raise ValueError("INSERT has more values than columns")
                values[col_idxs[i]] = eval_expr(expr, Row([]), empty)
            # Assign AUTO_INCREMENT for omitted / NULL PK columns
            for col in t.schema.columns:
                if not col.auto_increment:
                    continue
                idx = t.schema.index_of(col.name)
                if values[idx] is None:
                    values[idx] = t.next_auto_increment(col.name)
                else:
                    # explicit value: advance sequence past it
                    try:
                        t.note_explicit_auto_value(col.name, int(values[idx]))  # type: ignore[arg-type]
                    except (TypeError, ValueError):
                        pass
            self._insert_row(t.name, values, txn)
            count += 1
        self.catalog.save()  # persist sequence counters
        self.wal.flush()
        self._maybe_autocommit()
        return QueryResult([], [], rowcount=count, message=f"INSERT {count}")

    def _update(self, stmt: A.UpdateStmt) -> QueryResult:
        txn = self._ensure_write_txn()
        t = self.catalog.get_table(stmt.table)
        # Lock this table + parents (FK checks) + children (cascade update)
        tables = set(self.catalog.cascade_table_set(t.name, "UPDATE"))
        for fk in t.foreign_keys:
            tables.add(fk.ref_table.lower())
        self._lock_tables_ordered(txn, list(tables))
        count = 0
        for page_id, slot, row in list(self._visible_rows(t.name, txn)):
            if stmt.where and not eval_predicate(stmt.where, row, t.schema):
                continue
            new_values = list(row.values)
            for col, expr in stmt.assignments:
                new_values[t.schema.index_of(col)] = eval_expr(expr, row, t.schema)
            self._update_row(t.name, page_id, slot, row, new_values, txn)
            count += 1
        self.wal.flush()
        self._maybe_autocommit()
        return QueryResult([], [], rowcount=count, message=f"UPDATE {count}")

    def _delete(self, stmt: A.DeleteStmt) -> QueryResult:
        txn = self._ensure_write_txn()
        t = self.catalog.get_table(stmt.table)
        # Lock parent + all cascade children in lexicographic order before any write
        tables = self.catalog.cascade_table_set(t.name, "DELETE")
        self._lock_tables_ordered(txn, tables)
        count = 0
        for page_id, slot, row in list(self._visible_rows(t.name, txn)):
            if stmt.where and not eval_predicate(stmt.where, row, t.schema):
                continue
            self._delete_row(t.name, page_id, slot, row, txn)
            count += 1
        self.wal.flush()
        self._maybe_autocommit()
        return QueryResult([], [], rowcount=count, message=f"DELETE {count}")

    def _select(self, stmt: A.SelectStmt) -> QueryResult:
        # System users table (username, password_hash, role) — admin only
        if (
            stmt.from_table is not None
            and stmt.from_table.subquery is None
            and stmt.from_table.name.lower() == "users"
            and not stmt.joins
        ):
            self._require_role(Role.ADMIN)
            return self._select_users(stmt)
        planner = Planner(self.catalog, self._collect_stats())
        plan = planner.plan(stmt)
        snap = self._current_snapshot()
        ex = Executor(self.catalog, snap)
        schema, rows = ex.execute(plan)
        return QueryResult(
            columns=schema.names(),
            rows=[list(r.values) for r in rows],
            plan=plan.explain(),
        )

    def _select_users(self, stmt: A.SelectStmt) -> QueryResult:
        """Scan system users table; password_hash is Argon2, never plaintext."""
        cols_all = ["username", "password_hash", "role"]
        full_rows = [
            [u.username, u.password_hash, u.role.value]
            for u in self.users.list_users()
        ]
        full_schema = Schema([
            ColumnDef("username", SqlType.TEXT),
            ColumnDef("password_hash", SqlType.TEXT),
            ColumnDef("role", SqlType.TEXT),
        ])
        if stmt.where:
            full_rows = [
                r for r in full_rows
                if eval_predicate(stmt.where, Row(r), full_schema)
            ]
        if len(stmt.items) == 1 and isinstance(stmt.items[0].expr, A.Star):
            out_cols = list(cols_all)
            out_rows = [list(r) for r in full_rows]
        else:
            out_cols = []
            idxs = []
            for it in stmt.items:
                if isinstance(it.expr, A.ColumnRef):
                    name = it.expr.name.lower()
                    if name not in cols_all:
                        raise ValueError(f"unknown column users.{name}")
                    out_cols.append(it.alias or name)
                    idxs.append(cols_all.index(name))
                else:
                    raise ValueError("unsupported expression on users table")
            out_rows = [[r[i] for i in idxs] for r in full_rows]
        if stmt.order_by:
            for ob in reversed(stmt.order_by):
                if isinstance(ob.expr, A.ColumnRef):
                    name = ob.expr.name.lower()
                    if name in out_cols:
                        i = out_cols.index(name)
                        out_rows.sort(
                            key=lambda r, i=i: (r[i] is None, r[i]),
                            reverse=not ob.asc,
                        )
        if stmt.limit is not None:
            off = stmt.offset or 0
            out_rows = out_rows[off : off + stmt.limit]
        return QueryResult(columns=out_cols, rows=out_rows, plan="SystemScan users")

    def _collect_stats(self) -> Dict[str, Dict]:
        stats = {}
        for name, t in self.catalog.tables.items():
            n = 0
            # use a committed snapshot
            snap = Snapshot(xid=self.txn_mgr._next_xid, xmin=1, xmax=self.txn_mgr._next_xid, active=set())
            for _, _, row in t.heap.scan():
                if snap.visible(row) or row.xmax == 0:
                    # count committed live rows simply: xmax==0 and xmin committed
                    if row.xmax == 0:
                        n += 1
            stats[name] = {"rows": max(1, n), "pages": max(1, n // 50 + 1), "ndistinct": {}}
        return stats

    def executemany(self, statements: List[str]) -> List[QueryResult]:
        return [self.execute(s) for s in statements]


def connect(path: str | Path, **kwargs) -> Database:
    return Database(path, **kwargs)
