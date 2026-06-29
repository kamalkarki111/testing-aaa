"""Disk manager and buffer pool."""
from __future__ import annotations

import os
import struct
from pathlib import Path
from typing import Dict

from .page import PAGE_SIZE, Page, PT_META, PT_FREE


class DiskManager:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "r+b" if self.path.exists() else "w+b")
        if self.path.stat().st_size == 0:
            # allocate meta page 0
            meta = Page(0)
            meta.init_as(PT_META)
            self.write_page(meta)
            # free list head page id stored in meta payload
            struct.pack_into("<I", meta.data, 24, 0)  # next free page id (0 = none)
            struct.pack_into("<I", meta.data, 28, 1)  # next page id to allocate
            meta.dirty = True
            self.write_page(meta)

    def close(self):
        fh = getattr(self, "_fh", None)
        if fh is None or fh.closed:
            return
        fh.flush()
        os.fsync(fh.fileno())
        fh.close()

    def read_page(self, page_id: int) -> Page:
        self._fh.seek(page_id * PAGE_SIZE)
        data = self._fh.read(PAGE_SIZE)
        if len(data) < PAGE_SIZE:
            data = data + b"\x00" * (PAGE_SIZE - len(data))
        return Page(page_id, bytearray(data))

    def write_page(self, page: Page):
        self._fh.seek(page.page_id * PAGE_SIZE)
        self._fh.write(page.data)
        page.dirty = False

    def sync(self):
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def allocate_page(self) -> int:
        meta = self.read_page(0)
        free_head = struct.unpack_from("<I", meta.data, 24)[0]
        if free_head != 0:
            free_page = self.read_page(free_head)
            next_free = free_page.next_page
            struct.pack_into("<I", meta.data, 24, next_free)
            self.write_page(meta)
            return free_head
        next_id = struct.unpack_from("<I", meta.data, 28)[0]
        struct.pack_into("<I", meta.data, 28, next_id + 1)
        self.write_page(meta)
        # extend file
        p = Page(next_id)
        p.init_as(PT_FREE)
        self.write_page(p)
        return next_id

    def free_page(self, page_id: int):
        if page_id == 0:
            return
        meta = self.read_page(0)
        free_head = struct.unpack_from("<I", meta.data, 24)[0]
        p = Page(page_id)
        p.init_as(PT_FREE, next_page=free_head)
        self.write_page(p)
        struct.pack_into("<I", meta.data, 24, page_id)
        self.write_page(meta)


class BufferPool:
    def __init__(self, disk: DiskManager, capacity: int = 256):
        self.disk = disk
        self.capacity = capacity
        self._pages: Dict[int, Page] = {}
        self._pin_count: Dict[int, int] = {}
        self._lru: list[int] = []

    def get(self, page_id: int) -> Page:
        if page_id in self._pages:
            self._touch(page_id)
            self._pin_count[page_id] = self._pin_count.get(page_id, 0) + 1
            return self._pages[page_id]
        if len(self._pages) >= self.capacity:
            self._evict()
        page = self.disk.read_page(page_id)
        self._pages[page_id] = page
        self._pin_count[page_id] = 1
        self._touch(page_id)
        return page

    def unpin(self, page_id: int, dirty: bool = False):
        if page_id not in self._pin_count:
            return
        if dirty:
            self._pages[page_id].dirty = True
        self._pin_count[page_id] = max(0, self._pin_count[page_id] - 1)

    def new_page(self) -> Page:
        page_id = self.disk.allocate_page()
        if len(self._pages) >= self.capacity:
            self._evict()
        page = Page(page_id)
        self._pages[page_id] = page
        self._pin_count[page_id] = 1
        self._touch(page_id)
        return page

    def flush_all(self):
        for pid, page in self._pages.items():
            if page.dirty:
                self.disk.write_page(page)
        self.disk.sync()

    def flush_page(self, page_id: int):
        page = self._pages.get(page_id)
        if page and page.dirty:
            self.disk.write_page(page)

    def _touch(self, page_id: int):
        if page_id in self._lru:
            self._lru.remove(page_id)
        self._lru.append(page_id)

    def _evict(self):
        for pid in list(self._lru):
            if self._pin_count.get(pid, 0) == 0:
                page = self._pages[pid]
                if page.dirty:
                    self.disk.write_page(page)
                del self._pages[pid]
                del self._pin_count[pid]
                self._lru.remove(pid)
                return
        # force evict least recently used even if pinned (should not happen often)
        if self._lru:
            pid = self._lru[0]
            page = self._pages[pid]
            if page.dirty:
                self.disk.write_page(page)
            del self._pages[pid]
            self._pin_count.pop(pid, None)
            self._lru.pop(0)
