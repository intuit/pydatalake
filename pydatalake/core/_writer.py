"""Write DataFrames to tables. Spark only; passthrough on all other backends."""

from __future__ import annotations

import logging

from pydatalake.backends.base import AnyDataFrame, Backend
from pydatalake.sql._env import is_databricks

_logger = logging.getLogger(__name__)


class DataWriter:
    """Write DataFrames to Hive/Delta tables via Spark.

    Auto-detects the environment. On Databricks, delegates to ``SparkBackend.write()``
    which writes using parquet+snappy via ``saveAsTable``. On all other backends,
    logs a warning and returns None (passthrough).

    Parameters
    ----------
    schema : str
        Default schema prefix (e.g. ``"analytics"``). Used when ``table_name``
        has no dot.
    backend : Backend, optional
        Explicit backend. If omitted, auto-detected from environment.
    """

    def __init__(self, schema: str, backend: Backend | None = None):
        self.schema = schema

        if backend is not None:
            self._backend = backend
        elif is_databricks():
            from pydatalake.backends.spark import SparkBackend

            self._backend = SparkBackend()
        else:
            from pydatalake.backends.athena import AthenaBackend

            self._backend = AthenaBackend()

    def write(
        self,
        df: AnyDataFrame,
        table_name: str,
        *,
        mode: str = "overwrite",
        location: str | None = None,
        partition_by: list[str] | None = None,
        drop_partition: dict[str, str] | None = None,
    ) -> None:
        """Write a DataFrame to a table.

        Parameters
        ----------
        df : DataFrame
            PySpark DataFrame, narwhals DataFrame/LazyFrame, or pandas DataFrame.
        table_name : str
            Table name. If it contains a dot it is used as-is; otherwise
            ``schema.table_name`` is constructed.
        mode : str, default "overwrite"
            Spark write mode: ``overwrite``, ``append``, ``error``, ``ignore``.
        location : str, optional
            S3/DBFS path. When set, the table is written as an external table.
        partition_by : list[str], optional
            Partition column names.
        drop_partition : dict[str, str], optional
            Partition to drop before writing, e.g. ``{"partition_date": "2024-01-01"}``.
            Only valid when ``partition_by`` is also set.
        """
        if drop_partition and not partition_by:
            raise ValueError("drop_partition requires partition_by to be set.")

        full_table = table_name if "." in table_name else f"{self.schema}.{table_name}"

        self._backend.write(
            df,
            full_table,
            mode=mode,
            location=location,
            partition_by=partition_by,
            drop_partition=drop_partition,
        )
