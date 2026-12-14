"""Backend for executing queries via a Databricks SQL warehouse (databricks-sql-connector)."""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from typing import TYPE_CHECKING, Any

import narwhals as nw
from rich.console import Console

from pydatalake._internal.connection_status import (
    DATABRICKS,
    ConnectionStatus,
    save_status,
)
from pydatalake._lazy import install_extras_hint, lazy_import
from pydatalake.backends.base import Backend
from pydatalake.dbx._auth import raise_if_auth_error, resolve_dbx_token
from pydatalake.dbx._warehouse import _WH_PATH_PREFIX, resolve_warehouse
from pydatalake.exceptions import AuthenticationError

_stderr = Console(stderr=True)

if TYPE_CHECKING:
    from databricks.sql.client import Connection

dbsql = lazy_import("databricks.sql")
dbx_sdk = lazy_import("databricks.sdk")

_logger = logging.getLogger(__name__)


def _require(pkg_proxy: Any, pkg_name: str, extra: str = "dbx") -> None:
    """Ensure *pkg_proxy* resolves, re-raising with an install hint."""
    try:
        pkg_proxy._resolve()
    except ImportError as exc:
        raise ImportError(
            f"{pkg_name} is required for the sqlwarehouse backend but is not installed.\n"
            f"{install_extras_hint(extra, 'local')}"
        ) from exc


class DatabricksSQLBackend(Backend):
    """Backend that executes SQL on a Databricks SQL warehouse.

    Uses ``databricks-sql-connector`` with the Thrift protocol and CloudFetch
    for fast Arrow-native result transfer. Supports both SQL warehouses and
    all-purpose clusters (via their ``http_path``).

    Parameters
    ----------
    server_hostname : str
        Databricks workspace hostname (e.g. ``"myorg.cloud.databricks.com"``).
    http_path : str
        HTTP path for the SQL warehouse or cluster
        (e.g. ``"/sql/1.0/warehouses/abc123"``).
    access_token : str or None
        Personal access token. If ``None``, auth is resolved via
        ``databricks-sdk`` ``Config`` using the given ``profile``.
    profile : str or None
        Databricks CLI profile name for token resolution.
    catalog : str or None
        Initial catalog to use.
    schema : str or None
        Initial schema to use.
    """

    name = "sqlwarehouse"
    target_dialect = "spark"
    _columns_use_describe = True

    def __init__(
        self,
        server_hostname: str,
        http_path: str,
        access_token: str | None = None,
        profile: str | None = None,
        catalog: str | None = None,
        schema: str | None = None,
    ):
        self._server_hostname = server_hostname
        self._http_path = http_path
        self._access_token = access_token
        self._profile = profile
        self._catalog = catalog
        self._schema = schema
        self._connection: Connection | None = None
        self._close_connection: weakref.finalize | None = None
        self._resolved: bool = False

    def _get_access_token(self) -> str | None:
        """Resolve an access token from the databricks-sdk Config."""
        if self._access_token:
            return self._access_token
        _require(dbx_sdk, "databricks-sdk")
        try:
            return resolve_dbx_token(self._server_hostname, self._profile) or self._access_token
        except AuthenticationError:
            raise
        except Exception as exc:
            raise_if_auth_error(exc)
            raise

    def _get_connection(self):
        """Lazily create and return a SQL warehouse connection."""
        if self._connection is not None:
            return self._connection
        _require(dbsql, "databricks-sql-connector")

        if not self._resolved:
            t_resolve = time.monotonic()
            warehouse_id = self._extract_warehouse_id(self._http_path)
            if warehouse_id:
                resolved = resolve_warehouse(warehouse_id, self._server_hostname, self._profile)
                if resolved.was_redirected:
                    self._http_path = resolved.http_path
                    _logger.info(
                        "Warehouse %r is %s — switched to %r (RUNNING)",
                        resolved.original_name,
                        resolved.original_state,
                        resolved.name,
                    )
                    _stderr.print(
                        f'[bold]⚡ Warehouse "{resolved.original_name}" is '
                        f"{resolved.original_state} — automatically switched to "
                        f'"{resolved.name}" (RUNNING) to save you the wait.[/bold]'
                    )
                elif resolved.original_state not in ("RUNNING", "UNKNOWN"):
                    _logger.info(
                        "No running warehouses found — using %r (%s)",
                        resolved.original_name,
                        resolved.original_state,
                    )
                    _stderr.print(
                        f"[bold]⏳ No running warehouses found — using configured "
                        f'warehouse "{resolved.original_name}" ({resolved.original_state}). '
                        f"It may take a few minutes to start.[/bold]"
                    )
            self._resolved = True
            _logger.debug("Warehouse resolution took %.0fms", (time.monotonic() - t_resolve) * 1000)

        connect_kwargs = {
            "server_hostname": self._server_hostname,
            "http_path": self._http_path,
        }
        if self._access_token:
            connect_kwargs["access_token"] = self._access_token
        else:
            token = self._get_access_token()
            if token:
                connect_kwargs["access_token"] = token
        if self._catalog:
            connect_kwargs["catalog"] = self._catalog
        if self._schema:
            connect_kwargs["schema"] = self._schema

        t_connect = time.monotonic()
        connection = dbsql.connect(**connect_kwargs)
        _logger.debug("dbsql.connect() took %.0fms", (time.monotonic() - t_connect) * 1000)
        # Close on GC or at interpreter exit, before module teardown.
        self._close_connection = weakref.finalize(self, connection.close)
        self._connection = connection
        save_status(DATABRICKS, ConnectionStatus.connected)
        return connection

    def execute(self, query: str, **kwargs) -> nw.DataFrame:
        _logger.info("Executing query on SQL warehouse: %s", query)
        try:
            return self._execute_query(query)
        except Exception as exc:
            if self._is_connection_error(exc):
                _logger.warning("Connection lost, reconnecting: %s", exc)
                self.close()
                return self._execute_query(query)
            raise

    def _execute_query(self, query: str) -> nw.DataFrame:
        """Execute a query on the SQL warehouse and return a narwhals DataFrame."""
        conn = self._get_connection()
        cursor = conn.cursor()
        try:
            cursor.execute(query)
            arrow_table = cursor.fetchall_arrow()
        finally:
            cursor.close()
        return nw.from_native(arrow_table)

    @staticmethod
    def _is_connection_error(exc: Exception) -> bool:
        """Check if an exception indicates a stale or broken connection."""
        msg = str(exc).lower()
        return (
            "closed file" in msg
            or "broken pipe" in msg
            or "connection reset" in msg
            or "connection refused" in msg
            or "connection lost" in msg
        )

    @staticmethod
    def _extract_warehouse_id(http_path: str) -> str | None:
        """Extract warehouse ID from an http_path.

        Parameters
        ----------
        http_path : str
            e.g. ``"/sql/1.0/warehouses/abc123"``.

        Returns
        -------
        str or None
            The warehouse ID, or ``None`` for non-warehouse paths
            (e.g. cluster paths like ``"/sql/protocolv1/o/..."``).
        """
        if http_path.startswith(_WH_PATH_PREFIX):
            return http_path[len(_WH_PATH_PREFIX) :]
        return None

    async def execute_async(self, query: str, **kwargs) -> nw.DataFrame:
        _logger.info("Executing query on SQL warehouse (async): %s", query)
        return await asyncio.to_thread(self.execute, query, **kwargs)

    def close(self):
        """Close the SQL warehouse connection."""
        if self._close_connection is not None:
            self._close_connection.detach()
            self._close_connection = None
        if self._connection is not None:
            self._connection.close()
            self._connection = None
