"""DbSinkStep — upsert sampled Parquet rows into a PostgreSQL table.

The step reads the Parquet artifact produced by a preceding
:class:`~gee_exporter.steps.zonal_sample.ZonalSampleStep`, determines the
band columns dynamically from the DataFrame schema, and upserts them via
``COPY`` + ``INSERT … ON CONFLICT``.

The table is created on first write with ``CREATE TABLE IF NOT EXISTS``.
The primary key is ``(<id_column>, date)``, fully configurable — no
``hylak_id`` assumption.

Usage in pipeline YAML::

    postprocess:
      - step: zonal_sample
        params:
          geometry_path: lakes.geojson
          id_column: hylak_id
      - step: db_sink
        params:
          table: era5_forcing
          id_column: hylak_id   # must match upstream zonal_sample id_column
"""

from __future__ import annotations

import logging
from typing import Any

from gee_exporter.core.postprocess import Artifact

log = logging.getLogger(__name__)


class DbSinkStep:
    """Upsert a Parquet artifact into PostgreSQL.

    Requires the ``postgres`` extra (``pip install gee-exporter[postgres]``).

    Args:
        table: Target table name (not schema-qualified).
        id_column: Name of the primary identifier column in the Parquet file
            (default ``"feature_id"``).
    """

    name = "db_sink"

    def __init__(self, table: str, id_column: str = "feature_id") -> None:
        self._table = table
        self._id_column = id_column

    def run(self, artifact: Artifact, job_context: dict[str, Any]) -> Artifact:
        """Upsert *artifact* (Parquet) into the configured PostgreSQL table.

        Args:
            artifact: Must have ``format == "parquet"``.
            job_context: Unused; present for protocol compliance.

        Returns:
            The same artifact unchanged.
        """
        try:
            import pandas as pd  # pylint: disable=import-outside-toplevel
            import psycopg  # pylint: disable=import-outside-toplevel
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "DbSinkStep requires 'psycopg'. "
                "Install with: pip install gee-exporter[postgres]"
            ) from exc

        from gee_exporter.db.client import DBClient  # pylint: disable=import-outside-toplevel
        from gee_exporter.db.schema import (  # pylint: disable=import-outside-toplevel
            ensure_forcing_table,
            upsert_forcing,
        )

        df = pd.read_parquet(str(artifact.path))

        id_col = self._id_column
        if id_col not in df.columns and "feature_id" in df.columns:
            df = df.rename(columns={"feature_id": id_col})

        band_cols = [c for c in df.columns if c not in (id_col, "date")]

        db = DBClient.from_config()
        with db.connection_context() as conn:
            ensure_forcing_table(conn, self._table, id_col, band_cols)
            upsert_forcing(conn, self._table, df, id_column=id_col)

        log.info(
            "DbSinkStep: upserted %d rows into table %r",
            len(df),
            self._table,
        )
        return artifact  # pass artifact unchanged


__all__ = ["DbSinkStep"]
