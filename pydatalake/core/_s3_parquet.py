"""Read parquet files directly from S3 via DuckDB, without a catalog entry."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import narwhals as nw

from pydatalake._constants import DEFAULT_AWS_PROFILE, DEFAULT_REGION
from pydatalake._lazy import lazy_import
from pydatalake.auth import session_profile
from pydatalake.backends._duckdb_conn import open_duckdb_s3_connection
from pydatalake.sql.query import apply_limit

if TYPE_CHECKING:
    import duckdb as _duckdb_mod

boto3 = lazy_import("boto3")

_logger = logging.getLogger(__name__)


def _build_query(
    columns: list[str] | None,
    where: str | None,
    limit: int | None,
) -> str:
    """Build the DuckDB query string for a read_parquet call.

    The S3 URI is bound separately as a query parameter (``?``).
    """
    select_clause = "*" if not columns else ", ".join(columns)
    sql = f"SELECT {select_clause} FROM read_parquet(?, union_by_name=true)"
    if where:
        sql += f" WHERE {where}"
    if limit is not None:
        sql = apply_limit(sql, int(limit))
    return sql


def run_read_parquet(
    conn: _duckdb_mod.DuckDBPyConnection,
    s3_uri: str,
    *,
    columns: list[str] | None = None,
    where: str | None = None,
    limit: int | None = 10000,
) -> nw.DataFrame:
    """Run a read_parquet query on an existing DuckDB connection.

    Lets callers (e.g. :class:`~pydatalake.core._fetcher.DataFetcher`)
    reuse one connection across many reads.

    Parameters
    ----------
    conn
        Open DuckDB connection (typically from
        :func:`~pydatalake.backends._duckdb_conn.open_duckdb_s3_connection`).
    s3_uri
        S3 URI or DuckDB glob.
    columns, where, limit
        See :func:`read_parquet_s3`.
    """
    if not s3_uri.startswith("s3://"):
        raise ValueError(f"Expected an s3:// URI, got: {s3_uri!r}")

    sql = _build_query(columns, where, limit)
    _logger.info("Reading parquet from %s", s3_uri)
    arrow_table = conn.execute(sql, [s3_uri]).to_arrow_table()
    return nw.from_native(arrow_table)


def read_parquet_s3(
    s3_uri: str,
    *,
    columns: list[str] | None = None,
    where: str | None = None,
    limit: int | None = 10000,
    aws_profile: str = DEFAULT_AWS_PROFILE,
    region: str = DEFAULT_REGION,
) -> nw.DataFrame:
    """Read parquet file(s) from S3 and return a narwhals DataFrame.

    Opens a one-shot DuckDB connection with the ``httpfs`` extension
    and closes it before returning.  Requires the ``[local]`` extra
    (``duckdb`` and ``boto3``).

    For repeated reads, construct ``DataFetcher(backend="duckdb")`` and
    call :meth:`~pydatalake.DataFetcher.read_parquet` — the backend
    caches its DuckDB connection across calls.

    Parameters
    ----------
    s3_uri : str
        S3 URI or DuckDB glob (e.g. ``"s3://bucket/path/*.parquet"``).
    columns : list[str] or None, default=None
        Columns to project.  ``None`` selects all (``*``).
    where : str or None, default=None
        Optional ``WHERE`` clause body (without the leading keyword).
        Passed through verbatim to DuckDB — same trust model as
        :meth:`pydatalake.DataFetcher.sql`.
    limit : int or None, default=10000
        Row limit.  Pass ``None`` to disable.
    aws_profile : str, default=``"default"``
        boto3 profile used to source S3 credentials.
    region : str, default=``"us-west-2"``
        AWS region for the S3 secret.

    Returns
    -------
    narwhals.DataFrame
        Query result.

    Raises
    ------
    ValueError
        If *s3_uri* does not start with ``"s3://"``.

    Examples
    --------
    >>> from pydatalake import read_parquet
    >>> df = read_parquet("s3://my-bucket/exports/*.parquet", limit=100)
    """
    if not s3_uri.startswith("s3://"):
        raise ValueError(f"Expected an s3:// URI, got: {s3_uri!r}")

    session = _open_session(aws_profile, region)
    conn = open_duckdb_s3_connection(session, region)
    try:
        return run_read_parquet(conn, s3_uri, columns=columns, where=where, limit=limit)
    finally:
        conn.close()


def _open_session(aws_profile: str, region: str) -> Any:
    """Build a boto3 session for *aws_profile* / *region*."""
    return boto3.Session(profile_name=session_profile(aws_profile), region_name=region)
