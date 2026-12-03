"""Shared DuckDB connection setup for S3-backed reads.

Builds a DuckDB connection with the ``httpfs`` extension loaded and S3
credentials sourced from a boto3 ``Session``.  Used by both the catalog-aware
:class:`pydatalake.backends.duckdb.DuckDBBackend` and the raw S3 parquet path
(:mod:`pydatalake.core._s3_parquet`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydatalake._lazy import lazy_import

if TYPE_CHECKING:
    import duckdb as _duckdb_mod

duckdb = lazy_import("duckdb")
boto3 = lazy_import("boto3")


def open_duckdb_s3_connection(
    session: Any,
    region: str,
    *,
    memory_limit: str | None = None,
    threads: int | None = None,
    secret_name: str = "pydatalake_s3",
) -> _duckdb_mod.DuckDBPyConnection:
    """Open a DuckDB connection wired up for S3 reads.

    Parameters
    ----------
    session
        A ``boto3.Session`` whose credentials will be installed as a DuckDB
        secret for the ``httpfs`` extension.
    region
        AWS region for the S3 secret.
    memory_limit
        Optional DuckDB ``memory_limit`` (e.g. ``"4GB"``).
    threads
        Optional DuckDB thread count.
    secret_name
        Name of the DuckDB secret. Defaults to ``"pydatalake_s3"``.

    Returns
    -------
    duckdb.DuckDBPyConnection
        A connection with ``httpfs`` loaded and S3 credentials configured.
    """
    conn = duckdb.connect()

    if memory_limit:
        conn.execute(f"SET memory_limit = '{memory_limit}'")
    if threads:
        conn.execute(f"SET threads = {threads}")

    conn.install_extension("httpfs")
    conn.load_extension("httpfs")

    creds = session.get_credentials()
    if creds is None:
        raise RuntimeError("No AWS credentials found in boto3 session")
    frozen = creds.get_frozen_credentials()

    # CREATE SECRET configures S3 credentials for httpfs (and the delta
    # extension when later loaded).  DuckDB does not support parameterized
    # queries here; f-string interpolation is required, so we wrap in
    # try/except to prevent credential leakage in tracebacks.
    token_clause = f", SESSION_TOKEN '{frozen.token}'" if frozen.token else ""
    try:
        conn.execute(f"""
            CREATE SECRET IF NOT EXISTS {secret_name} (
                TYPE S3,
                KEY_ID '{frozen.access_key}',
                SECRET '{frozen.secret_key}'{token_clause},
                REGION '{region}'
            )
        """)
    except Exception as exc:
        raise RuntimeError("Failed to create DuckDB S3 credentials secret") from exc

    return conn
