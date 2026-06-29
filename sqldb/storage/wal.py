"""Write-Ahead Log for crash recovery (ARIES-inspired, simplified)."""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import List, Optional


class RecType(IntEnum):
    BEGIN = 1
    COMMIT = 2
    ABORT = 3
    INSERT = 4
    UPDATE = 5
    DELETE = 6
    CHECKPOINT = 7
    CREATE_TABLE = 8


@dataclass
class LogRecord:
    lsn: int
    txn_id: int
    rec_type: RecType
    table_name: str = ""
    page_id: int = 0
    slot: int = 0
    before_image: bytes = b""
    after_image: bytes = b""
    info: str = ""

    def serialize(self) -> bytes:
        name = self.table_name.encode("utf-8")
        info = self.info.encode("utf-8")
        header = struct.pack(
            "<Q Q B I I I I I I",
            self.lsn,
            self.txn_id,
            int(self.rec_type),
            len(name),
            self.page_id,
            self.slot,
            len(self.before_image),
            len(self.after_image),
            len(info),
        )
        return header + name + self.before_image + self.after_image + info

    @staticmethod
    def deserialize(buf: bytes, offset: int = 0) -> tuple["LogRecord", int]:
        lsn, txn_id, rec_type, nlen, page_id, slot, blen, alen, ilen = struct.unpack_from(
            "<Q Q B I I I I I I", buf, offset
        )
        offset += struct.calcsize("<Q Q B I I I I I I")
        name = buf[offset : offset + nlen].decode("utf-8")
        offset += nlen
        before = buf[offset : offset + blen]
        offset += blen
        after = buf[offset : offset + alen]
        offset += alen
        info = buf[offset : offset + ilen].decode("utf-8")
        offset += ilen
        return (
            LogRecord(lsn, txn_id, RecType(rec_type), name, page_id, slot, before, after, info),
            offset,
        )


class WAL:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lsn = 0
        self._fh = open(self.path, "ab+")
        self._load_lsn()

    def _load_lsn(self):
        self._fh.seek(0)
        data = self._fh.read()
        offset = 0
        max_lsn = 0
        while offset + 4 <= len(data):
            if offset + 4 > len(data):
                break
            (rec_len,) = struct.unpack_from("<I", data, offset)
            offset += 4
            if offset + rec_len > len(data):
                break
            rec, _ = LogRecord.deserialize(data, offset)
            max_lsn = max(max_lsn, rec.lsn)
            offset += rec_len
        self._lsn = max_lsn

    def close(self):
        fh = getattr(self, "_fh", None)
        if fh is None or fh.closed:
            return
        fh.flush()
        os.fsync(fh.fileno())
        fh.close()

    def append(self, rec: LogRecord) -> int:
        self._lsn += 1
        rec.lsn = self._lsn
        payload = rec.serialize()
        self._fh.write(struct.pack("<I", len(payload)) + payload)
        return rec.lsn

    def flush(self, up_to_lsn: Optional[int] = None):
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def read_all(self) -> List[LogRecord]:
        self._fh.flush()
        with open(self.path, "rb") as f:
            data = f.read()
        records = []
        offset = 0
        while offset + 4 <= len(data):
            (rec_len,) = struct.unpack_from("<I", data, offset)
            offset += 4
            if offset + rec_len > len(data):
                break
            rec, _ = LogRecord.deserialize(data, offset)
            records.append(rec)
            offset += rec_len
        return records

    def truncate(self):
        self._fh.close()
        self._fh = open(self.path, "wb+")
        self._lsn = 0
