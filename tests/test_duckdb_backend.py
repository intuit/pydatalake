"""Tests for the DuckDBBackend."""

from __future__ import annotations

import logging
import sys
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import narwhals as nw
import pyarrow as pa
import pytest
from botocore.exceptions import ClientError

import pydatalake.core._fetcher as _fetcher_mod
from pydatalake import _site
from pydatalake.backends.base import Backend
from pydatalake.core._fetcher import DataFetcher
from pydatalake.exceptions import DirectS3AccessDeniedError

if TYPE_CHECKING:
    from pydatalake.backends.duckdb import DuckDBBackend

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _glue_table_response(
    location: str,
    storage_format: str = "parquet",
    partition_keys: list[str] | None = None,
) -> dict:
    """Build a realistic Glue ``get_table()`` response."""
    params = {}
    input_fmt = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
    if storage_format == "delta":
        params["spark.sql.sources.provider"] = "delta"
        input_fmt = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
    elif storage_format == "iceberg":
        params["table_type"] = "ICEBERG"

    columns = [
        {"Name": "col1", "Type": "string"},
        {"Name": "col2", "Type": "bigint"},
    ]
    pk_defs = [{"Name": k, "Type": "string"} for k in (partition_keys or [])]

    return {
        "Table": {
            "StorageDescriptor": {
                "Location": location,
                "InputFormat": input_fmt,
                "Columns": columns,
            },
            "Parameters": params,
            "PartitionKeys": pk_defs,
        }
    }


def _glue_partitions_response(
    base_location: str,
    partition_key: str,
    values: list[str],
) -> dict:
    """Build a Glue ``get_partitions()`` response."""
    partitions = []
    for val in values:
        partitions.append(
            {
                "Values": [val],
                "StorageDescriptor": {
                    "Location": f"{base_location}/{partition_key}={val}",
                },
            }
        )
    return {"Partitions": partitions}


def _s3_list_response(files: list[str]) -> dict:
    """Build an S3 ``list_objects_v2()`` response."""
    return {
        "Contents": [{"Key": f, "Size": 1024} for f in files],
    }


def _make_backend(**kwargs):
    """Create a DuckDBBackend with mocked boto3 session."""
    from pydatalake.backends.duckdb import DuckDBBackend

    with patch("boto3.Session"):
        backend = DuckDBBackend(**kwargs)
    return backend


# ---------------------------------------------------------------------------
# Test classes
# ---------------------------------------------------------------------------


class TestDuckDBBackendContract:
    """Basic Backend contract tests."""

    def test_name(self):
        backend = _make_backend()
        assert backend.name == "duckdb"

    def test_target_dialect(self):
        backend = _make_backend()
        assert backend.target_dialect == "duckdb"

    def test_is_backend_subclass(self):
        backend = _make_backend()
        assert isinstance(backend, Backend)

    def test_import_error_when_duckdb_missing(self):
        with patch.dict(sys.modules, {"duckdb": None}):
            # Need to reload the module to trigger the ImportError
            with pytest.raises(ImportError, match="duckdb") as exc_info:
                # Import from scratch
                import importlib

                import pydatalake.backends.duckdb as mod

                importlib.reload(mod)
                mod.DuckDBBackend()
        msg = str(exc_info.value)
        assert "[duckdb]" in msg
        assert "[local]" in msg

    def test_execute_returns_narwhals(self):
        backend = _make_backend()
        arrow_table = pa.table({"col1": [1, 2], "col2": ["a", "b"]})

        mock_conn = MagicMock()
        mock_conn.execute.return_value.to_arrow_table.return_value = arrow_table
        backend._conn = mock_conn

        with patch.object(backend, "_rewrite_lake_tables", return_value=("SELECT 1", [])):
            result = backend.execute("SELECT * FROM schema.table")

        assert isinstance(result, nw.DataFrame)
        assert result.shape == (2, 2)

    @pytest.mark.asyncio
    async def test_execute_async_delegates_to_sync(self):
        backend = _make_backend()
        arrow_table = pa.table({"x": [1]})

        mock_conn = MagicMock()
        mock_conn.execute.return_value.to_arrow_table.return_value = arrow_table
        backend._conn = mock_conn

        with patch.object(backend, "_rewrite_lake_tables", return_value=("SELECT 1", [])):
            result = await backend.execute_async("SELECT * FROM schema.table")

        assert isinstance(result, nw.DataFrame)


class TestGlueResolution:
    """Tests for Glue catalog table resolution."""

    def test_resolve_parquet_partitioned(self):

        backend = _make_backend()
        glue_resp = _glue_table_response(
            location="s3://bucket/hive/db.db/table",
            storage_format="parquet",
            partition_keys=["tax_year"],
        )
        mock_glue = MagicMock()
        mock_glue.get_table.return_value = glue_resp
        backend._session = MagicMock()
        backend._session.client.return_value = mock_glue

        meta = backend._resolve_table_meta("db", "table")

        assert meta.location == "s3://bucket/hive/db.db/table"
        assert meta.storage_format == "parquet"
        assert meta.partition_keys == ["tax_year"]

    def test_resolve_delta_table(self):
        backend = _make_backend()
        glue_resp = _glue_table_response(
            location="s3://bucket/delta/path/",
            storage_format="delta",
        )
        mock_glue = MagicMock()
        mock_glue.get_table.return_value = glue_resp
        backend._session = MagicMock()
        backend._session.client.return_value = mock_glue

        meta = backend._resolve_table_meta("db", "delta_table")

        assert meta.storage_format == "delta"
        assert meta.partition_keys == []

    def test_caching(self):
        backend = _make_backend()
        glue_resp = _glue_table_response(
            location="s3://bucket/path",
            partition_keys=["year"],
        )
        mock_glue = MagicMock()
        mock_glue.get_table.return_value = glue_resp
        backend._session = MagicMock()
        backend._session.client.return_value = mock_glue

        backend._resolve_table_meta("db", "tbl")
        backend._resolve_table_meta("db", "tbl")

        # Glue should only be called once
        mock_glue.get_table.assert_called_once()


