"""MVCC visibility and snapshot isolation."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Set

from sqldb.types import Row


@dataclass
class Snapshot:
    """Transaction snapshot for snapshot isolation."""
    xid: int
    xmin: int  # lowest active xid at start (not used strictly)
    xmax: int  # next xid at snapshot time; xids >= xmax not visible unless self
    active: Set[int] = field(default_factory=set)

    def visible(self, row: Row) -> bool:
        """Row version visibility under snapshot isolation (PostgreSQL-style)."""
        # Own inserts are visible unless we deleted them in this txn.
        if row.xmin == self.xid:
            return row.xmax != self.xid
        # Insert not yet committed at snapshot time.
        if row.xmin >= self.xmax or row.xmin in self.active:
            return False
        # Not deleted.
        if row.xmax == 0:
            return True
        # Deleted by us in this txn.
        if row.xmax == self.xid:
            return False
        # Deleted by a txn that was not committed at snapshot -> still visible.
        if row.xmax >= self.xmax or row.xmax in self.active:
            return True
        # Deleter committed before snapshot -> invisible.
        return False


class TransactionManager:
    def __init__(self):
        self._next_xid = 1
        self._active: Set[int] = set()
        self._committed: Set[int] = set()
        self._aborted: Set[int] = set()
        # For recovery: track status
        self.status: Dict[int, str] = {}

    def begin(self) -> Snapshot:
        xid = self._next_xid
        self._next_xid += 1
        snap = Snapshot(xid=xid, xmin=min(self._active) if self._active else xid,
                        xmax=self._next_xid, active=set(self._active))
        self._active.add(xid)
        self.status[xid] = "active"
        return snap

    def commit(self, xid: int):
        self._active.discard(xid)
        self._committed.add(xid)
        self.status[xid] = "committed"

    def abort(self, xid: int):
        self._active.discard(xid)
        self._aborted.add(xid)
        self.status[xid] = "aborted"

    def is_committed(self, xid: int) -> bool:
        # Xids below next that are not active/aborted are treated committed after recovery
        if xid in self._committed:
            return True
        if xid in self._aborted or xid in self._active:
            return False
        # Durable rows from prior sessions: assume committed if not tracked as aborted
        return xid < self._next_xid and xid not in self._aborted

    def restore_xid(self, next_xid: int):
        self._next_xid = max(self._next_xid, next_xid)
