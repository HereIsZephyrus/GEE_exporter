"""WriteBuffer: coalescing write buffer for PostgreSQL bulk upserts.

Multiple executor threads call :meth:`submit` to enqueue DataFrames.
A background daemon thread periodically flushes all pending data into
a single ``COPY`` + ``INSERT … ON CONFLICT`` transaction, drastically
reducing the number of WAL fsync calls on mechanical hard drives.

The flush connection uses ``synchronous_commit = off`` so PostgreSQL
returns immediately after writing to its WAL buffer without waiting
for the OS to fsync.  Data durability is acceptable here because the
source parquet files remain on disk until the CLEANUP state.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pandas as pd
import psycopg
from psycopg import sql

from gee_exporter.db.schema import ensure_forcing_table, upsert_forcing

if TYPE_CHECKING:
    from gee_exporter.db.client import DBClient

log = logging.getLogger(__name__)


@dataclass
class _FlushItem:
    """One pending submission waiting for a flush cycle."""

    table: str
    df: pd.DataFrame
    band_cols: list[str]
    event: threading.Event = field(default_factory=threading.Event)
    error: BaseException | None = None


class WriteBuffer:
    """Thread-safe coalescing write buffer.

    Args:
        db: Database client used to open connections for each flush.
        flush_interval: Maximum seconds between automatic flushes.
        max_pending_rows: Row count safety-valve that triggers an
            immediate flush (prevents unbounded memory growth).
    """

    def __init__(
        self,
        db: "DBClient",
        flush_interval: float = 5.0,
        max_pending_rows: int = 1_000_000,
    ) -> None:
        self._db = db
        self._flush_interval = flush_interval
        self._max_pending_rows = max_pending_rows

        self._lock = threading.Lock()
        self._pending: list[_FlushItem] = []
        self._pending_rows = 0

        self._closed = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="write-buffer-flush",
        )
        self._thread.start()
        log.info(
            "WriteBuffer started (flush_interval=%.1fs, max_rows=%d)",
            flush_interval,
            max_pending_rows,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def submit(
        self,
        table: str,
        df: pd.DataFrame,
        band_cols: list[str],
    ) -> None:
        """Enqueue *df* and block until flushed to the database.

        Raises whatever exception the flush encountered, so callers
        can propagate write failures normally.
        """
        if self._closed.is_set():
            raise RuntimeError("WriteBuffer is closed")

        item = _FlushItem(table=table, df=df, band_cols=band_cols)
        trigger = False

        with self._lock:
            self._pending.append(item)
            self._pending_rows += len(df)
            if self._pending_rows >= self._max_pending_rows:
                trigger = True

        if trigger:
            self._do_flush()

        item.event.wait()
        if item.error is not None:
            raise item.error

    @property
    def pending_rows(self) -> int:
        return self._pending_rows

    def flush(self) -> None:
        """Force a synchronous flush of all pending data."""
        self._do_flush()

    def close(self) -> None:
        """Stop the background thread and flush remaining data."""
        self._closed.set()
        self._thread.join(timeout=30)
        self._do_flush()
        log.info("WriteBuffer closed.")

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _loop(self) -> None:
        while not self._closed.wait(self._flush_interval):
            self._do_flush()

    def _do_flush(self) -> None:
        with self._lock:
            if not self._pending:
                return
            batch = self._pending
            self._pending = []
            self._pending_rows = 0

        by_table: dict[str, tuple[list[pd.DataFrame], set[str], list[_FlushItem]]] = {}
        for item in batch:
            entry = by_table.setdefault(item.table, ([], set(), []))
            entry[0].append(item.df)
            entry[1].update(item.band_cols)
            entry[2].append(item)

        for table, (dfs, band_col_set, items) in by_table.items():
            error: BaseException | None = None
            try:
                combined = pd.concat(dfs, ignore_index=True)
                total_rows = len(combined)
                sorted_bands = sorted(band_col_set)

                with self._db.connection_context() as conn:
                    conn.execute(
                        sql.SQL("SET synchronous_commit = {}").format(
                            sql.Literal("off"),
                        ),
                    )
                    ensure_forcing_table(conn, table, sorted_bands)
                    upsert_forcing(conn, table, combined)

                log.info(
                    "WriteBuffer: flushed %d rows (%d jobs) into %r",
                    total_rows,
                    len(items),
                    table,
                )
            except Exception as exc:  # pylint: disable=broad-except
                log.error("WriteBuffer: flush to %r failed: %s", table, exc)
                error = exc

            for item in items:
                item.error = error
                item.event.set()


__all__ = ["WriteBuffer"]
