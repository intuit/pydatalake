from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import narwhals as nw

from pydatalake.backends.base import AnyDataFrame, Backend

if TYPE_CHECKING:
    from pyspark.sql import DataFrame as SparkDataFrame

_logger = logging.getLogger(__name__)


def _to_spark_df(df: AnyDataFrame, spark) -> SparkDataFrame:
    """Convert any supported DataFrame type to a PySpark DataFrame."""
    import pandas as pd

    if type(df).__module__.startswith("pyspark"):
        return df  # type: ignore[return-value]

    if isinstance(df, (nw.LazyFrame, nw.DataFrame)):
        native = nw.to_native(df)
        if type(native).__module__.startswith("pyspark"):
            return native
        if isinstance(native, pd.DataFrame):
            return spark.createDataFrame(native)

    if isinstance(df, pd.DataFrame):
        return spark.createDataFrame(df)

    raise TypeError(
        f"Unsupported DataFrame type: {type(df)}. "
        "Expected PySpark DataFrame, narwhals DataFrame/LazyFrame, or pandas DataFrame."
    )


class SparkBackend(Backend):
    """Backend for executing queries via Spark SQL in Databricks."""

    name = "spark"
    target_dialect = "spark"
    _columns_use_describe = True

    def __init__(self, database: str | None = None):
        self.database = database

        try:
            from pyspark.sql import SparkSession
        except ImportError:
            raise ImportError(
                "pyspark is required for SparkBackend. "
                "This backend is intended for use in Databricks environments."
            ) from None

        self._spark = SparkSession.builder.enableHiveSupport().getOrCreate()
        if database is not None:
            self._spark.catalog.setCurrentDatabase(database)

    def execute(self, query: str, **kwargs) -> nw.LazyFrame:
        _logger.info("Executing query: %s", query)
        spark_df = self._spark.sql(query)
        return nw.from_native(spark_df)

    async def execute_async(self, query: str, **kwargs) -> nw.LazyFrame:
        # Spark is already distributed; no need for thread pool
        return self.execute(query, **kwargs)

    def write(
        self,
        df: AnyDataFrame,
        table_name: str,
        *,
        mode: str = "overwrite",
        location: str | None = None,
        partition_by: list[str] | None = None,
        drop_partition: dict[str, str] | None = None,
        **kwargs,
    ) -> None:
        """Write a DataFrame to a Hive/Delta table.

        Parameters
        ----------
        df : DataFrame
            PySpark DataFrame, narwhals DataFrame/LazyFrame, or pandas DataFrame.
        table_name : str
            Fully-qualified table name (e.g. ``"schema.table"``).
        mode : str, default "overwrite"
            Spark write mode: ``overwrite``, ``append``, ``error``, ``ignore``.
        location : str, optional
            S3/DBFS path. When set, the table is written as an external table.
        partition_by : list[str], optional
            Partition column names.
        drop_partition : dict[str, str], optional
            Partition to drop before writing, e.g. ``{"partition_date": "2024-01-01"}``.
        """
        spark_df = _to_spark_df(df, self._spark)

        if drop_partition:
            self._drop_partition(table_name, drop_partition)

        writer = (
            spark_df.write.format("parquet")
            .mode(mode)
            .option("spark.sql.parquet.compression.codec", "snappy")
        )

        if partition_by:
            writer = writer.partitionBy(*partition_by)

        if location:
            writer = writer.option("path", location)

        _logger.info("Writing to table %s (mode=%s)", table_name, mode)
        writer.saveAsTable(table_name)
        self._spark.sql(f"REFRESH TABLE {table_name}")
        _logger.info("Write complete: %s", table_name)

    def _drop_partition(self, table_name: str, partition: dict[str, str]) -> None:
        """Drop a partition before writing (best-effort on first write)."""
        predicates = ", ".join(f"{col}='{val}'" for col, val in partition.items())
        query = f"ALTER TABLE {table_name} DROP IF EXISTS PARTITION ({predicates})"
        try:
            self._spark.sql(query)
        except Exception as exc:
            msg = str(exc)
            if "TABLE_OR_VIEW_NOT_FOUND" in msg or "Table not found" in msg:
                _logger.warning(
                    "Table %s not found when dropping partition — skipping (first write?).",
                    table_name,
                )
            else:
                raise
