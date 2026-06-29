"""B+ tree index implementation over pages."""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Callable, Iterator, List, Optional, Tuple

from sqldb.types import Value
from .page import Page, PT_BTREE_INTERNAL, PT_BTREE_LEAF
from .buffer import BufferPool

# Leaf record: key_len(2) key_bytes | row_id(8) | deleted(1)
# Internal: key_len(2) key_bytes | child_page(4)

KeyEncoder = Callable[[Value], bytes]
KeyDecoder = Callable[[bytes], Value]


def default_encode_key(v: Value) -> bytes:
    if v is None:
        return b"\x00"
    if isinstance(v, bool):
        return b"\x01" + (b"\x01" if v else b"\x00")
    if isinstance(v, int):
        # order-preserving signed int64 via unsigned bias
        return b"\x02" + struct.pack(">Q", (int(v) + (1 << 63)) & 0xFFFFFFFFFFFFFFFF)
    if isinstance(v, float):
        return b"\x03" + struct.pack(">d", v)
    if isinstance(v, str):
        data = v.encode("utf-8")
        return b"\x04" + struct.pack(">H", len(data)) + data
    raise TypeError(type(v))


def default_decode_key(b: bytes) -> Value:
    t = b[0]
    if t == 0:
        return None
    if t == 1:
        return b[1] == 1
    if t == 2:
        (x,) = struct.unpack(">Q", b[1:9])
        return int(x) - (1 << 63)
    if t == 3:
        (x,) = struct.unpack(">d", b[1:9])
        return x
    if t == 4:
        (n,) = struct.unpack(">H", b[1:3])
        return b[3 : 3 + n].decode("utf-8")
    raise ValueError(t)


def compare_keys(a: bytes, b: bytes) -> int:
    # lexicographic on encoded bytes preserves order for our encoding
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


@dataclass
class BTreeMeta:
    root_page: int
    height: int
    n_entries: int


