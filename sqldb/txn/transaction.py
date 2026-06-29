"""Transaction handle."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple

from .mvcc import Snapshot


@dataclass
class Transaction:
    snapshot: Snapshot
    undo_log: List[Tuple] = field(default_factory=list)  # for in-memory undo on abort
    last_lsn: int = 0

    @property
    def xid(self) -> int:
        return self.snapshot.xid
