"""Internal backend factory registry.

Centralizes the mapping from :data:`~pydatalake.backends.base.BackendStr`
string identifiers to factory callables that build concrete
:class:`Backend` instances from a :class:`DataFetcher`-like context.

The registry is consumed by :class:`pydatalake.core._fetcher.DataFetcher`
for both the primary backend and the fallback backend, replacing the
former duplicated ``if/elif`` chains.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from pydatalake._constants import DEFAULT_DBX_HTTP_PATH, DEFAULT_DBX_SERVER_HOSTNAME
from pydatalake.backends.base import Backend
from pydatalake.dbx._config import get as _dbx_cfg_get
from pydatalake.dbx._config import load_config as _dbx_load_config

if TYPE_CHECKING:
    import boto3

_logger = logging.getLogger(__name__)


class _BackendContext(Protocol):
    """Attributes read by backend factories from a ``DataFetcher``."""

    database: str
    data_source: str
    workgroup: str
    aws_profile: str
    region: str
    auto_auth: bool
    aws_account_id: str
    aws_role: str
    session: boto3.session.Session | None
    _athena_cache_seconds: int | None
    _athena_result_reuse_minutes: int | None
    _dbx_cluster_id: str | None
    _dbx_profile: str | None
    _dbx_host: str | None
    _sql_server_hostname: str | None
    _sql_http_path: str | None
    _bigquery_project: str
    _bigquery_location: str | None


def _make_athena(ctx: _BackendContext) -> Backend:
    """Build an :class:`AthenaBackend` from *ctx*."""
    from pydatalake.backends.athena import AthenaBackend

    return AthenaBackend(
        database=ctx.database,
        data_source=ctx.data_source,
        workgroup=ctx.workgroup,
        aws_profile=ctx.aws_profile,
        region=ctx.region,
        auto_auth=ctx.auto_auth,
        aws_account_id=ctx.aws_account_id,
        aws_role=ctx.aws_role,
        athena_cache_seconds=ctx._athena_cache_seconds,
        athena_result_reuse_minutes=ctx._athena_result_reuse_minutes,
        session=ctx.session,
    )


def _make_sparkremote(ctx: _BackendContext) -> Backend:
    """Build a :class:`DatabricksRemoteBackend` from *ctx* and dbx config."""
    from pydatalake.backends.dbxremote import DatabricksRemoteBackend

    return DatabricksRemoteBackend(
        cluster_id=ctx._dbx_cluster_id or _dbx_cfg_get("cluster_id"),
        profile=ctx._dbx_profile or _dbx_cfg_get("profile"),
        host=ctx._dbx_host or _dbx_cfg_get("host"),
    )


def _resolve(explicit: str | None, config_val: str | None, default: str) -> str:
    """Resolve a parameter: explicit param > config file > constant default."""
    if explicit is not None:
        return explicit
    if config_val is not None:
        return config_val
    return default


def _make_sqlwarehouse(ctx: _BackendContext) -> Backend:
    """Build a :class:`DatabricksSQLBackend` from *ctx* and dbx config."""
    from pydatalake.backends.dbxsql import DatabricksSQLBackend

    cfg = _dbx_load_config()
    sql_cfg = cfg.get("databricks_sql", {})
    server_hostname = _resolve(
        ctx._sql_server_hostname,
        sql_cfg.get("server_hostname"),
        DEFAULT_DBX_SERVER_HOSTNAME,
    )
    http_path = _resolve(
        ctx._sql_http_path,
        sql_cfg.get("http_path"),
        DEFAULT_DBX_HTTP_PATH,
    )

    # Warn when falling back to built-in defaults (no login / no config)
    if ctx._sql_server_hostname is None and not sql_cfg.get("server_hostname"):
        warnings.warn(
            "SQL warehouse not configured — using built-in defaults. "
            "Run 'pydatalake login' to select your own warehouse.",
            stacklevel=3,
        )

    return DatabricksSQLBackend(
        server_hostname=server_hostname,
        http_path=http_path,
        profile=cfg.get("databricks", {}).get("profile"),
        catalog=sql_cfg.get("catalog"),
        schema=sql_cfg.get("schema"),
    )


def _make_duckdb(ctx: _BackendContext) -> Backend:
    """Build a :class:`DuckDBBackend` from *ctx*."""
    from pydatalake.backends.duckdb import DuckDBBackend

    return DuckDBBackend(
        aws_profile=ctx.aws_profile,
        region=ctx.region,
        database=ctx.database,
        auto_auth=ctx.auto_auth,
        aws_account_id=ctx.aws_account_id,
        aws_role=ctx.aws_role,
    )


def _make_bigquery(ctx: _BackendContext) -> Backend:
    """Build a :class:`BigQueryBackend` from *ctx*."""
    from pydatalake.backends.bigquery import BigQueryBackend

    return BigQueryBackend(
        project=ctx._bigquery_project,
        location=ctx._bigquery_location,
    )


_BACKEND_FACTORIES: dict[str, Callable[[_BackendContext], Backend]] = {
    "athena": _make_athena,
    "sparkremote": _make_sparkremote,
    "sqlwarehouse": _make_sqlwarehouse,
    "duckdb": _make_duckdb,
    "bigquery": _make_bigquery,
}


def make_backend(name: str, ctx: _BackendContext) -> Backend:
    """Build a backend instance for the given *name* using *ctx*.

    Raises
    ------
    ValueError
        If *name* is not a recognized backend string.
    """
    try:
        factory = _BACKEND_FACTORIES[name]
    except KeyError as exc:
        valid = ", ".join(sorted(_BACKEND_FACTORIES))
        raise ValueError(f"Unknown backend string: {name!r}. Supported: {valid}") from exc
    return factory(ctx)


def supported_backends() -> frozenset[str]:
    """Return the set of backend string identifiers recognized by the registry."""
    return frozenset(_BACKEND_FACTORIES)
