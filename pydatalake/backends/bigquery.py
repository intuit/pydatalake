"""Backend for executing queries against Google BigQuery.

Uses the native ``google-cloud-bigquery`` client (an optional dependency in
the ``[bigquery]`` extra, lazy-imported) and returns Arrow results wrapped as
narwhals frames.  Two-part ``dataset.table`` references are qualified with the
configured default project; fully-qualified ``project.dataset.table`` names are
passed through unchanged.

Authentication relies on Application Default Credentials (ADC).  The client
only *consumes* existing credentials — it never triggers the interactive
browser OAuth flow.  Run ``pdl login -c bigquery`` to set those up.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
from typing import NoReturn

import narwhals as nw
import sqlglot
from sqlglot import exp

from pydatalake._constants import DEFAULT_BIGQUERY_LOCATION, DEFAULT_BIGQUERY_PROJECT
from pydatalake._lazy import install_extras_hint, lazy_import
from pydatalake.backends.base import Backend
from pydatalake.exceptions import AuthenticationError

bigquery = lazy_import("google.cloud.bigquery")

_logger = logging.getLogger(__name__)

# Error-string fragments that indicate missing/expired ADC or denied access.
_AUTH_ERROR_FRAGMENTS = (
    "default credentials",
    "could not automatically determine credentials",
    "reauthentication",
    "invalid_grant",
    "403",
    "permission denied",
    "permission_denied",
    "does not have",
)


class BigQueryBackend(Backend):
    """Backend that queries Google BigQuery via the native client.

    Parameters
    ----------
    project : str
        Default GCP project used to qualify two-part ``dataset.table`` names
        and to bill/run the query.
    location : str or None
        BigQuery dataset location (e.g. ``"US"``).  ``None`` lets the client
        infer it.
    """

    name = "bigquery"
    target_dialect = "bigquery"

    def __init__(
        self,
        project: str = DEFAULT_BIGQUERY_PROJECT,
        location: str | None = DEFAULT_BIGQUERY_LOCATION,
    ):
        try:
            bigquery.Client  # noqa: B018 — trigger lazy import to verify availability
        except ImportError as exc:
            raise ImportError(
                "google-cloud-bigquery is required for the BigQuery backend "
                "but is not installed.\n"
                f"{install_extras_hint('bigquery')}"
            ) from exc

        self._project = project
        self._location = location
        self._client = None
        _logger.info("BigQueryBackend config: project=%s, location=%s", project, location)

    def _get_client(self):
        """Lazily construct the BigQuery client (consumes ADC)."""
        if self._client is None:
            bq = importlib.import_module("google.cloud.bigquery")
            self._client = bq.Client(project=self._project, location=self._location)
        return self._client

    def _qualify_project(self, query: str) -> str:
        """Prepend the default project to two-part ``dataset.table`` refs.

        Fully-qualified ``project.dataset.table`` references and CTE names are
        left untouched.  Malformed SQL raises ``sqlglot.errors.ParseError``
        immediately (fail-fast) rather than silently passing through.
        """
        parsed = sqlglot.parse_one(query, dialect="bigquery")
        cte_names = {cte.alias for cte in parsed.find_all(exp.CTE) if cte.alias}

        for table in parsed.find_all(exp.Table):
            # table.catalog = project, table.db = dataset, table.name = table
            if table.catalog:
                continue  # already fully qualified
            if not table.db:
                # bare table (or CTE reference) — don't qualify
                continue
            if table.db in cte_names or table.name in cte_names:
                continue
            table.set("catalog", exp.to_identifier(self._project))

        return parsed.sql(dialect="bigquery")

    def _is_auth_error(self, exc: Exception) -> bool:
        msg = str(exc).lower()
        return any(frag in msg for frag in _AUTH_ERROR_FRAGMENTS)

    def execute(self, query: str, **kwargs) -> nw.DataFrame:
        qualified = self._qualify_project(query)
        _logger.info("Executing query: %s", qualified)
        try:
            client = self._get_client()
            arrow_table = client.query(qualified).result().to_arrow()
        except Exception as exc:
            self._raise_translated_error(exc)
        return nw.from_native(arrow_table)

    async def execute_async(self, query: str, **kwargs) -> nw.DataFrame:
        return await asyncio.to_thread(self.execute, query, **kwargs)

    def authenticate(self, timeout: float | None = None) -> None:
        """Verify ADC are usable by issuing a trivial query.

        Parameters
        ----------
        timeout : float or None, optional
            Per-request timeout and retry deadline in seconds. ``None`` keeps the
            client defaults.
        """
        # Omit the kwargs: an explicit ``timeout=None`` waits forever instead of
        # using the client defaults.
        bounds = {}
        if timeout is not None:
            retry = importlib.import_module("google.cloud.bigquery").retry
            bounds = {
                "timeout": timeout,
                "retry": retry.DEFAULT_RETRY.with_deadline(timeout),
                "job_retry": retry.DEFAULT_JOB_RETRY.with_deadline(timeout),
            }
        try:
            job = self._get_client().query("SELECT 1", **bounds)
            job.result(**bounds)
            _logger.info("BigQuery authentication successful (project=%s)", self._project)
        except Exception as exc:
            raise AuthenticationError(
                "BigQuery authentication failed. Run 'pdl login -c bigquery'."
            ) from exc

    def _parse_table(self, table: str) -> tuple[str, str, str]:
        """Parse ``table`` into ``(project, dataset, name)``.

        Accepts two-part ``dataset.table`` (project defaults to the configured
        project) or three-part ``project.dataset.table``.
        """
        parsed = exp.to_table(table)
        name = parsed.name
        dataset = parsed.db
        project = parsed.catalog or self._project
        if not dataset:
            raise ValueError(
                f"Table must be qualified as dataset.table (got {table!r}). "
                "Example: my_dataset.my_table"
            )
        return project, dataset, name

    def columns(self, table: str) -> list[tuple[str, str]]:
        """Return ``(column_name, data_type)`` pairs from the table schema."""
        project, dataset, name = self._parse_table(table)
        ref = f"{project}.{dataset}.{name}"
        tbl = self._get_client().get_table(ref)
        return [(f.name, f.field_type) for f in tbl.schema]

    def partition_columns(self, table: str) -> list[str]:
        """Return partition column names (time- or range-partitioning)."""
        project, dataset, name = self._parse_table(table)
        ref = f"{project}.{dataset}.{name}"
        tbl = self._get_client().get_table(ref)
        if getattr(tbl, "time_partitioning", None) and tbl.time_partitioning.field:
            return [tbl.time_partitioning.field]
        if getattr(tbl, "range_partitioning", None) and tbl.range_partitioning.field:
            return [tbl.range_partitioning.field]
        return []

    def list_databases(self) -> list[str]:
        """Return BigQuery dataset IDs in the configured project.

        Raises
        ------
        AuthenticationError
            If ADC are missing/expired or access to the project is denied.
        """
        try:
            client = self._get_client()
            return sorted(ds.dataset_id for ds in client.list_datasets(project=self._project))
        except Exception as exc:
            self._raise_translated_error(exc)

    def list_tables(self, database: str) -> list[str]:
        """Return table names within *database* (a BigQuery dataset).

        Raises
        ------
        AuthenticationError
            If ADC are missing/expired or access to the dataset is denied.
        """
        try:
            client = self._get_client()
            return sorted(t.table_id for t in client.list_tables(f"{self._project}.{database}"))
        except Exception as exc:
            self._raise_translated_error(exc)

    def _raise_translated_error(self, exc: Exception) -> NoReturn:
        """Re-raise *exc*, translating auth/permission failures to ``AuthenticationError``."""
        if self._is_auth_error(exc):
            raise AuthenticationError(
                "BigQuery authentication/access failed. Run 'pdl login -c bigquery' to "
                "authenticate (gcloud + application-default login), or verify you have "
                f"access to project '{self._project}'."
            ) from exc
        raise exc