class TestSQLRewriting:
    """Tests for SQL rewriting (table name → read_parquet/delta_scan)."""

    def _setup_backend(self, meta_map: dict):
        """Create a backend with mocked table resolution."""
        from pydatalake.backends.duckdb import _TableMeta

        backend = _make_backend()
        for key, meta_kwargs in meta_map.items():
            backend._table_meta_cache[key] = _TableMeta(**meta_kwargs)

        # Mock file resolution for parquet tables
        backend._resolve_files_for_table = MagicMock(
            return_value=["s3://bucket/file1.parquet", "s3://bucket/file2.parquet"]
        )
        return backend

    def test_simple_select_parquet(self):
        backend = self._setup_backend(
            {
                "mydb.mytable": {
                    "location": "s3://bucket/path",
                    "storage_format": "parquet",
                    "partition_keys": ["year"],
                }
            }
        )

        result = backend._rewrite_sql("SELECT * FROM mydb.mytable")

        assert "read_parquet" in result.lower()
        assert "s3://bucket/file1.parquet" in result
        assert "union_by_name" in result.lower()

    def test_delta_scan(self):
        backend = self._setup_backend(
            {
                "mydb.delta_tbl": {
                    "location": "s3://bucket/delta/path",
                    "storage_format": "delta",
                    "partition_keys": [],
                }
            }
        )

        result = backend._rewrite_sql("SELECT * FROM mydb.delta_tbl")

        assert "delta_scan" in result.lower()
        assert "s3://bucket/delta/path" in result

    def test_alias_preserved(self):
        backend = self._setup_backend(
            {
                "mydb.tbl": {
                    "location": "s3://bucket/delta",
                    "storage_format": "delta",
                    "partition_keys": [],
                }
            }
        )

        result = backend._rewrite_sql("SELECT t.col1 FROM mydb.tbl AS t WHERE t.col1 > 5")

        assert "AS t" in result or "as t" in result.lower()

    def test_where_and_limit_preserved(self):
        backend = self._setup_backend(
            {
                "db.tbl": {
                    "location": "s3://bucket/path",
                    "storage_format": "parquet",
                    "partition_keys": ["year"],
                }
            }
        )

        result = backend._rewrite_sql(
            "SELECT col1 FROM db.tbl WHERE year = '2025' AND col1 = 'x' LIMIT 20"
        )

        assert "col1 = 'x'" in result or "col1 = 'x'" in result
        assert "LIMIT 20" in result or "limit 20" in result.lower()

    def test_where_without_partition_filter_raises(self):
        backend = self._setup_backend(
            {
                "db.tbl": {
                    "location": "s3://bucket/path",
                    "storage_format": "parquet",
                    "partition_keys": ["partition_date"],
                }
            }
        )

        with pytest.raises(ValueError, match="requires a partition filter"):
            backend._rewrite_sql("SELECT * FROM db.tbl WHERE status = 'active' LIMIT 20")

    def test_unpartitioned_parquet_raises(self):
        backend = self._setup_backend(
            {
                "db.unpart": {
                    "location": "s3://bucket/path",
                    "storage_format": "parquet",
                    "partition_keys": [],
                }
            }
        )

        with pytest.raises(NotImplementedError, match="unpartitioned parquet"):
            backend._rewrite_sql("SELECT * FROM db.unpart")

    def test_cte_not_rewritten(self):
        """CTE table references should not be rewritten."""
        backend = self._setup_backend({})

        result = backend._rewrite_sql("WITH cte_name AS (SELECT 1 AS x) SELECT * FROM cte_name")
        assert "cte_name" in result

    def test_unqualified_table_uses_default_database(self):
        """Unqualified table refs should use the backend's default database."""
        backend = self._setup_backend(
            {
                "analytics.my_table": {
                    "location": "s3://bucket/delta/path",
                    "storage_format": "delta",
                    "partition_keys": [],
                }
            }
        )
        backend._database = "analytics"

        result = backend._rewrite_sql("SELECT * FROM my_table")

        assert "delta_scan" in result.lower()

    def test_partition_filter_passed_to_resolver(self):
        """When WHERE has a partition filter, _resolve_files_for_table gets the filter."""
        backend = self._setup_backend(
            {
                "db.tbl": {
                    "location": "s3://bucket/path",
                    "storage_format": "parquet",
                    "partition_keys": ["partition_date"],
                }
            }
        )

        backend._rewrite_sql("SELECT * FROM db.tbl WHERE partition_date = '2025-02-20' LIMIT 10")

        # Verify the mock was called with partition_filters
        call_kwargs = backend._resolve_files_for_table.call_args[1]
        assert call_kwargs["partition_filters"] == {"partition_date": "2025-02-20"}

    def test_no_partition_filter_passes_none(self):
        """When WHERE has no partition filter, _resolve_files_for_table gets None."""
        backend = self._setup_backend(
            {
                "db.tbl": {
                    "location": "s3://bucket/path",
                    "storage_format": "parquet",
                    "partition_keys": ["partition_date"],
                }
            }
        )

        backend._rewrite_sql("SELECT * FROM db.tbl LIMIT 10")

        call_kwargs = backend._resolve_files_for_table.call_args[1]
        assert call_kwargs["partition_filters"] is None

    def test_join_both_tables_resolved(self):
        backend = self._setup_backend(
            {
                "db.table_a": {
                    "location": "s3://bucket/a",
                    "storage_format": "delta",
                    "partition_keys": [],
                },
                "db.table_b": {
                    "location": "s3://bucket/b",
                    "storage_format": "parquet",
                    "partition_keys": ["year"],
                },
            }
        )

        result = backend._rewrite_sql(
            "SELECT a.col1, b.col2 FROM db.table_a a JOIN db.table_b b ON a.id = b.id"
        )

        assert "delta_scan" in result.lower()
        assert "read_parquet" in result.lower()

    def test_cte_partition_filter_extracted(self) -> None:
        """Partition filter inside a CTE body should be found and passed to resolver."""
        backend = self._setup_backend(
            {
                "db.tbl": {
                    "location": "s3://bucket/path",
                    "storage_format": "parquet",
                    "partition_keys": ["partition_date"],
                }
            }
        )

        backend._rewrite_sql(
            "WITH subset AS ("
            "  SELECT * FROM db.tbl WHERE partition_date = '2025-03-01'"
            ") "
            "SELECT * FROM subset LIMIT 10"
        )

        call_kwargs = backend._resolve_files_for_table.call_args[1]
        assert call_kwargs["partition_filters"] == {"partition_date": "2025-03-01"}

    def test_cte_outer_where_partition_filter_extracted(self) -> None:
        """Partition filter in the outer SELECT (over a CTE) should be found."""
        backend = self._setup_backend(
            {
                "db.tbl": {
                    "location": "s3://bucket/path",
                    "storage_format": "parquet",
                    "partition_keys": ["partition_date"],
                }
            }
        )

        backend._rewrite_sql(
            "WITH subset AS ("
            "  SELECT * FROM db.tbl"
            ") "
            "SELECT * FROM subset WHERE partition_date = '2025-03-01' LIMIT 10"
        )

        call_kwargs = backend._resolve_files_for_table.call_args[1]
        assert call_kwargs["partition_filters"] == {"partition_date": "2025-03-01"}


