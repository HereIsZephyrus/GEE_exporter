"""DB sink: upsert sampled forcing rows into PostgreSQL via an injected DBClient."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from gee_exporter.db.schema import ensure_forcing_table, upsert_forcing
from gee_exporter.jobs.models import JobRecord, WriteParams
from gee_exporter.write.base import BaseWriter

if TYPE_CHECKING:
    from gee_exporter.db.client import DBClient

log = logging.getLogger(__name__)


class DBWriter(BaseWriter):
    """Write sampled forcing data to a PostgreSQL table.

    ``ensure_forcing_table`` is called on every write; it uses
    ``CREATE TABLE IF NOT EXISTS`` (ShareLock only) so concurrent
    calls never block each other or ongoing DML.

    Args:
        params: Write configuration (``db_table`` is read from here).
        db: Authenticated :class:`~gee_exporter.db.client.DBClient` instance
            injected by the factory.
    """

    def __init__(self, params: WriteParams, db: "DBClient") -> None:
        self._params = params
        self._db = db

    # ------------------------------------------------------------------
    # BaseWriter interface
    # ------------------------------------------------------------------

    def write(self, record: JobRecord) -> None:
        """Upsert sampled forcing rows for *record* into the configured table.

        Args:
            record: Completed or Write-state job record with a valid
                ``local_sample_path``.

        Raises:
            ValueError: If ``local_sample_path`` is not set.
            FileNotFoundError: If the sample Parquet file does not exist.
        """
        if not record.local_sample_path:
            raise ValueError(
                f"Job {record.spec.job_id}: local_sample_path is not set"
            )

        src = Path(record.local_sample_path)
        if not src.is_file():
            raise FileNotFoundError(
                f"Job {record.spec.job_id}: sample file not found at {src}"
            )

        df = pd.read_parquet(str(src))

        id_col = record.spec.sample.id_column
        if id_col != "hylak_id":
            df = df.rename(columns={id_col: "hylak_id"})

        band_cols = [c for c in df.columns if c not in ("hylak_id", "date")]
        table = self._params.db_table

        with self._db.connection_context() as conn:
            from psycopg import sql as _sql  # pylint: disable=import-outside-toplevel

            conn.execute(
                _sql.SQL("SET synchronous_commit = {}").format(_sql.Literal("off")),
            )
            ensure_forcing_table(conn, table, band_cols)
            upsert_forcing(conn, table, df)

        log.info(
            "Job %s: upserted %d row(s) into table %r",
            record.spec.job_id,
            len(df),
            table,
        )


__all__ = ["DBWriter"]
