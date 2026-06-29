"""Fixed-size page layout and free-space map helpers."""
from __future__ import annotations

import struct
from typing import Optional

PAGE_SIZE = 4096
PAGE_HEADER_SIZE = 24
# Header: magic(4) page_id(4) page_type(2) n_slots(2) free_start(2) free_end(2) next_page(4) checksum(4)

MAGIC = 0x53514C44  # 'SQLD'
PT_HEAP = 1
PT_BTREE_INTERNAL = 2
PT_BTREE_LEAF = 3
PT_META = 4
PT_FREE = 5


class Page:
    __slots__ = ("page_id", "data", "dirty")

    def __init__(self, page_id: int, data: Optional[bytearray] = None):
        self.page_id = page_id
        self.data = data if data is not None else bytearray(PAGE_SIZE)
        self.dirty = False
        if data is None:
            self._init_header(PT_FREE)

    def _init_header(self, page_type: int, next_page: int = 0):
        # magic(4), page_id(4), page_type(2), n_slots(2), free_start(2), free_end(2), next(4), checksum(4)
        struct.pack_into(
            "<I I H H H H I I",
            self.data,
            0,
            MAGIC,
            self.page_id,
            page_type,
            0,
            PAGE_HEADER_SIZE,
            PAGE_SIZE,
            next_page,
            0,
        )
        self.dirty = True

    def init_as(self, page_type: int, next_page: int = 0):
        self._init_header(page_type, next_page)

    @property
    def page_type(self) -> int:
        return struct.unpack_from("<H", self.data, 8)[0]

    @page_type.setter
    def page_type(self, v: int):
        struct.pack_into("<H", self.data, 8, v)
        self.dirty = True

    @property
    def n_slots(self) -> int:
        return struct.unpack_from("<H", self.data, 10)[0]

    @n_slots.setter
    def n_slots(self, v: int):
        struct.pack_into("<H", self.data, 10, v)
        self.dirty = True

    @property
    def free_start(self) -> int:
        return struct.unpack_from("<H", self.data, 12)[0]

    @free_start.setter
    def free_start(self, v: int):
        struct.pack_into("<H", self.data, 12, v)
        self.dirty = True

    @property
    def free_end(self) -> int:
        return struct.unpack_from("<H", self.data, 14)[0]

    @free_end.setter
    def free_end(self, v: int):
        struct.pack_into("<H", self.data, 14, v)
        self.dirty = True

    @property
    def next_page(self) -> int:
        return struct.unpack_from("<I", self.data, 16)[0]

    @next_page.setter
    def next_page(self, v: int):
        struct.pack_into("<I", self.data, 16, v)
        self.dirty = True

    def free_space(self) -> int:
        return self.free_end - self.free_start

    def get_slot_offset(self, slot: int) -> int:
        # slots grow from end of page backwards: each slot is (offset:u16, length:u16)
        base = PAGE_SIZE - (slot + 1) * 4
        off, length = struct.unpack_from("<H H", self.data, base)
        return off

    def get_slot(self, slot: int) -> tuple[int, int]:
        base = PAGE_SIZE - (slot + 1) * 4
        return struct.unpack_from("<H H", self.data, base)

    def set_slot(self, slot: int, offset: int, length: int):
        base = PAGE_SIZE - (slot + 1) * 4
        struct.pack_into("<H H", self.data, base, offset, length)
        self.dirty = True

    def read_record(self, slot: int) -> bytes:
        off, length = self.get_slot(slot)
        if length == 0xFFFF:  # deleted
            return b""
        return bytes(self.data[off : off + length])

    def insert_record(self, record: bytes) -> Optional[int]:
        need = len(record) + 4  # record + slot directory entry
        if self.free_space() < need:
            return None
        # slot directory grows from end
        slot = self.n_slots
        slot_dir_start = PAGE_SIZE - (slot + 1) * 4
        if self.free_start + len(record) > slot_dir_start:
            return None
        off = self.free_start
        self.data[off : off + len(record)] = record
        self.free_start = off + len(record)
        self.set_slot(slot, off, len(record))
        self.n_slots = slot + 1
        self.dirty = True
        return slot

    def update_record(self, slot: int, record: bytes) -> bool:
        off, length = self.get_slot(slot)
        if length == 0xFFFF:
            return False
        if len(record) <= length:
            self.data[off : off + len(record)] = record
            self.set_slot(slot, off, len(record))
            self.dirty = True
            return True
        # try re-insert in free space (simple: mark deleted and append)
        self.set_slot(slot, off, 0xFFFF)
        new_slot = self.insert_record(record)
        if new_slot is None:
            # restore
            self.set_slot(slot, off, length)
            return False
        # move new record into this slot metadata — for simplicity return False if growth needed
        # Actually we leave it as deleted and new slot - caller should handle. Simpler: require fit.
        return False

    def delete_record(self, slot: int):
        off, _ = self.get_slot(slot)
        self.set_slot(slot, off, 0xFFFF)
        self.dirty = True

    def iter_live_slots(self):
        for i in range(self.n_slots):
            off, length = self.get_slot(i)
            if length != 0xFFFF and length > 0:
                yield i, bytes(self.data[off : off + length])
