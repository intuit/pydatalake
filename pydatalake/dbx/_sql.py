"""Execute SQL on a remote Databricks cluster and return pandas DataFrames.

Lean replacement for ``databricks_connector.DatabricksInteractive``,
using only the databricks-sdk Command Execution API.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import threading
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

import pandas as pd

from pydatalake import _site
from pydatalake._lazy import install_extras_hint
from pydatalake.dbx import _config
from pydatalake.dbx._remote_context import _RemoteContext, _SetupCommand

if TYPE_CHECKING:
    from databricks.sdk import WorkspaceClient

_logger = logging.getLogger(__name__)


class DatabricksSQLExecutor(_RemoteContext):
    """Execute SQL on a remote Databricks cluster and return pandas DataFrames.

    Uses the databricks-sdk Command Execution API to run Spark SQL, download
    results as Parquet via base64-encoded sequential chunks, and return a
    pandas DataFrame.
    """

    def __init__(
        self, cluster_id: str | None = None, profile: str | None = None, host: str | None = None
    ):
        try:
            import databricks.sdk  # noqa: F401
        except ImportError:
            raise ImportError(
                "databricks-sdk is required for DatabricksSQLExecutor but is not installed.\n"
                f"{install_extras_hint('dbx', 'local')}"
            ) from None

        # An explicitly-passed cluster_id is honored exactly (no auto-redirect);
        # env/config defaults may still redirect to a running cluster.
        self._cluster_explicit = bool(cluster_id)
        self._cluster_id = (
            cluster_id or os.environ.get("DATABRICKS_CLUSTER_ID") or _config.get("cluster_id")
        )
        self._profile = profile or _config.get("profile")
        self._host = host

        if not self._cluster_id:
            raise ValueError(
                "No cluster_id found. Pass it explicitly, set DATABRICKS_CLUSTER_ID, "
                "or run: pydatalake config -c <cluster-id>"
            )

        self._client: WorkspaceClient | None = None
        self._context_id: str | None = None
        self._session_id = uuid4().hex[:8]
        self._cluster_resolved: bool = False
        self._context_lock = threading.RLock()

    def run_sql(self, sql: str, max_rows: int = 100_000, timeout: int = 600) -> pd.DataFrame:
        """Execute SQL and return results as a pandas DataFrame."""
        query_id = uuid4().hex[:8]
        driver_path = f"/tmp/pydatalake_sql_{self._session_id}_{query_id}.parquet"

        # Encode SQL as base64 to avoid escaping issues and injection risks
        sql_b64 = base64.b64encode(sql.encode()).decode()

        code = (
            f"import base64 as _b64\n"
            f'_sql = _b64.b64decode("{sql_b64}").decode()\n'
            f"{self._query_code(sql, max_rows)}\n"
            f"_nrows = len(_pdf)\n"
            f'_pdf.to_parquet("{driver_path}")\n'
            f'print(f"ROWS:{{_nrows}}")'
        )

        _logger.info("Executing SQL on cluster %s: %s", self._cluster_id, sql[:200])
        for prepare in _site.cluster_query_preparers:
            prepare(sql, self)
        stdout = self._execute(code, timeout=timeout)

        row_match = re.search(r"ROWS:(\d+)", stdout)
        row_count = int(row_match.group(1)) if row_match else 0

        if row_count == 0:
            self._cleanup_driver_file(driver_path)
            return pd.DataFrame()

        local_path = None
        try:
            local_path = self._download_file(driver_path)
            df = pd.read_parquet(local_path)
            _logger.info("Downloaded %d rows from cluster", len(df))
            return df
        finally:
            self._cleanup_driver_file(driver_path)
            if local_path and os.path.exists(local_path):
                os.remove(local_path)

    @staticmethod
    def _query_code(sql: str, max_rows: int) -> str:
        """Return the cluster-side code that turns ``_sql`` into the DataFrame ``_pdf``."""
        for build in _site.cluster_query_builders:
            code = build(sql, max_rows)
            if code is not None:
                return code
        return f"_pdf = spark.sql(_sql).limit({max_rows}).toPandas()"

    def ensure_context_setup(
        self, code: str, language: Literal["python", "scala"] = "python"
    ) -> None:
        """Run *code* once in the current context, and again in every new one.

        Use it for state a query needs in the context, such as a session. An
        error from the command is raised and the command is not registered, so
        the next call tries again.
        """
        command: _SetupCommand = (code, language)
        with self._context_lock:
            self._ensure_context()
            if command in self._context_setup_done:
                return
            self._execute(code, language=language, show_status=False)
            if command not in self._context_setup:
                self._context_setup = (*self._context_setup, command)
            if command not in self._context_setup_done:
                self._context_setup_done = (*self._context_setup_done, command)

    def _download_file(self, driver_path: str) -> str:
        """Download a driver file via the shared chunked-download transport."""
        return self._download_driver_file(driver_path)

    def close(self):
        """Cleanup session temp files, then destroy the execution context."""
        if (
            self._client is not None
            and self._context_id is not None
            and self._cluster_id is not None
        ):
            try:
                cleanup_code = (
                    f"import glob, os\n"
                    f'for f in glob.glob("/tmp/pydatalake_sql_{self._session_id}_*.parquet"):\n'
                    f"    os.remove(f)"
                )
                self._execute(cleanup_code, show_status=False)
            except Exception:  # noqa: BLE001, S110 - remote cleanup is best-effort
                pass

        super().close()
