"""Optional site customization, like Python's ``sitecustomize``.

If a module named ``pydatalake_site`` is installed, it is imported with the
package, and ``pydatalake_site.cli`` is imported with the CLI.
"""

from __future__ import annotations

import importlib

TYPE_CHECKING = False  # avoids importing typing on every ``import pydatalake``
if TYPE_CHECKING:
    from collections.abc import Callable

    from pydatalake.backends.base import SqlDialect
    from pydatalake.backends.duckdb import DuckDBBackend
    from pydatalake.core._fetcher import DataFetcher
    from pydatalake.dbx._cluster import ClusterInfo
    from pydatalake.dbx._sql import DatabricksSQLExecutor

SITE_MODULE = "pydatalake_site"

# Extra checks run on every query before execution, after the built-in ones.
# Each is called as ``check(query, dialect, fetcher)`` and raises
# ``QueryRefusedError`` to refuse the query. ``dialect`` is the one the query is
# written in; ``fetcher`` is ``None`` for SQL that does not go through a DataFetcher.
query_validators: list[Callable[[str, SqlDialect, DataFetcher | None], None]] = []

# Extra ``DataFetcher`` keyword options and their defaults. The values end up in
# ``fetcher.site_options``, where a query validator can read them.
fetcher_options: dict[str, object] = {}

# Warning categories the CLI prints. It silences every other warning.
surfaced_warnings: list[type[Warning]] = []

# Called as ``hook(table, backend)`` before the DuckDB backend runs a query that
# reads a catalog table's files straight from S3. ``table`` is ``"database.table"``.
direct_read_hooks: list[Callable[[str, DuckDBBackend], None]] = []

# Builders for the code that runs a query on a Databricks cluster. Each is called
# as ``build(sql, max_rows)`` and returns Python source that turns the cluster-side
# variable ``_sql`` into a pandas DataFrame named ``_pdf`` of at most ``max_rows``
# rows, or ``None`` to pass. The first non-``None`` result is used.
cluster_query_builders: list[Callable[[str, int], str | None]] = []

# Called as ``prepare(sql, executor)`` before a query is sent to a Databricks
# cluster, for example to call ``executor.ensure_context_setup(...)``.
cluster_query_preparers: list[Callable[[str, DatabricksSQLExecutor], None]] = []

# Extra columns for the cluster table in ``pydatalake login``: header -> function
# returning the cell text (Rich markup) for a cluster. Shown after the built-in columns.
cluster_columns: dict[str, Callable[[ClusterInfo], str]] = {}

# Ranks Databricks clusters: lower is preferred, and a cluster is never swapped
# for one with a higher rank. ``None`` ranks all clusters equally.
cluster_rank: Callable[[ClusterInfo], int] | None = None


def validate_query(query: str, dialect: SqlDialect, fetcher: DataFetcher | None = None) -> None:
    """Run the registered query validators."""
    for check in query_validators:
        check(query, dialect, fetcher)


def load(submodule: str | None = None) -> bool:
    """Import the site module or one of its submodules. Return whether it is installed."""
    name = f"{SITE_MODULE}.{submodule}" if submodule else SITE_MODULE
    try:
        importlib.import_module(name)
    except ModuleNotFoundError as exc:
        # Errors inside an installed site module must not pass silently.
        if exc.name in (SITE_MODULE, name):
            return False
        raise
    return True
