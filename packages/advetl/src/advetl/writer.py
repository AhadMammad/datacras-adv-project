"""Writes RecordBatches to local Parquet files, rolling to a new file at a size target."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq


@dataclass(frozen=True)
class LocalFile:
    path: Path
    rows: int
    bytes: int


class ParquetRoller:
    """Buffers batches into row groups of `row_group_rows`; closes a file once it reaches `target_bytes`
    and hands it to `on_file_closed` (which uploads and deletes it), so local disk use stays bounded."""

    def __init__(self, schema: pa.Schema, spool: Path, *, target_bytes: int, row_group_rows: int,
                 compression: str, on_file_closed: Callable[[LocalFile], None]) -> None:
        self.schema, self.spool = schema, spool
        self.target_bytes, self.row_group_rows, self.compression = target_bytes, row_group_rows, compression
        self.on_file_closed = on_file_closed
        self.buf: list[pa.RecordBatch] = []
        self.buf_rows = 0
        self.writer: pq.ParquetWriter | None = None
        self.path: Path | None = None
        self.file_rows = 0
        self.seq = 0
        self.rows = self.bytes = self.files = 0
        spool.mkdir(parents=True, exist_ok=True)

    def write(self, batch: pa.RecordBatch) -> None:
        if batch.num_rows:
            self.buf.append(batch)
            self.buf_rows += batch.num_rows
            if self.buf_rows >= self.row_group_rows:
                self._flush()

    def _flush(self) -> None:
        if not self.buf:
            return
        if self.writer is None:
            self.path = self.spool / f"part-{self.seq:05d}.parquet"
            self.seq += 1
            self.writer = pq.ParquetWriter(self.path, self.schema, version="2.6", compression=self.compression,
                                           coerce_timestamps="us", allow_truncated_timestamps=False)
        table = pa.Table.from_batches(self.buf, schema=self.schema)
        self.writer.write_table(table, row_group_size=max(table.num_rows, 1))
        self.file_rows += table.num_rows
        self.buf, self.buf_rows = [], 0
        if self.path.stat().st_size >= self.target_bytes:
            self._close_file()

    def _close_file(self) -> None:
        if self.writer is None:
            return
        self.writer.close()
        size = self.path.stat().st_size
        f = LocalFile(self.path, self.file_rows, size)
        self.writer, self.file_rows = None, 0
        self.rows += f.rows
        self.bytes += f.bytes
        self.files += 1
        self.on_file_closed(f)

    def close(self) -> tuple[int, int, int]:
        """Flushes and closes the last file; returns (rows, bytes, files)."""
        self._flush()
        self._close_file()
        return self.rows, self.bytes, self.files

    def abort(self) -> None:
        if self.writer is not None:
            self.writer.close()
            self.writer = None
        if self.path and self.path.exists():
            self.path.unlink()