class TestComplexQueries:
    """Tests for complex SQL patterns: cross-schema joins, subqueries, CTEs, aggregations.

    Uses realistic table names modeled after
    ``analytics.daily_features`` and
    ``analytics.events``.
    """

    def _setup_backend(self, meta_map: dict) -> DuckDBBackend:
        from pydatalake.backends.duckdb import _TableMeta

        backend = _make_backend()
        for key, meta_kwargs in meta_map.items():
            backend._table_meta_cache[key] = _TableMeta(**meta_kwargs)
        backend._resolve_files_for_table = MagicMock(
            return_value=["s3://bucket/file1.parquet", "s3://bucket/file2.parquet"]
        )
        return backend

    _CROSS_SCHEMA_META = {
        "analytics.daily_features": {
            "location": "s3://my-lake/hive/analytics.db/daily_features",
            "storage_format": "parquet",
            "partition_keys": ["partition_date"],
        },
        "analytics.events": {
            "location": "s3://my-lake/delta/analytics.db/events",
            "storage_format": "delta",
            "partition_keys": [],
        },
    }

    # ------------------------------------------------------------------
    # Cross-schema joins
    # ------------------------------------------------------------------

    def test_cross_schema_join_resolves_both(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        result = backend._rewrite_sql(
            "SELECT f.col1, p.col2 "
            "FROM analytics.daily_features f "
            "JOIN analytics.events p ON f.col1 = p.col1 "
            "WHERE f.partition_date = '2025-04-01' "
            "LIMIT 100"
        )

        assert "read_parquet" in result.lower()
        assert "delta_scan" in result.lower()
        assert "LIMIT 100" in result or "limit 100" in result.lower()

    def test_cross_schema_join_partition_filter_forwarded(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        backend._rewrite_sql(
            "SELECT * "
            "FROM analytics.daily_features f "
            "JOIN analytics.events p ON f.col1 = p.col1 "
            "WHERE f.partition_date = '2025-04-01'"
        )

        call_kwargs = backend._resolve_files_for_table.call_args[1]
        assert call_kwargs["partition_filters"] == {"partition_date": "2025-04-01"}

    def test_left_join_preserves_join_type(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        result = backend._rewrite_sql(
            "SELECT f.col1, p.col2 "
            "FROM analytics.daily_features f "
            "LEFT JOIN analytics.events p ON f.col1 = p.col1 "
            "WHERE f.partition_date = '2025-04-01'"
        )

        assert "LEFT" in result.upper() or "left" in result.lower()
        assert "read_parquet" in result.lower()
        assert "delta_scan" in result.lower()

    # ------------------------------------------------------------------
    # Three-way join
    # ------------------------------------------------------------------

    def test_three_way_join(self) -> None:
        meta = {
            **self._CROSS_SCHEMA_META,
            "analytics.dim_customer": {
                "location": "s3://my-lake/delta/analytics.db/dim_customer",
                "storage_format": "delta",
                "partition_keys": [],
            },
        }
        backend = self._setup_backend(meta)

        result = backend._rewrite_sql(
            "SELECT f.col1, p.col2, c.col1 AS customer_col "
            "FROM analytics.daily_features f "
            "JOIN analytics.events p ON f.col1 = p.col1 "
            "JOIN analytics.dim_customer c ON f.col1 = c.col1 "
            "WHERE f.partition_date = '2025-04-01' "
            "LIMIT 500"
        )

        assert result.lower().count("delta_scan") == 2
        assert "read_parquet" in result.lower()

    # ------------------------------------------------------------------
    # Subqueries
    # ------------------------------------------------------------------

    def test_subquery_in_from_clause(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        result = backend._rewrite_sql(
            "SELECT sub.col1, p.col2 "
            "FROM ("
            "  SELECT col1 FROM analytics.daily_features "
            "  WHERE partition_date = '2025-04-01'"
            ") sub "
            "JOIN analytics.events p ON sub.col1 = p.col1"
        )

        assert "read_parquet" in result.lower()
        assert "delta_scan" in result.lower()

    def test_correlated_subquery_in_where(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        result = backend._rewrite_sql(
            "SELECT f.col1, f.col2 "
            "FROM analytics.daily_features f "
            "WHERE f.partition_date = '2025-04-01' "
            "AND f.col1 IN ("
            "  SELECT p.col1 FROM analytics.events p"
            ")"
        )

        assert "read_parquet" in result.lower()
        assert "delta_scan" in result.lower()

    # ------------------------------------------------------------------
    # CTEs with joins
    # ------------------------------------------------------------------

    def test_cte_then_join(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        result = backend._rewrite_sql(
            "WITH features AS ("
            "  SELECT col1, col2 "
            "  FROM analytics.daily_features "
            "  WHERE partition_date = '2025-04-01'"
            ") "
            "SELECT features.col1, p.col2 "
            "FROM features "
            "JOIN analytics.events p ON features.col1 = p.col1"
        )

        assert "read_parquet" in result.lower()
        assert "delta_scan" in result.lower()
        # CTE name should not be rewritten to a table function
        assert "features" in result.lower()

    def test_multiple_ctes_with_join(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        result = backend._rewrite_sql(
            "WITH cte_feat AS ("
            "  SELECT col1 FROM analytics.daily_features "
            "  WHERE partition_date = '2025-04-01'"
            "), "
            "cte_pam AS ("
            "  SELECT col1, col2 FROM analytics.events"
            ") "
            "SELECT cte_feat.col1, cte_pam.col2 "
            "FROM cte_feat JOIN cte_pam ON cte_feat.col1 = cte_pam.col1"
        )

        assert "read_parquet" in result.lower()
        assert "delta_scan" in result.lower()
        assert "cte_feat" in result.lower()
        assert "cte_pam" in result.lower()

    # ------------------------------------------------------------------
    # Aggregations and GROUP BY
    # ------------------------------------------------------------------

    def test_join_with_group_by_and_having(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        result = backend._rewrite_sql(
            "SELECT p.col1, COUNT(*) AS cnt, SUM(f.col2) AS total "
            "FROM analytics.daily_features f "
            "JOIN analytics.events p ON f.col1 = p.col1 "
            "WHERE f.partition_date = '2025-04-01' "
            "GROUP BY p.col1 "
            "HAVING COUNT(*) > 10 "
            "ORDER BY total DESC "
            "LIMIT 50"
        )

        result_lower = result.lower()
        assert "read_parquet" in result_lower
        assert "delta_scan" in result_lower
        assert "group by" in result_lower
        assert "having" in result_lower
        assert "order by" in result_lower

    # ------------------------------------------------------------------
    # Two parquet-partitioned tables (both need partition filters)
    # ------------------------------------------------------------------

    def test_join_two_partitioned_parquet_tables(self) -> None:
        meta = {
            "analytics.daily_features": {
                "location": "s3://my-lake/hive/analytics.db/daily_features",
                "storage_format": "parquet",
                "partition_keys": ["partition_date"],
            },
            "analytics.another_partitioned": {
                "location": "s3://my-lake/hive/analytics.db/another_partitioned",
                "storage_format": "parquet",
                "partition_keys": ["partition_date"],
            },
        }
        backend = self._setup_backend(meta)

        result = backend._rewrite_sql(
            "SELECT a.col1, b.col2 "
            "FROM analytics.daily_features a "
            "JOIN analytics.another_partitioned b ON a.col1 = b.col1 "
            "WHERE a.partition_date = '2025-04-01' AND b.partition_date = '2025-04-01'"
        )

        assert result.lower().count("read_parquet") == 2

    def test_join_parquet_missing_partition_filter_raises(self) -> None:
        """When a WHERE exists but doesn't filter the partition key, raise."""
        meta = {
            "analytics.daily_features": {
                "location": "s3://my-lake/hive/analytics.db/daily_features",
                "storage_format": "parquet",
                "partition_keys": ["partition_date"],
            },
            "analytics.another_partitioned": {
                "location": "s3://my-lake/hive/analytics.db/another_partitioned",
                "storage_format": "parquet",
                "partition_keys": ["partition_date"],
            },
        }
        backend = self._setup_backend(meta)

        with pytest.raises(ValueError, match="requires a partition filter"):
            backend._rewrite_sql(
                "SELECT a.col1 "
                "FROM analytics.daily_features a "
                "JOIN analytics.another_partitioned b ON a.col1 = b.col1 "
                "WHERE a.col1 = 'foo'"
            )

    # ------------------------------------------------------------------
    # UNION ALL across tables
    # ------------------------------------------------------------------

    def test_union_all(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        result = backend._rewrite_sql(
            "SELECT col1 FROM analytics.daily_features "
            "WHERE partition_date = '2025-04-01' "
            "UNION ALL "
            "SELECT col1 FROM analytics.events"
        )

        assert "read_parquet" in result.lower()
        assert "delta_scan" in result.lower()
        assert "UNION" in result.upper()

    # ------------------------------------------------------------------
    # Window functions over joined data
    # ------------------------------------------------------------------

    def test_window_function_over_join(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)

        result = backend._rewrite_sql(
            "SELECT f.col1, p.col2, "
            "  ROW_NUMBER() OVER (PARTITION BY f.col1 ORDER BY p.col2) AS rn "
            "FROM analytics.daily_features f "
            "JOIN analytics.events p ON f.col1 = p.col1 "
            "WHERE f.partition_date = '2025-04-01'"
        )

        result_lower = result.lower()
        assert "read_parquet" in result_lower
        assert "delta_scan" in result_lower
        assert "row_number" in result_lower

    # ------------------------------------------------------------------
    # End-to-end execute with mock connection
    # ------------------------------------------------------------------

    def test_execute_cross_schema_join_returns_narwhals(self) -> None:
        backend = self._setup_backend(self._CROSS_SCHEMA_META)
        arrow_table = pa.table({"col1": ["a", "b"], "col2": [1, 2]})

        mock_conn = MagicMock()
        mock_conn.execute.return_value.to_arrow_table.return_value = arrow_table
        backend._conn = mock_conn

        result = backend.execute(
            "SELECT f.col1, p.col2 "
            "FROM analytics.daily_features f "
            "JOIN analytics.events p ON f.col1 = p.col1 "
            "WHERE f.partition_date = '2025-04-01' "
            "LIMIT 10"
        )

        assert isinstance(result, nw.DataFrame)
        assert result.shape == (2, 2)


class TestExtractPartitionFilters:
    """Tests for partition filter extraction from SQL WHERE clause."""

    def _parse(self, sql: str):
        import sqlglot

        return sqlglot.parse_one(sql, dialect="duckdb")

    def _meta(self, keys: list[str]):
        from pydatalake.backends.duckdb import _TableMeta

        return _TableMeta(location="s3://b/p", storage_format="parquet", partition_keys=keys)

    def test_simple_string_equality(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse("SELECT * FROM t WHERE partition_date = '2025-02-20'")
        result, _ = DuckDBBackend._extract_partition_filters(parsed, self._meta(["partition_date"]))
        assert result == {"partition_date": "2025-02-20"}

    def test_numeric_equality(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse("SELECT * FROM t WHERE tax_year = 2024")
        result, _ = DuckDBBackend._extract_partition_filters(parsed, self._meta(["tax_year"]))
        assert result == {"tax_year": "2024"}

    def test_mixed_filters_only_partition_keys(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse(
            "SELECT * FROM t WHERE status = 'active' AND partition_date = '2025-02-20'"
        )
        result, _ = DuckDBBackend._extract_partition_filters(parsed, self._meta(["partition_date"]))
        assert result == {"partition_date": "2025-02-20"}
        assert "status" not in result

    def test_aliased_column(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse("SELECT * FROM t WHERE t.partition_date = '2025-02-20'")
        result, _ = DuckDBBackend._extract_partition_filters(
            parsed, self._meta(["partition_date"]), table_alias="t"
        )
        assert result == {"partition_date": "2025-02-20"}

    def test_aliased_column_wrong_alias_skipped(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse("SELECT * FROM t WHERE other.partition_date = '2025-02-20'")
        result, _ = DuckDBBackend._extract_partition_filters(
            parsed, self._meta(["partition_date"]), table_alias="t"
        )
        assert result == {}

    def test_no_where_returns_empty_and_false(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse("SELECT * FROM t")
        result, has_where = DuckDBBackend._extract_partition_filters(
            parsed, self._meta(["partition_date"])
        )
        assert result == {}
        assert has_where is False

    def test_in_clause_returns_empty(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse("SELECT * FROM t WHERE partition_date IN ('2025-02-20', '2025-02-21')")
        result, _ = DuckDBBackend._extract_partition_filters(parsed, self._meta(["partition_date"]))
        assert result == {}

    def test_range_returns_empty(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse("SELECT * FROM t WHERE partition_date > '2025-01-01'")
        result, _ = DuckDBBackend._extract_partition_filters(parsed, self._meta(["partition_date"]))
        assert result == {}

    def test_multiple_partition_keys(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse(
            "SELECT * FROM t WHERE tax_year = 2024 AND partition_date = '2025-02-20'"
        )
        result, _ = DuckDBBackend._extract_partition_filters(
            parsed, self._meta(["tax_year", "partition_date"])
        )
        assert result == {"tax_year": "2024", "partition_date": "2025-02-20"}

    def test_case_insensitive(self):
        from pydatalake.backends.duckdb import DuckDBBackend

        parsed = self._parse("SELECT * FROM t WHERE PARTITION_DATE = '2025-02-20'")
        result, _ = DuckDBBackend._extract_partition_filters(parsed, self._meta(["partition_date"]))
        assert result == {"partition_date": "2025-02-20"}

    def test_scoped_to_enclosing_select(self) -> None:
        """When given the CTE's inner SELECT, finds its WHERE — not the outer one."""
        from sqlglot import exp as _exp

        from pydatalake.backends.duckdb import DuckDBBackend

        full = self._parse(
            "WITH cte AS ("
            "  SELECT * FROM t WHERE partition_date = '2025-04-01'"
            ") "
            "SELECT * FROM cte WHERE some_col = 'x'"
        )

        cte_body = full.find(_exp.CTE).this
        result, has_where = DuckDBBackend._extract_partition_filters(
            cte_body, self._meta(["partition_date"])
        )
        assert result == {"partition_date": "2025-04-01"}
        assert has_where is True


class TestPartitionResolution:
    """Tests for partition-aware file resolution."""

    def test_resolve_files_for_table(self):
        backend = _make_backend()

        from pydatalake.backends.duckdb import _TableMeta

        meta = _TableMeta(
            location="s3://bucket/hive/db.db/table",
            storage_format="parquet",
            partition_keys=["tax_year"],
        )

        mock_glue = MagicMock()
        mock_glue.get_partitions.return_value = _glue_partitions_response(
            "s3://bucket/hive/db.db/table", "tax_year", ["2023", "2024", "2025"]
        )

        mock_s3 = MagicMock()
        mock_paginator = MagicMock()
        mock_paginator.paginate.return_value = [
            _s3_list_response(
                [
                    "hive/db.db/table/tax_year=2025/file1.parquet",
                    "hive/db.db/table/tax_year=2025/file2.parquet",
                ]
            )
        ]
        mock_s3.get_paginator.return_value = mock_paginator

        # Inject mocked clients
        backend._session = MagicMock()
        backend._session.client.side_effect = lambda svc: mock_glue if svc == "glue" else mock_s3

        files = backend._resolve_files_for_table("db", "table", meta)

        assert len(files) == 2
        assert all("s3://bucket/" in f for f in files)
        assert all(f.endswith(".parquet") for f in files)

    def test_resolve_with_partition_filter(self):
        """When partition_filters is provided, only matching partitions are used."""
        backend = _make_backend()

        from pydatalake.backends.duckdb import _TableMeta

        meta = _TableMeta(
            location="s3://bucket/hive/db.db/table",
            storage_format="parquet",
            partition_keys=["partition_date"],
        )

        # Glue returns multiple partitions; only 2025-02-20 should be used
        mock_glue = MagicMock()
        mock_glue.get_partitions.return_value = _glue_partitions_response(
            "s3://bucket/hive/db.db/table",
            "partition_date",
            ["2025-02-18", "2025-02-19", "2025-02-20", "2025-02-21"],
        )

        mock_s3 = MagicMock()
        mock_paginator = MagicMock()
        mock_paginator.paginate.return_value = [
            _s3_list_response(["hive/db.db/table/partition_date=2025-02-20/file1.parquet"])
        ]
        mock_s3.get_paginator.return_value = mock_paginator

        backend._session = MagicMock()
        backend._session.client.side_effect = lambda svc: mock_glue if svc == "glue" else mock_s3

        files = backend._resolve_files_for_table(
            "db", "table", meta, partition_filters={"partition_date": "2025-02-20"}
        )

        assert len(files) == 1
        assert "2025-02-20" in files[0]

    def test_resolve_filtered_no_match_raises_with_hint(self):
        """When filter matches nothing, error shows recent partition values."""
        backend = _make_backend()

        from pydatalake.backends.duckdb import _TableMeta

        meta = _TableMeta(
            location="s3://bucket/hive/db.db/table",
            storage_format="parquet",
            partition_keys=["partition_date"],
        )

        mock_glue = MagicMock()
        mock_glue.get_partitions.return_value = _glue_partitions_response(
            "s3://bucket/hive/db.db/table", "partition_date", ["2025-03-01", "2025-03-02"]
        )

        backend._session = MagicMock()
        backend._session.client.return_value = mock_glue

        with pytest.raises(RuntimeError, match="matching.*Recent partition values"):
            backend._resolve_files_for_table(
                "db", "table", meta, partition_filters={"partition_date": "2099-01-01"}
            )

    @staticmethod
    def _backend_with_malformed_partition(bad_values: list[str]):
        """Return a backend and table whose Glue partitions include one malformed entry."""
        from pydatalake.backends.duckdb import _TableMeta

        base = "s3://bucket/hive/db.db/table"
        meta = _TableMeta(location=base, storage_format="parquet", partition_keys=["year", "month"])
        partitions = [
            {
                "Values": values,
                "StorageDescriptor": {"Location": f"{base}/" + "/".join(values)},
            }
            for values in (["2024", "01"], bad_values, ["2024", "02"])
        ]
        mock_glue = MagicMock()
        mock_glue.get_partitions.return_value = {"Partitions": partitions}
        mock_s3 = MagicMock()
        mock_s3.get_paginator.return_value.paginate.side_effect = lambda **kwargs: [
            _s3_list_response([kwargs["Prefix"] + "file1.parquet"])
        ]
        backend = _make_backend()
        backend._session = MagicMock()
        backend._session.client.side_effect = lambda svc: mock_glue if svc == "glue" else mock_s3
        return backend, meta

    @pytest.mark.parametrize("bad_values", [["2025"], ["2025", "01", "02"]])
    def test_malformed_partition_does_not_fail_filtered_reads(self, caplog, bad_values):
        backend, meta = self._backend_with_malformed_partition(bad_values)

        with caplog.at_level(logging.WARNING, logger="pydatalake"):
            files = backend._resolve_files_for_table(
                "db", "table", meta, partition_filters={"month": "01"}
            )

        assert files == ["s3://bucket/hive/db.db/table/year=2024/month=01/file1.parquet"]
        assert f"1 malformed partition(s) of db.table, e.g. values {bad_values}" in caplog.text

    def test_filter_matching_only_a_malformed_partition_raises(self):
        backend, meta = self._backend_with_malformed_partition(["2025"])

        with pytest.raises(RuntimeError, match=r"No partitions found for db\.table"):
            backend._resolve_files_for_table(
                "db", "table", meta, partition_filters={"year": "2025"}
            )

    def test_malformed_latest_partition_error_names_table_and_partition(self):
        backend, meta = self._backend_with_malformed_partition(["2025"])

        with pytest.raises(RuntimeError, match=r"latest partition of db\.table: values \['2025'\]"):
            backend._resolve_files_for_table("db", "table", meta)

    def test_empty_partition_raises(self):
        backend = _make_backend()

        from pydatalake.backends.duckdb import _TableMeta

        meta = _TableMeta(
            location="s3://bucket/hive/db.db/table",
            storage_format="parquet",
            partition_keys=["tax_year"],
        )

        mock_glue = MagicMock()
        mock_glue.get_partitions.return_value = {"Partitions": []}

        backend._session = MagicMock()
        backend._session.client.return_value = mock_glue

        with pytest.raises(RuntimeError, match="No partitions found"):
            backend._resolve_files_for_table("db", "table", meta)


class TestColumns:
    """Tests for column introspection via Glue."""

    def test_columns_from_glue(self):
        backend = _make_backend()
        glue_resp = _glue_table_response(
            location="s3://bucket/path",
            partition_keys=["year"],
        )
        mock_glue = MagicMock()
        mock_glue.get_table.return_value = glue_resp
        backend._session = MagicMock()
        backend._session.client.return_value = mock_glue

        cols = backend.columns("mydb.mytable")

        assert ("col1", "string") in cols
        assert ("col2", "bigint") in cols
        assert ("year", "string") in cols  # partition key

    def test_columns_invalid_format_raises(self):
        backend = _make_backend()
        with pytest.raises(ValueError, match="schema.table"):
            backend.columns("no_schema")


class TestPartitionColumns:
    """Tests for partition column introspection via Glue."""

    def test_partition_columns_from_glue(self):
        backend = _make_backend()
        glue_resp = _glue_table_response(
            location="s3://bucket/path",
            partition_keys=["partition_date", "tax_year"],
        )
        mock_glue = MagicMock()
        mock_glue.get_table.return_value = glue_resp
        backend._session = MagicMock()
        backend._session.client.return_value = mock_glue

        result = backend.partition_columns("mydb.mytable")

        assert result == ["partition_date", "tax_year"]

    def test_partition_columns_invalid_format_raises(self):
        backend = _make_backend()
        with pytest.raises(ValueError, match="schema.table"):
            backend.partition_columns("no_schema")


class TestGetConnection:
    """Tests for lazy DuckDB connection setup."""

    def test_get_connection_creates_and_caches(self):
        backend = _make_backend()
        mock_session = MagicMock()
        mock_creds = MagicMock()
        mock_creds.get_frozen_credentials.return_value = MagicMock(
            access_key="AK", secret_key="SK", token="TOK"
        )
        mock_session.get_credentials.return_value = mock_creds
        backend._session = mock_session

        # Patch duckdb at the connection-builder module so install_extension /
        # load_extension are no-ops — otherwise the real httpfs extension would
        # be downloaded from extensions.duckdb.org (blocked on locked-down CI).
        import pydatalake.backends._duckdb_conn as conn_mod

        with patch.object(conn_mod, "duckdb", MagicMock()):
            conn = backend._get_connection()
            conn2 = backend._get_connection()

        assert conn is conn2  # cached

    def test_get_connection_no_creds_raises(self):
        backend = _make_backend()
        mock_session = MagicMock()
        mock_session.get_credentials.return_value = None
        backend._session = mock_session

        import pydatalake.backends._duckdb_conn as conn_mod

        with patch.object(conn_mod, "duckdb", MagicMock()):
            with pytest.raises(RuntimeError, match="No AWS credentials"):
                backend._get_connection()


class TestReadParquet:
    """Tests for the raw S3 parquet read on DuckDBBackend."""

    def test_delegates_to_run_read_parquet_with_cached_conn(self):
        backend = _make_backend()
        cached_conn = MagicMock()
        backend._conn = cached_conn

        with patch("pydatalake.core._s3_parquet.run_read_parquet") as mock_run:
            backend.read_parquet(
                "s3://bucket/file.parquet",
                columns=["a"],
                where="a > 1",
                limit=42,
            )

        mock_run.assert_called_once_with(
            cached_conn,
            "s3://bucket/file.parquet",
            columns=["a"],
            where="a > 1",
            limit=42,
        )


class TestClose:
    """Tests for connection cleanup."""

    def test_close_clears_connection(self):
        backend = _make_backend()
        backend._conn = MagicMock()

        backend.close()

        assert backend._conn is None

    def test_close_noop_when_no_connection(self):
        backend = _make_backend()
        assert backend._conn is None
        backend.close()  # should not raise


class TestAuthenticate:
    """Tests for AWS credential validation."""

    def test_authenticate_calls_sts(self):
        backend = _make_backend()
        mock_sts = MagicMock()
        backend._session = MagicMock()
        backend._session.client.return_value = mock_sts

        backend.authenticate()

        backend._session.client.assert_called_with("sts")
        mock_sts.get_caller_identity.assert_called_once()


class TestExecuteDelta:
    """Tests for delta extension loading in execute."""

    def test_delta_extension_loaded_once(self):
        backend = _make_backend()
        arrow_table = pa.table({"col1": [1]})

        mock_conn = MagicMock()
        mock_conn.execute.return_value.to_arrow_table.return_value = arrow_table
        backend._conn = mock_conn

        # First call with delta_scan — should load extension
        with patch.object(
            backend,
            "_rewrite_lake_tables",
            return_value=("SELECT * FROM DELTA_SCAN('s3://x')", ["db.t"]),
        ):
            backend.execute("SELECT * FROM db.delta_tbl")

        assert backend._delta_loaded is True
        mock_conn.install_extension.assert_called_once_with("delta")
        mock_conn.load_extension.assert_called_once_with("delta")

        # Second call — should NOT reload
        mock_conn.install_extension.reset_mock()
        mock_conn.load_extension.reset_mock()
        with patch.object(
            backend,
            "_rewrite_lake_tables",
            return_value=("SELECT * FROM DELTA_SCAN('s3://y')", ["db.t"]),
        ):
            backend.execute("SELECT * FROM db.delta_tbl2")

        mock_conn.install_extension.assert_not_called()
        mock_conn.load_extension.assert_not_called()


class TestBoto3ImportError:
    """Test boto3 missing raises ImportError."""

    def test_boto3_missing_raises(self):
        with patch.dict(sys.modules, {"boto3": None}):
            import importlib

            import pydatalake.backends.duckdb as mod

            importlib.reload(mod)
            with pytest.raises(ImportError, match="boto3") as exc_info:
                mod.DuckDBBackend()
        msg = str(exc_info.value)
        assert "[duckdb]" in msg
        assert "[local]" in msg


class TestListParquetFiles:
    """Tests for S3 file listing."""

    def test_list_parquet_files(self):
        backend = _make_backend()
        mock_s3 = MagicMock()
        mock_paginator = MagicMock()
        mock_paginator.paginate.return_value = [
            _s3_list_response(
                [
                    "path/file1.parquet",
                    "path/file2.parquet",
                    "path/file3.csv",  # not parquet
                ]
            )
        ]
        mock_s3.get_paginator.return_value = mock_paginator
        backend._s3_client = mock_s3

        files = backend._list_parquet_files("s3://bucket/path")

        assert len(files) == 2
        assert all(f.endswith(".parquet") for f in files)


class TestDuckDBInFetcher:
    """Tests for DuckDB integration in DataFetcher."""

    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("boto3.Session")
    def test_duckdb_backend_string_creates_backend(
        self, mock_boto, mock_is_db, mock_athena_cfg, mock_dbx_cfg
    ):
        from pydatalake.core._fetcher import DataFetcher

        fetcher = DataFetcher(backend="duckdb")
        assert fetcher._backend.name == "duckdb"

    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_unknown_backend_string_mentions_duckdb(
        self, mock_is_db, mock_athena_cfg, mock_dbx_cfg
    ):
        from pydatalake.core._fetcher import DataFetcher

        with pytest.raises(ValueError, match="duckdb"):
            DataFetcher(backend="invalid_backend")


def _setup_backend(meta_map: dict) -> DuckDBBackend:
    """Create a backend with cached table metadata and mocked file resolution."""
    from pydatalake.backends.duckdb import _TableMeta

    backend = _make_backend()
    for key, meta_kwargs in meta_map.items():
        backend._table_meta_cache[key] = _TableMeta(**meta_kwargs)
    backend._resolve_files_for_table = MagicMock(
        return_value=["s3://bucket/file1.parquet", "s3://bucket/file2.parquet"]
    )
    return backend


def _client_error(code: str, operation: str = "ListObjectsV2") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "Access Denied"}}, operation)


class _HTTPException(Exception):
    """Stand-in for ``duckdb.HTTPException``, which carries ``status_code``."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


_LAKE_TABLE = {"location": "s3://bucket/db/tbl", "partition_keys": []}


class TestIcebergDetection:
    """Iceberg tables are refused rather than read as raw parquet files."""

    @pytest.mark.parametrize("table_type", ["ICEBERG", "iceberg"])
    def test_detect_format(self, table_type):
        from pydatalake.backends.duckdb import DuckDBBackend

        glue_table = _glue_table_response("s3://bucket/ice", storage_format="iceberg")["Table"]
        glue_table["Parameters"]["table_type"] = table_type

        assert DuckDBBackend._detect_format(glue_table) == "iceberg"

    def test_rewrite_raises_before_listing_s3(self):
        backend = _make_backend()
        mock_glue = MagicMock()
        mock_glue.get_table.return_value = _glue_table_response(
            "s3://bucket/ice", storage_format="iceberg", partition_keys=["year"]
        )
        backend._session = MagicMock()
        backend._session.client.return_value = mock_glue

        with pytest.raises(NotImplementedError, match="Iceberg.*athena"):
            backend._rewrite_sql("SELECT * FROM db.ice WHERE year = '2025'")

        mock_glue.get_partitions.assert_not_called()
        backend._session.client.assert_called_once_with("glue")

    def test_iceberg_without_location_still_refused(self):
        backend = _make_backend()
        glue_resp = _glue_table_response("s3://bucket/ice", storage_format="iceberg")
        del glue_resp["Table"]["StorageDescriptor"]["Location"]
        backend._session = MagicMock()
        backend._session.client.return_value.get_table.return_value = glue_resp

        with pytest.raises(NotImplementedError, match="Iceberg"):
            backend._rewrite_sql("SELECT * FROM db.ice")


class TestDirectS3AccessDenied:
    """S3 denials on catalog-table reads surface as DirectS3AccessDeniedError."""

    def test_listing_denial_is_wrapped(self):
        backend = _setup_backend(
            {"db.tbl": {**_LAKE_TABLE, "storage_format": "parquet", "partition_keys": ["year"]}}
        )
        denial = _client_error("AccessDenied")
        backend._resolve_files_for_table.side_effect = denial

        with pytest.raises(DirectS3AccessDeniedError, match="athena") as excinfo:
            backend.execute("SELECT * FROM db.tbl WHERE year = '2025'")

        assert excinfo.value.__cause__ is denial

    @pytest.mark.parametrize(
        "denial",
        [
            _HTTPException("HTTP GET error on 'https://bucket.s3.amazonaws.com/f'", 403),
            RuntimeError("IO Error: HTTP GET error on 'https://b/f.parquet' (HTTP 403)"),
            RuntimeError("Generic delta kernel error: 403 Forbidden"),
        ],
    )
    def test_read_denial_is_wrapped(self, denial):
        backend = _setup_backend({"db.tbl": {**_LAKE_TABLE, "storage_format": "delta"}})
        backend._conn = MagicMock()
        backend._conn.execute.side_effect = denial

        with pytest.raises(DirectS3AccessDeniedError) as excinfo:
            backend.execute("SELECT * FROM db.tbl")

        assert excinfo.value.__cause__ is denial

    def test_denial_on_callers_own_s3_path_passes_through(self):
        backend = _make_backend()
        backend._conn = MagicMock()
        denial = RuntimeError("HTTP GET error on 'https://team/f.parquet' (HTTP 403)")
        backend._conn.execute.side_effect = denial

        with pytest.raises(RuntimeError) as excinfo:
            backend.execute("SELECT * FROM read_parquet('s3://team/f.parquet')")

        assert excinfo.value is denial

    def test_glue_denial_passes_through(self):
        backend = _make_backend()
        denial = _client_error("AccessDeniedException", operation="GetTable")

        with (
            patch.object(backend, "_resolve_table_meta", side_effect=denial),
            pytest.raises(ClientError) as excinfo,
        ):
            backend.execute("SELECT * FROM db.tbl")

        assert excinfo.value is denial

    def test_fetcher_falls_back_to_athena(self):
        backend = _make_backend()
        fallback = MagicMock(spec=Backend)
        fallback.name = "athena"
        fallback.target_dialect = "trino"
        fallback.execute.return_value = nw.from_native(pa.table({"a": [1]}))
        with patch.object(_fetcher_mod, "is_databricks", return_value=False):
            fetcher = DataFetcher(
                backend=backend, fallback_backend=fallback, query_cache_seconds=None
            )
            with patch.object(backend, "_execute_inner", side_effect=DirectS3AccessDeniedError()):
                fetcher.sql("SELECT a FROM db.tbl")

        fallback.execute.assert_called_once()
        assert fetcher.last_backend_name == "athena"


class TestSiteHooks:
    def test_direct_read_hooks_run_before_the_read(self, monkeypatch):
        seen = []
        monkeypatch.setattr(_site, "direct_read_hooks", [lambda table, b: seen.append((table, b))])
        backend = _setup_backend({"db.tbl": {**_LAKE_TABLE, "storage_format": "delta"}})
        backend._conn = MagicMock()
        backend._delta_loaded = True
        backend._conn.execute.side_effect = RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            backend.execute("SELECT * FROM db.tbl AS a JOIN db.tbl AS b ON a.a = b.a")

        # Once per table, with the backend, even though the read failed.
        assert seen == [("db.tbl", backend)]

    def test_a_hook_error_stops_the_read(self, monkeypatch):
        def refuse(table, backend):
            # Worded like an S3 denial: it must still reach the caller unchanged.
            raise FutureWarning(f"{table} is read directly (403 Forbidden)")

        monkeypatch.setattr(_site, "direct_read_hooks", [refuse])
        backend = _setup_backend({"db.tbl": {**_LAKE_TABLE, "storage_format": "delta"}})
        backend._conn = MagicMock()

        with pytest.raises(FutureWarning, match="db.tbl"):
            backend.execute("SELECT * FROM db.tbl")
        backend._conn.execute.assert_not_called()