class BPlusTree:
    """B+ tree mapping key -> list of row_ids (multi-value for non-unique)."""

    def __init__(self, pool: BufferPool, root_page: int, encode: KeyEncoder = default_encode_key,
                 decode: KeyDecoder = default_decode_key, unique: bool = False):
        self.pool = pool
        self.root_page = root_page
        self.encode = encode
        self.decode = decode
        self.unique = unique
        self._ensure_root()

    def _ensure_root(self):
        page = self.pool.get(self.root_page)
        if page.page_type not in (PT_BTREE_LEAF, PT_BTREE_INTERNAL):
            page.init_as(PT_BTREE_LEAF)
            # leaf header extension: next_leaf at offset 24 (reuse next_page)
            page.next_page = 0
            page.dirty = True
        self.pool.unpin(self.root_page, page.dirty)

    # --- leaf helpers: store variable records in slot page ---

    def _leaf_entries(self, page: Page) -> List[Tuple[bytes, int]]:
        out = []
        for _, rec in page.iter_live_slots():
            if len(rec) < 3:
                continue
            klen = struct.unpack_from("<H", rec, 0)[0]
            key = rec[2 : 2 + klen]
            row_id = struct.unpack_from("<q", rec, 2 + klen)[0]
            out.append((key, row_id))
        out.sort(key=lambda x: x[0])
        return out

    def _write_leaf(self, page: Page, entries: List[Tuple[bytes, int]], next_leaf: int = 0):
        page.init_as(PT_BTREE_LEAF, next_page=next_leaf)
        for key, rid in entries:
            rec = struct.pack("<H", len(key)) + key + struct.pack("<q", rid)
            if page.insert_record(rec) is None:
                raise RuntimeError("leaf page overflow during rewrite")
        page.dirty = True

    def _internal_entries(self, page: Page) -> Tuple[List[int], List[bytes]]:
        """Return (children, keys) where len(children) = len(keys)+1."""
        children: List[int] = []
        keys: List[bytes] = []
        # first record is leftmost child only: key_len=0, child
        records = []
        for _, rec in page.iter_live_slots():
            records.append(rec)
        if not records:
            return [], []
        # format: each entry is child_page(4) + key_len(2) + key (key_len=0 for leftmost only child marker)
        # We store pairs (separator_key, right_child) and first child in page header next_page field for simplicity
        first_child = page.next_page  # reuse as leftmost child for internal
        children.append(first_child)
        for rec in records:
            klen = struct.unpack_from("<H", rec, 0)[0]
            key = rec[2 : 2 + klen]
            child = struct.unpack_from("<I", rec, 2 + klen)[0]
            keys.append(key)
            children.append(child)
        return children, keys

    def _write_internal(self, page: Page, children: List[int], keys: List[bytes]):
        assert len(children) == len(keys) + 1
        page.init_as(PT_BTREE_INTERNAL, next_page=children[0])
        for i, key in enumerate(keys):
            rec = struct.pack("<H", len(key)) + key + struct.pack("<I", children[i + 1])
            if page.insert_record(rec) is None:
                raise RuntimeError("internal page overflow during rewrite")
        page.dirty = True

    def search(self, key: Value) -> List[int]:
        k = self.encode(key)
        page_id = self.root_page
        while True:
            page = self.pool.get(page_id)
            if page.page_type == PT_BTREE_LEAF:
                rids = [rid for ek, rid in self._leaf_entries(page) if compare_keys(ek, k) == 0]
                self.pool.unpin(page_id)
                return rids
            children, keys = self._internal_entries(page)
            self.pool.unpin(page_id)
            # find child
            idx = 0
            while idx < len(keys) and compare_keys(k, keys[idx]) >= 0:
                idx += 1
            page_id = children[idx]

    def range_search(self, low: Optional[Value] = None, high: Optional[Value] = None,
                     low_inclusive: bool = True, high_inclusive: bool = True) -> Iterator[Tuple[Value, int]]:
        low_k = self.encode(low) if low is not None else None
        high_k = self.encode(high) if high is not None else None
        # find leftmost leaf
        page_id = self.root_page
        while True:
            page = self.pool.get(page_id)
            if page.page_type == PT_BTREE_LEAF:
                break
            children, keys = self._internal_entries(page)
            self.pool.unpin(page_id)
            if low_k is None:
                page_id = children[0]
            else:
                idx = 0
                while idx < len(keys) and compare_keys(low_k, keys[idx]) >= 0:
                    idx += 1
                page_id = children[idx]
            page = self.pool.get(page_id)
            if page.page_type == PT_BTREE_LEAF:
                break
            self.pool.unpin(page_id)

        # scan leaves
        while page_id:
            page = self.pool.get(page_id)
            entries = self._leaf_entries(page)
            next_leaf = page.next_page
            self.pool.unpin(page_id)
            for ek, rid in entries:
                if low_k is not None:
                    c = compare_keys(ek, low_k)
                    if c < 0 or (c == 0 and not low_inclusive):
                        continue
                if high_k is not None:
                    c = compare_keys(ek, high_k)
                    if c > 0 or (c == 0 and not high_inclusive):
                        return
                yield self.decode(ek), rid
            page_id = next_leaf

    def insert(self, key: Value, row_id: int) -> None:
        k = self.encode(key)
        split = self._insert_recursive(self.root_page, k, row_id)
        if split is not None:
            sep_key, right_page = split
            new_root = self.pool.new_page()
            self._write_internal(new_root, [self.root_page, right_page], [sep_key])
            self.root_page = new_root.page_id
            self.pool.unpin(new_root.page_id, True)

    def _insert_recursive(self, page_id: int, k: bytes, row_id: int) -> Optional[Tuple[bytes, int]]:
        page = self.pool.get(page_id)
        if page.page_type == PT_BTREE_LEAF:
            entries = self._leaf_entries(page)
            if self.unique:
                for ek, _ in entries:
                    if compare_keys(ek, k) == 0:
                        self.pool.unpin(page_id)
                        raise ValueError("duplicate key in unique index")
            entries.append((k, row_id))
            entries.sort(key=lambda x: x[0])
            # check if fits
            total = sum(2 + len(ek) + 8 + 4 for ek, _ in entries)
            if total < 3500:  # leave margin within 4k page
                next_leaf = page.next_page
                self._write_leaf(page, entries, next_leaf)
                self.pool.unpin(page_id, True)
                return None
            # split leaf (rewrite via helper so next-leaf pointers stay correct)
            self.pool.unpin(page_id)
            return self._leaf_split_correct(page_id, entries)
        # internal
        children, keys = self._internal_entries(page)
        self.pool.unpin(page_id)
        idx = 0
        while idx < len(keys) and compare_keys(k, keys[idx]) >= 0:
            idx += 1
        child = children[idx]
        split = self._insert_recursive(child, k, row_id)
        if split is None:
            return None
        sep_key, right_page = split
        page = self.pool.get(page_id)
        children, keys = self._internal_entries(page)
        # insert separator after idx
        keys.insert(idx, sep_key)
        children.insert(idx + 1, right_page)
        total = sum(2 + len(ek) + 4 + 4 for ek in keys) + 8
        if total < 3500:
            self._write_internal(page, children, keys)
            self.pool.unpin(page_id, True)
            return None
        # split internal
        mid = len(keys) // 2
        promote = keys[mid]
        left_keys, right_keys = keys[:mid], keys[mid + 1 :]
        left_children, right_children = children[: mid + 1], children[mid + 1 :]
        self._write_internal(page, left_children, left_keys)
        new_page = self.pool.new_page()
        self._write_internal(new_page, right_children, right_keys)
        self.pool.unpin(page_id, True)
        rid = new_page.page_id
        self.pool.unpin(new_page.page_id, True)
        return promote, rid

    def _leaf_split_correct(self, page_id: int, entries: List[Tuple[bytes, int]]) -> Tuple[bytes, int]:
        page = self.pool.get(page_id)
        old_next = page.next_page
        mid = len(entries) // 2
        left, right = entries[:mid], entries[mid:]
        new_page = self.pool.new_page()
        self._write_leaf(page, left, new_page.page_id)
        self._write_leaf(new_page, right, old_next)
        sep = right[0][0]
        self.pool.unpin(page_id, True)
        rid = new_page.page_id
        self.pool.unpin(new_page.page_id, True)
        return sep, rid

    def delete(self, key: Value, row_id: int) -> bool:
        k = self.encode(key)
        return self._delete_from_leaf(self.root_page, k, row_id)

    def _delete_from_leaf(self, page_id: int, k: bytes, row_id: int) -> bool:
        page = self.pool.get(page_id)
        if page.page_type == PT_BTREE_LEAF:
            entries = self._leaf_entries(page)
            new_entries = [(ek, rid) for ek, rid in entries if not (compare_keys(ek, k) == 0 and rid == row_id)]
            changed = len(new_entries) != len(entries)
            if changed:
                self._write_leaf(page, new_entries, page.next_page)
            self.pool.unpin(page_id, changed)
            return changed
        children, keys = self._internal_entries(page)
        self.pool.unpin(page_id)
        idx = 0
        while idx < len(keys) and compare_keys(k, keys[idx]) >= 0:
            idx += 1
        return self._delete_from_leaf(children[idx], k, row_id)
