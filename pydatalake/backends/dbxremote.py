"""Backend for executing queries on a remote Databricks cluster via DatabricksSQLExecutor."""

from __future__ import annotations

import asyncio
import logging

import narwhals as nw

from pydatalake._constants import DEFAULT_SPARKREMOTE_TIMEOUT_SECONDS
from pydatalake.backends.base import Backend
from pydatalake.dbx._sql import DatabricksSQLExecutor

_logger = logging.getLogger(__name__)


class DatabricksRemoteBackend(Backend):
    """Backend that executes SQL on a remote Databricks cluster.

    Uses ``DatabricksSQLExecutor`` to send queries to a running cluster and
    return results as pandas DataFrames, which are then wrapped in narwhals.

    This backend is used as a fallback when AthenaBackend encounters permission
    errors on certain Hive tables.
    """

    name = "sparkremote"
    target_dialect = "spark"
    _columns_use_describe = True

    def __init__(
        self,
        cluster_id: str | None = None,
        profile: str | None = None,
        host: str | None = None,
    ):
        self._executor = DatabricksSQLExecutor(cluster_id=cluster_id, profile=profile, host=host)

    def execute(self, query: str, **kwargs) -> nw.DataFrame:
        _logger.info("Executing query on remote Databricks cluster: %s", query)
        max_rows = kwargs.pop("max_rows", 100000)
        timeout = kwargs.pop("timeout_seconds", DEFAULT_SPARKREMOTE_TIMEOUT_SECONDS)
        pdf = self._executor.run_sql(query, max_rows=max_rows, timeout=timeout)
        return nw.from_native(pdf)

    async def execute_async(self, query: str, **kwargs) -> nw.DataFrame:
        _logger.info("Executing query on remote Databricks cluster: %s", query)
        max_rows = kwargs.pop("max_rows", 100000)
        timeout = kwargs.pop("timeout_seconds", DEFAULT_SPARKREMOTE_TIMEOUT_SECONDS)
        pdf = await asyncio.to_thread(
            self._executor.run_sql, query, max_rows=max_rows, timeout=timeout
        )
        return nw.from_native(pdf)

    def close(self):
        """Clean up the remote execution context."""
        self._executor.close()
