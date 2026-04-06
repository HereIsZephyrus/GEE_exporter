"""DDL helpers and DML for pipeline output tables.

``ensure_forcing_table`` creates the table (with all band columns) using
``CREATE TABLE IF NOT EXISTS``.  This only acquires a ShareLock, which is
fully compatible with concurrent DML — no ``ALTER TABLE`` and therefore no
``AccessExclusiveLock`` is ever needed.

``upsert_forcing`` bulk-loads rows via ``COPY`` into a temporary staging
table, then merges them into the target table with a single
``INSERT … ON CONFLICT DO UPDATE``.  This is 10–30× faster than
``executemany`` and holds a ``RowExclusiveLock`` for seconds instead of
minutes.

Both functions accept a configurable *id_column* so no field name is
hardcoded in the engine.
"""

from __future__ import annotations

import logging

import pandas as pd
import psycopg
from psycopg import sql

log = logging.getLogger(__name__)


def ensure_forcing_table(
    conn: psycopg.Connection,
    table: str,
    id_column: str,
    band_columns: list[str],
) -> None:
    """Create *table* with *id_column*, ``date``, and all *band_columns*.

    Uses ``CREATE TABLE IF NOT EXISTS`` (ShareLock only) so multiple
    processes can call this concurrently without blocking each other.

    Args:
        conn: Open psycopg connection.
        table: Target table name (not schema-qualified).
        id_column: Primary identifier column name (e.g. ``"hylak_id"``).
        band_columns: Band column names (e.g. ``["temperature_2m", ...]``).
    """
    band_defs = sql.SQL(",\n    ").join(
        sql.SQL("{col} DOUBLE PRECISION").format(col=sql.Identifier(c))
        for c in band_columns
    )

    create_stmt = sql.SQL(
        "CREATE TABLE IF NOT EXISTS {table} (\n"
        "    {id_col}    INTEGER      NOT NULL,\n"
        "    date        DATE         NOT NULL,\n"
        "    {bands},\n"
        "    ingested_at TIMESTAMPTZ  DEFAULT now(),\n"
        "    PRIMARY KEY ({id_col}, date)\n"
        ")"
    ).format(
        table=sql.Identifier(table),
        id_col=sql.Identifier(id_column),
        bands=band_defs,
    )

    with conn.cursor() as cur:
        cur.execute(create_stmt)
    conn.commit()
    log.debug(
        "Ensured table %r with id_column=%r and band columns %s",
        table,
        id_column,
        band_columns,
    )


def upsert_forcing(
    conn: psycopg.Connection,
    table: str,
    df: pd.DataFrame,
    id_column: str = "feature_id",
) -> None:
    """Bulk-upsert rows from *df* into *table*.

    Strategy:
        1. ``COPY`` the DataFrame into a session-local ``TEMP TABLE``.
        2. ``INSERT INTO … SELECT … ON CONFLICT DO UPDATE`` from the
           staging table into the real table.

    Args:
        conn: Open psycopg connection.
        table: Target table name.
        df: DataFrame with columns ``[<id_column>, date, <bands...>]``.
        id_column: Name of the primary identifier column in *df*.
    """
    if df.empty:
        log.debug("Nothing to upsert into %r (empty DataFrame)", table)
        return

    band_cols = [c for c in df.columns if c not in (id_column, "date")]
    all_cols = [id_column, "date"] + band_cols

    tbl = sql.Identifier(table)
    col_list = sql.SQL(", ").join(sql.Identifier(c) for c in all_cols)
    update_set = sql.SQL(", ").join(
        sql.SQL("{c} = EXCLUDED.{c}").format(c=sql.Identifier(c))
        for c in band_cols
    )

    staging = "_gee_exporter_staging"

    with conn.cursor() as cur:
        cur.execute(
            sql.SQL(
                "CREATE TEMP TABLE {stg} (LIKE {tbl} INCLUDING DEFAULTS) ON COMMIT DROP"
            ).format(stg=sql.Identifier(staging), tbl=tbl)
        )

    copy_cmd = sql.SQL("COPY {stg} ({cols}) FROM STDIN").format(
        stg=sql.Identifier(staging), cols=col_list,
    )
    clean = df[all_cols].where(df[all_cols].notna(), other=None)

    with conn.cursor() as cur:
        with cur.copy(copy_cmd) as copy:
            for row in clean.itertuples(index=False, name=None):
                copy.write_row(row)

    merge_stmt = sql.SQL(
        "INSERT INTO {tbl} ({cols}) "
        "SELECT {cols} FROM {stg} "
        "ON CONFLICT ({id_col}, date) DO UPDATE SET "
        "{updates}, ingested_at = now()"
    ).format(
        tbl=tbl,
        cols=col_list,
        stg=sql.Identifier(staging),
        id_col=sql.Identifier(id_column),
        updates=update_set,
    )

    with conn.cursor() as cur:
        cur.execute(merge_stmt)
    conn.commit()
    log.info("Upserted %d row(s) into table %r", len(df), table)


__all__ = ["ensure_forcing_table", "upsert_forcing"]
