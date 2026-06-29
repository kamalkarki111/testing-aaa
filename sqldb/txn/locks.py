"""Table-level locks with total order acquisition to prevent deadlock."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Set


class LockError(RuntimeError):
    pass


class DeadlockError(LockError):
    pass


@dataclass
class LockManager:
    """Exclusive table locks. Multi-table writers must call acquire_ordered()."""

    # table_name -> xid holding exclusive lock
    _holders: Dict[str, int] = field(default_factory=dict)
    # xid -> set of tables locked
    _held_by_txn: Dict[int, Set[str]] = field(default_factory=dict)
    # audit trail of acquisition order (for tests / debugging)
    acquisition_log: List[tuple] = field(default_factory=list)

    def tables_held(self, xid: int) -> Set[str]:
        return set(self._held_by_txn.get(xid, set()))

    def acquire_ordered(self, xid: int, tables: Iterable[str]) -> List[str]:
        """
        Acquire exclusive locks on all tables in lexicographic order.
        Always lock in the same global order to avoid deadlock cycles.
        """
        needed = sorted({t.lower() for t in tables if t})
        already = self._held_by_txn.get(xid, set())
        to_acquire = [t for t in needed if t not in already]
        # Pre-check: would any lock be held by another txn?
        for t in to_acquire:
            holder = self._holders.get(t)
            if holder is not None and holder != xid:
                # Wait-die style: abort request to avoid deadlock
                raise DeadlockError(
                    f"lock conflict on table {t!r}: held by txn {holder}, "
                    f"requested by txn {xid} (ordered lock acquisition refuses wait cycles)"
                )
        ordered = []
        for t in to_acquire:
            self._holders[t] = xid
            self._held_by_txn.setdefault(xid, set()).add(t)
            self.acquisition_log.append((xid, t))
            ordered.append(t)
        return ordered

    def release_all(self, xid: int) -> None:
        held = self._held_by_txn.pop(xid, set())
        for t in held:
            if self._holders.get(t) == xid:
                del self._holders[t]
