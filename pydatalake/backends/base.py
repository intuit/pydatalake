from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, ClassVar, Literal

import narwhals as nw

if TYPE_CHECKING:
    import pandas as pd

SqlDialect = Literal["spark", "trino", "duckdb", "bigquery"]
BackendStr = Literal["sparkremote", "sqlwarehouse", "athena", "duckdb", "bigquery"]

NarwhalsFrame = nw.DataFrame | nw.LazyFrame

if TYPE_CHECKING:
    AnyDataFrame = NarwhalsFrame | pd.DataFrame
else:
    AnyDataFrame = NarwhalsFrame

_logger = logging.getLogger(__name__)


class Backend(ABC):
    """Abstract base class for query execution backends."""

    name: str
    target_dialect: SqlDialect

    #: When ``True``, the default :meth:`columns` implementation fetches
    #: schema via ``DESCRIBE TABLE``. Spark-dialect backends opt in.
    _columns_use_describe: ClassVar[bool] = False

    @abstractmethod
    def execute(self, query: str, **kwargs) -> NarwhalsFrame:
        """Execute a SQL query and return a narwhals DataFrame or LazyFrame."""

    @abstractmethod
    async def execute_async(self, query: str, **kwargs) -> NarwhalsFrame:
        """Execute a SQL query asynchronously and return a narwhals DataFrame or LazyFrame."""

    def authenticate(self) -> None:  # noqa: B027 - optional hook, not abstract
        """Authenticate with the backend. No-op by default."""

    def columns(self, table: str) -> list[tuple[str, str]]:
        """Return ``(column_name, data_type)`` pairs for *table*.

        Spark-dialect backends (which set :attr:`_columns_use_describe`)
        share a ``DESCRIBE TABLE`` implementation; other backends override.
        """
        if self._columns_use_describe:
            return self._columns_from_describe(table)
        raise NotImplementedError(f"{type(self).__name__} does not implement columns()")

    def partition_columns(self, table: str) -> list[str]:
        """Return partition column names for *table*.

        Spark-dialect backends (which set :attr:`_columns_use_describe`)
        share a ``DESCRIBE TABLE`` implementation; other backends override.
        """
        if self._columns_use_describe:
            return self._partition_columns_from_describe(table)
        raise NotImplementedError(f"{type(self).__name__} does not implement partition_columns()")

    def list_databases(self) -> list[str]:
        """Return available database/schema names (datasets for BigQuery)."""
        raise NotImplementedError(f"{type(self).__name__} does not implement list_databases()")

    def list_tables(self, database: str) -> list[str]:
        """Return table names within *database*."""
        raise NotImplementedError(f"{type(self).__name__} does not implement list_tables()")

    def _columns_from_describe(self, table: str) -> list[tuple[str, str]]:
        """Shared implementation for Spark-dialect backends using DESCRIBE TABLE.

        Filters out partition-info separator rows (``# col_name``,
        ``# Partition Information``) that Spark appends to DESCRIBE output.
        """
        df = self._describe_table_as_pandas(table)
        # Drop separator / partition-info rows added by Spark
        mask = ~df["col_name"].str.startswith("#")
        df = df[mask]
        # Drop duplicate partition columns that appear after the separator
        df = df.drop_duplicates(subset=["col_name"], keep="first")
        return list(zip(df["col_name"], df["data_type"], strict=True))

    def _partition_columns_from_describe(self, table: str) -> list[str]:
        """Shared partition metadata parsing from Spark ``DESCRIBE TABLE`` output."""
        df = self._describe_table_as_pandas(table)
        col_name = df["col_name"].fillna("").astype(str).str.strip()
        marker = "# Partition Information"
        marker_rows = col_name[col_name == marker]
        if marker_rows.empty:
            return []

        partition_cols: list[str] = []
        start_idx = marker_rows.index[0] + 1
        for name in col_name.loc[start_idx:]:
            if not name or name.startswith("#"):
                continue
            partition_cols.append(name)
        return partition_cols

    def _describe_table_as_pandas(self, table: str) -> pd.DataFrame:
        """Execute ``DESCRIBE TABLE`` for *table* and return a pandas DataFrame."""
        from sqlglot import exp

        from pydatalake.core._dataframe import to_pandas

        safe_table = exp.to_table(table).sql(dialect="spark")
        result = self.execute(f"DESCRIBE TABLE {safe_table}")
        return to_pandas(result)

    def write(self, df: AnyDataFrame, table_name: str, **kwargs) -> None:
        """Write a DataFrame to a table.

        No-op passthrough for non-Spark backends. Override in SparkBackend.
        """
        _logger.warning(
            "%s.write() called — no data written (passthrough).",
            type(self).__name__,
        )

    def read_parquet(
        self,
        s3_uri: str,
        *,
        columns: list[str] | None = None,
        where: str | None = None,
        limit: int | None = 10000,
    ) -> NarwhalsFrame:
        """Read parquet file(s) directly from S3 (no catalog entry required).

        Only the ``duckdb`` backend implements this — Athena, SQL warehouse,
        and Spark-remote all require a Hive/Glue catalog entry.
        """
        raise NotImplementedError(
            f"{self.name!r} backend cannot read raw S3 parquet by URI. "
            "Use DataFetcher(backend='duckdb') or pydatalake.read_parquet()."
        )
