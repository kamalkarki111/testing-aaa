"""Heap file (table) storage with slotted pages."""
from __future__ import annotations

from typing import Iterator, Optional, Tuple

from sqldb.types import Row, Schema, serialize_row, deserialize_row
from .page import PT_HEAP
from .buffer import BufferPool


class HeapFile:
    def __init__(self, pool: BufferPool, first_page: int, schema: Schema):
        self.pool = pool
        self.first_page = first_page
        self.schema = schema
        self._ensure()

    def _ensure(self):
        page = self.pool.get(self.first_page)
        if page.page_type != PT_HEAP:
            page.init_as(PT_HEAP)
            page.next_page = 0
            page.dirty = True
        self.pool.unpin(self.first_page, page.dirty)

    def insert(self, row: Row) -> Tuple[int, int]:
        """Insert row, return (page_id, slot). Also sets row.row_id if 0 using page_id<<32|slot."""
        data = serialize_row(row, self.schema)
        page_id = self.first_page
        while True:
            page = self.pool.get(page_id)
            slot = page.insert_record(data)
            if slot is not None:
                if row.row_id == 0:
                    row.row_id = (page_id << 32) | slot
                    # rewrite with row_id
                    data = serialize_row(row, self.schema)
                    # update in place if fits
                    off, length = page.get_slot(slot)
                    if len(data) <= length:
                        page.data[off : off + len(data)] = data
                        page.set_slot(slot, off, len(data))
                    else:
                        # re-serialize was same size almost always (row_id was 0 then set)
                        pass
                page.dirty = True
                self.pool.unpin(page_id, True)
                return page_id, slot
            # go to next or allocate
            if page.next_page == 0:
                new_page = self.pool.new_page()
                new_page.init_as(PT_HEAP)
                new_page.next_page = 0
                page.next_page = new_page.page_id
                page.dirty = True
                self.pool.unpin(page_id, True)
                page_id = new_page.page_id
                self.pool.unpin(new_page.page_id, True)
            else:
                nxt = page.next_page
                self.pool.unpin(page_id)
                page_id = nxt

    def update(self, page_id: int, slot: int, row: Row) -> bool:
        data = serialize_row(row, self.schema)
        page = self.pool.get(page_id)
        off, length = page.get_slot(slot)
        if length == 0xFFFF:
            self.pool.unpin(page_id)
            return False
        if len(data) <= length:
            page.data[off : off + len(data)] = data
            page.set_slot(slot, off, len(data))
            page.dirty = True
            self.pool.unpin(page_id, True)
            return True
        # mark deleted and insert new (update location externally)
        page.delete_record(slot)
        page.dirty = True
        self.pool.unpin(page_id, True)
        return False

    def delete_slot(self, page_id: int, slot: int):
        page = self.pool.get(page_id)
        page.delete_record(slot)
        self.pool.unpin(page_id, True)

    def get(self, page_id: int, slot: int) -> Optional[Row]:
        page = self.pool.get(page_id)
        rec = page.read_record(slot)
        self.pool.unpin(page_id)
        if not rec:
            return None
        row, _ = deserialize_row(rec, self.schema)
        return row

    def get_by_row_id(self, row_id: int) -> Optional[Row]:
        page_id = (row_id >> 32) & 0xFFFFFFFF
        slot = row_id & 0xFFFFFFFF
        return self.get(page_id, slot)

    def scan(self) -> Iterator[Tuple[int, int, Row]]:
        page_id = self.first_page
        while page_id:
            page = self.pool.get(page_id)
            nxt = page.next_page
            for slot, rec in page.iter_live_slots():
                row, _ = deserialize_row(rec, self.schema)
                yield page_id, slot, row
            self.pool.unpin(page_id)
            page_id = nxt
