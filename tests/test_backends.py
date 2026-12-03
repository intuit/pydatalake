"""Tests for backend implementations."""

import logging
import sys
from typing import Any
from unittest.mock import MagicMock, patch

import narwhals as nw
import pandas as pd
import pytest

from pydatalake.backends import athena as _athena_mod
from pydatalake.backends.athena import AthenaBackend
from pydatalake.backends.spark import _to_spark_df
from pydatalake.cli._internal.connection_status import ATHENA, ConnectionStatus
from pydatalake.exceptions import AuthenticationError


def _reset_lazy(proxy: Any) -> None:
    """Clear a lazy_import proxy's cached module so sys.modules is re-read."""
    object.__setattr__(proxy, "_module", None)


class TestAthenaBackend:
    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_execute_returns_narwhals(self, mock_session_cls, mock_is_auth):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session

        backend = AthenaBackend()

        mock_df = pd.DataFrame({"col1": [1, 2], "col2": ["a", "b"]})
        with patch("awswrangler.athena.read_sql_query", return_value=mock_df):
            result = backend.execute("SELECT * FROM test")

        assert isinstance(result, nw.DataFrame)
        assert result.to_native().equals(mock_df)

    @patch("pydatalake.backends.athena.is_authenticated", return_value=False)
    @patch("boto3.Session")
    def test_execute_auth_failure(self, mock_session_cls, mock_is_auth):
        backend = AthenaBackend(auto_auth=False)

        with pytest.raises(AuthenticationError):
            backend.execute("SELECT * FROM test")

    @patch("pydatalake.backends.athena.validate_credentials")
    @patch("boto3.Session")
    def test_authenticate(self, mock_session_cls, mock_validate):
        backend = AthenaBackend()
        backend.authenticate()
        mock_validate.assert_called_once_with(
            aws_account_id=None, aws_role=None, aws_profile="default"
        )

    @patch("boto3.Session")
    def test_injected_session_used_verbatim(self, mock_session_cls):
        """An injected session is used as-is; boto3.Session is never constructed."""
        injected = MagicMock()
        backend = AthenaBackend(session=injected)
        assert backend.session is injected
        mock_session_cls.assert_not_called()

    @patch("pydatalake.backends.athena.validate_credentials")
    @patch("pydatalake.backends.athena.is_authenticated")
    def test_injected_session_skips_auth_gate(self, mock_is_auth, mock_validate):
        """With an injected session, the profile STS probe and credential refresh are skipped."""
        injected = MagicMock()
        backend = AthenaBackend(session=injected)
        mock_df = pd.DataFrame({"col1": [1]})
        with patch("awswrangler.athena.read_sql_query", return_value=mock_df):
            backend.execute("SELECT 1")
        mock_is_auth.assert_not_called()
        mock_validate.assert_not_called()

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_no_injection_constructs_session(self, mock_session_cls, mock_is_auth):
        """Regression anchor: without injection, boto3.Session is built from profile/region."""
        backend = AthenaBackend()
        mock_session_cls.assert_called_once_with(region_name="us-east-1", profile_name="default")
        assert backend.session is mock_session_cls.return_value

    def test_target_dialect(self):
        with patch("boto3.Session"):
            backend = AthenaBackend()
        assert backend.target_dialect == "trino"

    def test_init_raises_when_boto3_missing(self):
        """Lines 39-40: ImportError when boto3 is not installed."""
        with patch.dict(sys.modules, {"boto3": None}):
            _reset_lazy(_athena_mod.boto3)
            with pytest.raises(ImportError, match="boto3") as exc_info:
                AthenaBackend()
        msg = str(exc_info.value)
        assert "[athena]" in msg
        assert "[local]" in msg

    @patch("pydatalake.backends.athena.is_authenticated", return_value=False)
    @patch("pydatalake.backends.athena.validate_credentials")
    @patch("boto3.Session")
    def test_check_authentication_auto_auth_success(
        self, mock_session_cls, mock_validate, mock_is_auth
    ):
        """Lines 48-54: auto_auth=True triggers validate_credentials when not authenticated."""
        backend = AthenaBackend(auto_auth=True)
        mock_df = pd.DataFrame({"col1": [1]})
        with patch("awswrangler.athena.read_sql_query", return_value=mock_df):
            backend.execute("SELECT 1")
        mock_validate.assert_called_once_with(
            aws_account_id=None, aws_role=None, aws_profile="default"
        )

    @patch("pydatalake.backends.athena.is_authenticated", return_value=False)
    @patch(
        "pydatalake.backends.athena.validate_credentials",
        side_effect=Exception("creds failed"),
    )
    @patch("boto3.Session")
    def test_check_authentication_auto_auth_failure_raises(
        self, mock_session_cls, mock_validate, mock_is_auth
    ):
        """Lines 55-56: auto_auth=True but validate_credentials raises -> AuthenticationError."""
        backend = AthenaBackend(auto_auth=True)
        mock_df = pd.DataFrame({"col1": [1]})
        with patch("awswrangler.athena.read_sql_query", return_value=mock_df):
            with pytest.raises(AuthenticationError, match="Failed to authenticate"):
                backend.execute("SELECT 1")

    def test_execute_raises_when_awswrangler_missing(self):
        """Lines 66-67: ImportError when awswrangler is not installed."""
        with patch("boto3.Session"):
            backend = AthenaBackend()
        with patch("pydatalake.backends.athena.is_authenticated", return_value=True):
            with patch.dict(sys.modules, {"awswrangler": None}):
                _reset_lazy(_athena_mod.wr)
                with pytest.raises(ImportError, match="awswrangler") as exc_info:
                    backend.execute("SELECT 1")
        msg = str(exc_info.value)
        assert "[athena]" in msg
        assert "[local]" in msg

    @pytest.mark.asyncio
    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    async def test_execute_async_returns_narwhals(self, mock_session_cls, mock_is_auth):
        """Lines 90-119: execute_async runs query in thread pool and returns narwhals."""
        backend = AthenaBackend()
        mock_df = pd.DataFrame({"col1": [1, 2]})
        with patch("awswrangler.athena.read_sql_query", return_value=mock_df):
            result = await backend.execute_async("SELECT * FROM test")
        assert isinstance(result, nw.DataFrame)

    @pytest.mark.asyncio
    async def test_execute_async_raises_when_awswrangler_missing(self):
        """Lines 90-96: execute_async ImportError when awswrangler is not installed."""
        with patch("boto3.Session"):
            backend = AthenaBackend()
        with patch("pydatalake.backends.athena.is_authenticated", return_value=True):
            with patch.dict(sys.modules, {"awswrangler": None}):
                _reset_lazy(_athena_mod.wr)
                with pytest.raises(ImportError, match="awswrangler") as exc_info:
                    await backend.execute_async("SELECT 1")
        msg = str(exc_info.value)
        assert "[athena]" in msg
        assert "[local]" in msg

    @patch(
        "pydatalake.backends.athena.validate_credentials",
        side_effect=RuntimeError("auth broke"),
    )
    @patch("boto3.Session")
    def test_authenticate_failure_raises_authentication_error(
        self, mock_session_cls, mock_validate
    ):
        """Lines 125-126: authenticate() wraps exceptions in AuthenticationError."""
        backend = AthenaBackend()
        with pytest.raises(AuthenticationError, match="Failed to authenticate"):
            backend.authenticate()


class TestAthenaPandasKwargs:
    """Tests for the pandas_kwargs code path (_read_via_s3)."""

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_pandas_kwargs_uses_s3_read_csv(self, mock_session_cls, mock_is_auth):
        """pandas_kwargs triggers start_query_execution + s3.read_csv instead of read_sql_query."""
        backend = AthenaBackend()
        mock_df = pd.DataFrame({"col1": [1, 2]})
        mock_response = {"ResultConfiguration": {"OutputLocation": "s3://bucket/result.csv"}}

        with (
            patch(
                "awswrangler.athena.start_query_execution", return_value=mock_response
            ) as mock_exec,
            patch("awswrangler.s3.read_csv", return_value=mock_df) as mock_read_csv,
            patch("awswrangler.athena.read_sql_query") as mock_read_sql,
        ):
            result = backend.execute("SELECT 1", pandas_kwargs={"encoding": "latin-1"})

        mock_exec.assert_called_once()
        mock_read_csv.assert_called_once()
        assert mock_read_csv.call_args[1]["encoding"] == "latin-1"
        assert mock_read_csv.call_args[1]["path"] == ["s3://bucket/result.csv"]
        mock_read_sql.assert_not_called()
        assert isinstance(result, nw.DataFrame)

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_no_pandas_kwargs_uses_read_sql_query(self, mock_session_cls, mock_is_auth):
        """Without pandas_kwargs the normal read_sql_query path is used."""
        backend = AthenaBackend()
        mock_df = pd.DataFrame({"x": [1]})
        with (
            patch("awswrangler.athena.read_sql_query", return_value=mock_df) as mock_read_sql,
            patch("awswrangler.athena.start_query_execution") as mock_exec,
        ):
            backend.execute("SELECT 1")

        mock_read_sql.assert_called_once()
        mock_exec.assert_not_called()

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_pandas_kwargs_forwards_cache_settings(self, mock_session_cls, mock_is_auth):
        """Cache and result-reuse settings are forwarded to start_query_execution."""
        backend = AthenaBackend(athena_cache_seconds=120, athena_result_reuse_minutes=30)
        mock_df = pd.DataFrame({"x": [1]})
        mock_response = {"ResultConfiguration": {"OutputLocation": "s3://b/r.csv"}}

        with (
            patch(
                "awswrangler.athena.start_query_execution", return_value=mock_response
            ) as mock_exec,
            patch("awswrangler.s3.read_csv", return_value=mock_df),
        ):
            backend.execute("SELECT 1", pandas_kwargs={"encoding": "utf-8"})

        exec_kwargs = mock_exec.call_args[1]
        assert "athena_cache_settings" in exec_kwargs
        assert exec_kwargs["athena_cache_settings"]["max_cache_seconds"] == 120
        assert "result_reuse_configuration" in exec_kwargs

    @pytest.mark.asyncio
    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    async def test_execute_async_pandas_kwargs(self, mock_session_cls, mock_is_auth):
        """execute_async uses the _read_via_s3 path when pandas_kwargs is given."""
        backend = AthenaBackend()
        mock_df = pd.DataFrame({"col1": [1]})
        mock_response = {"ResultConfiguration": {"OutputLocation": "s3://b/r.csv"}}

        with (
            patch("awswrangler.athena.start_query_execution", return_value=mock_response),
            patch("awswrangler.s3.read_csv", return_value=mock_df) as mock_read_csv,
        ):
            result = await backend.execute_async("SELECT 1", pandas_kwargs={"encoding": "latin-1"})

        assert isinstance(result, nw.DataFrame)
        assert mock_read_csv.call_args[1]["encoding"] == "latin-1"


class TestAthenaResultReuse:
    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_result_reuse_minutes_injects_config(self, mock_session_cls, mock_is_auth):
        """athena_result_reuse_minutes builds the nested dict and passes it to awswrangler."""
        backend = AthenaBackend(athena_result_reuse_minutes=60)
        mock_df = pd.DataFrame({"x": [1]})
        with patch("awswrangler.athena.read_sql_query", return_value=mock_df) as mock_query:
            backend.execute("SELECT 1")

        call_kwargs = mock_query.call_args[1]
        assert call_kwargs["result_reuse_configuration"] == {
            "ResultReuseByAgeConfiguration": {
                "Enabled": True,
                "MaxAgeInMinutes": 60,
            }
        }

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_explicit_result_reuse_not_overridden(self, mock_session_cls, mock_is_auth):
        """Explicit result_reuse_configuration in kwargs takes precedence."""
        backend = AthenaBackend(athena_result_reuse_minutes=60)
        mock_df = pd.DataFrame({"x": [1]})
        custom_config = {"ResultReuseByAgeConfiguration": {"Enabled": False}}
        with patch("awswrangler.athena.read_sql_query", return_value=mock_df) as mock_query:
            backend.execute("SELECT 1", result_reuse_configuration=custom_config)

        call_kwargs = mock_query.call_args[1]
        assert call_kwargs["result_reuse_configuration"] == custom_config

    @patch("boto3.Session")
    def test_result_reuse_none_by_default(self, mock_session_cls):
        """No result_reuse_configuration when athena_result_reuse_minutes is None."""
        backend = AthenaBackend()
        assert backend._result_reuse_config is None


class TestSparkBackend:
    def test_execute_returns_narwhals(self):
        # Mock pyspark module since it's not installed locally
        mock_pyspark = MagicMock()
        mock_spark = MagicMock()
        mock_pyspark.sql.SparkSession.builder.getOrCreate.return_value = mock_spark

        with patch.dict(sys.modules, {"pyspark": mock_pyspark, "pyspark.sql": mock_pyspark.sql}):
            from pydatalake.backends.spark import SparkBackend

            backend = SparkBackend.__new__(SparkBackend)
            backend.database = "test_db"
            backend._spark = mock_spark

            pdf = pd.DataFrame({"col1": [1, 2], "col2": ["a", "b"]})
            mock_spark.sql.return_value = pdf  # Return pandas so narwhals can wrap it
            result = backend.execute("SELECT * FROM test")

            mock_spark.sql.assert_called_once_with("SELECT * FROM test")
            assert isinstance(result, nw.DataFrame)

    def test_target_dialect(self):
        from pydatalake.backends.spark import SparkBackend

        assert SparkBackend.target_dialect == "spark"

    def test_init_raises_when_pyspark_missing(self):
        """Lines 20-21: ImportError when pyspark is not installed."""
        with patch.dict(sys.modules, {"pyspark": None, "pyspark.sql": None}):
            # Need to reload the module to re-trigger the import inside __init__
            import importlib

            import pydatalake.backends.spark as spark_mod

            importlib.reload(spark_mod)
            with pytest.raises(ImportError, match="pyspark"):
                spark_mod.SparkBackend()

    def test_init_with_database_calls_setCurrentDatabase(self):
        """Line 28: database parameter triggers spark.catalog.setCurrentDatabase."""
        mock_pyspark = MagicMock()
        mock_spark = MagicMock()
        mock_session_builder = MagicMock()
        mock_session_builder.enableHiveSupport.return_value.getOrCreate.return_value = mock_spark
        mock_pyspark.sql.SparkSession.builder = mock_session_builder

        with patch.dict(sys.modules, {"pyspark": mock_pyspark, "pyspark.sql": mock_pyspark.sql}):
            import importlib

            import pydatalake.backends.spark as spark_mod

            importlib.reload(spark_mod)
            spark_mod.SparkBackend(database="my_db")

        mock_spark.catalog.setCurrentDatabase.assert_called_once_with("my_db")

    @pytest.mark.asyncio
    async def test_execute_async_delegates_to_execute(self):
        """Line 37: execute_async just calls execute (Spark is already distributed)."""
        mock_pyspark = MagicMock()
        mock_spark = MagicMock()
        mock_pyspark.sql.SparkSession.builder.getOrCreate.return_value = mock_spark

        with patch.dict(sys.modules, {"pyspark": mock_pyspark, "pyspark.sql": mock_pyspark.sql}):
            from pydatalake.backends.spark import SparkBackend

            backend = SparkBackend.__new__(SparkBackend)
            backend.database = None
            backend._spark = mock_spark

            pdf = pd.DataFrame({"col1": [1, 2]})
            mock_spark.sql.return_value = pdf
            result = await backend.execute_async("SELECT 1")

        assert isinstance(result, nw.DataFrame)
        mock_spark.sql.assert_called_once_with("SELECT 1")


def _make_spark_backend():
    """Return a SparkBackend with a mocked SparkSession and writer chain."""
    from pydatalake.backends.spark import SparkBackend

    mock_spark = MagicMock()
    mock_spark_df = MagicMock()
    mock_writer = MagicMock()
    mock_spark_df.write = mock_writer
    mock_writer.format.return_value = mock_writer
    mock_writer.mode.return_value = mock_writer
    mock_writer.option.return_value = mock_writer
    mock_writer.partitionBy.return_value = mock_writer

    backend = SparkBackend.__new__(SparkBackend)
    backend._spark = mock_spark
    return backend, mock_spark, mock_spark_df, mock_writer


class TestSparkBackendWrite:
    def test_whole_table_write(self):
        backend, mock_spark, mock_spark_df, mock_writer = _make_spark_backend()

        with patch("pydatalake.backends.spark._to_spark_df", return_value=mock_spark_df):
            backend.write(mock_spark_df, "my_schema.my_table")

        mock_writer.format.assert_called_once_with("parquet")
        mock_writer.mode.assert_called_once_with("overwrite")
        mock_writer.option.assert_any_call("spark.sql.parquet.compression.codec", "snappy")
        mock_writer.saveAsTable.assert_called_once_with("my_schema.my_table")
        mock_spark.sql.assert_called_with("REFRESH TABLE my_schema.my_table")

    def test_custom_mode(self):
        backend, mock_spark, mock_spark_df, mock_writer = _make_spark_backend()

        with patch("pydatalake.backends.spark._to_spark_df", return_value=mock_spark_df):
            backend.write(mock_spark_df, "my_schema.my_table", mode="append")

        mock_writer.mode.assert_called_once_with("append")

    def test_custom_location(self):
        backend, mock_spark, mock_spark_df, mock_writer = _make_spark_backend()

        with patch("pydatalake.backends.spark._to_spark_df", return_value=mock_spark_df):
            backend.write(mock_spark_df, "my_schema.my_table", location="s3://bucket/path")

        mock_writer.option.assert_any_call("path", "s3://bucket/path")

    def test_partitioned_write(self):
        backend, mock_spark, mock_spark_df, mock_writer = _make_spark_backend()

        with patch("pydatalake.backends.spark._to_spark_df", return_value=mock_spark_df):
            backend.write(mock_spark_df, "my_schema.my_table", partition_by=["partition_date"])

        mock_writer.partitionBy.assert_called_once_with("partition_date")

    def test_drop_partition_runs_alter_table(self):
        backend, mock_spark, mock_spark_df, mock_writer = _make_spark_backend()

        with patch("pydatalake.backends.spark._to_spark_df", return_value=mock_spark_df):
            backend.write(
                mock_spark_df,
                "my_schema.my_table",
                partition_by=["partition_date"],
                drop_partition={"partition_date": "2024-01-01"},
            )

        drop_calls = [str(c) for c in mock_spark.sql.call_args_list]
        assert any("DROP IF EXISTS PARTITION" in c for c in drop_calls)
        assert any("partition_date='2024-01-01'" in c for c in drop_calls)

    def test_drop_partition_tolerates_table_not_found(self):
        backend, mock_spark, mock_spark_df, mock_writer = _make_spark_backend()

        def sql_side_effect(query):
            if "DROP IF EXISTS" in query:
                raise Exception("TABLE_OR_VIEW_NOT_FOUND: my_table")
            return MagicMock()

        mock_spark.sql.side_effect = sql_side_effect

        with patch("pydatalake.backends.spark._to_spark_df", return_value=mock_spark_df):
            backend.write(
                mock_spark_df,
                "my_schema.my_table",
                partition_by=["partition_date"],
                drop_partition={"partition_date": "2024-01-01"},
            )

    def test_drop_partition_reraises_other_errors(self):
        backend, mock_spark, mock_spark_df, mock_writer = _make_spark_backend()

        def sql_side_effect(query):
            if "DROP IF EXISTS" in query:
                raise Exception("PERMISSION_DENIED on table")
            return MagicMock()

        mock_spark.sql.side_effect = sql_side_effect

        with patch("pydatalake.backends.spark._to_spark_df", return_value=mock_spark_df):
            with pytest.raises(Exception, match="PERMISSION_DENIED"):
                backend.write(
                    mock_spark_df,
                    "my_schema.my_table",
                    partition_by=["partition_date"],
                    drop_partition={"partition_date": "2024-01-01"},
                )


class TestToSparkDF:
    """Tests for backends.spark._to_spark_df() conversion helper."""

    def test_pyspark_df_returned_as_is(self):
        mock_spark = MagicMock()
        spark_df = MagicMock()
        spark_df.__class__.__module__ = "pyspark.sql.dataframe"

        result = _to_spark_df(spark_df, mock_spark)
        assert result is spark_df
        mock_spark.createDataFrame.assert_not_called()

    def test_pandas_df_converted(self):
        mock_spark = MagicMock()
        pdf = pd.DataFrame({"a": [1, 2]})

        _to_spark_df(pdf, mock_spark)

        mock_spark.createDataFrame.assert_called_once_with(pdf)

    def test_narwhals_lazyframe_unwrapped(self):
        mock_spark = MagicMock()
        mock_native = MagicMock()
        mock_native.__class__.__module__ = "pyspark.sql.dataframe"
        lf = nw.from_native(pd.DataFrame({"a": [1]})).lazy()

        with patch("pydatalake.backends.spark.nw.to_native", return_value=mock_native):
            result = _to_spark_df(lf, mock_spark)

        assert result is mock_native

    def test_narwhals_dataframe_converted_via_pandas(self):
        mock_spark = MagicMock()
        nw_df = nw.from_native(pd.DataFrame({"a": [1, 2]}))

        _to_spark_df(nw_df, mock_spark)

        mock_spark.createDataFrame.assert_called_once()


class TestBaseBackendWritePassthrough:
    """Backend.write() default is a no-op that logs a warning."""

    def test_non_spark_logs_warning(self, caplog):
        with patch("boto3.Session"):
            backend = AthenaBackend()

        df = pd.DataFrame({"a": [1]})
        with caplog.at_level(logging.WARNING):
            result = backend.write(df, "my_table")

        assert result is None
        assert "passthrough" in caplog.text.lower()


class TestBaseBackendColumnsDefault:
    """Backend.columns() default raises NotImplementedError (line 47)."""

    def test_columns_raises_not_implemented(self):
        # AthenaBackend overrides columns(), so use a minimal concrete subclass
        # that does NOT override columns() to hit the base implementation.
        from pydatalake.backends.base import Backend

        class _MinimalBackend(Backend):
            name = "minimal"
            target_dialect = "trino"

            def execute(self, query, **kwargs):
                raise NotImplementedError

            async def execute_async(self, query, **kwargs):
                raise NotImplementedError

        backend = _MinimalBackend()
        with pytest.raises(NotImplementedError, match="_MinimalBackend does not implement columns"):
            backend.columns("schema.table")

    def test_partition_columns_raises_not_implemented(self):
        from pydatalake.backends.base import Backend

        class _MinimalBackend(Backend):
            name = "minimal"
            target_dialect = "trino"

            def execute(self, query, **kwargs):
                raise NotImplementedError

            async def execute_async(self, query, **kwargs):
                raise NotImplementedError

        backend = _MinimalBackend()
        with pytest.raises(
            NotImplementedError, match="_MinimalBackend does not implement partition_columns"
        ):
            backend.partition_columns("schema.table")

    def test_list_databases_raises_not_implemented(self):
        from pydatalake.backends.base import Backend

        class _MinimalBackend(Backend):
            name = "minimal"
            target_dialect = "trino"

            def execute(self, query, **kwargs):
                raise NotImplementedError

            async def execute_async(self, query, **kwargs):
                raise NotImplementedError

        backend = _MinimalBackend()
        with pytest.raises(
            NotImplementedError, match="_MinimalBackend does not implement list_databases"
        ):
            backend.list_databases()

    def test_list_tables_raises_not_implemented(self):
        from pydatalake.backends.base import Backend

        class _MinimalBackend(Backend):
            name = "minimal"
            target_dialect = "trino"

            def execute(self, query, **kwargs):
                raise NotImplementedError

            async def execute_async(self, query, **kwargs):
                raise NotImplementedError

        backend = _MinimalBackend()
        with pytest.raises(
            NotImplementedError, match="_MinimalBackend does not implement list_tables"
        ):
            backend.list_tables("schema")


class TestBaseBackendColumnsFromDescribe:
    """Backend._columns_from_describe() — lines 55-67."""

    def _make_minimal_backend(self, execute_result):
        """Return a concrete backend whose execute() returns execute_result."""
        from pydatalake.backends.base import Backend

        class _DescribeBackend(Backend):
            name = "describe"
            target_dialect = "spark"

            def execute(self, query, **kwargs):
                return execute_result

            async def execute_async(self, query, **kwargs):
                raise NotImplementedError

        return _DescribeBackend()

    def test_filters_hash_rows_and_returns_pairs(self):
        # Simulate Spark DESCRIBE TABLE output: real columns + separator rows
        describe_df = pd.DataFrame(
            {
                "col_name": ["id", "name", "# col_name", "# Partition Information", "id"],
                "data_type": ["int", "string", "", "", "int"],
            }
        )
        backend = self._make_minimal_backend(nw.from_native(describe_df))

        result = backend._columns_from_describe("my_schema.my_table")

        # Separator rows (starting with '#') must be dropped; duplicates kept only first
        assert result == [("id", "int"), ("name", "string")]

    def test_no_hash_rows_passthrough(self):
        describe_df = pd.DataFrame(
            {
                "col_name": ["event_date", "user_id"],
                "data_type": ["date", "bigint"],
            }
        )
        backend = self._make_minimal_backend(nw.from_native(describe_df))

        result = backend._columns_from_describe("my_schema.events")

        assert result == [("event_date", "date"), ("user_id", "bigint")]

    def test_drops_duplicate_partition_columns(self):
        # Spark repeats partition columns after the separator block
        describe_df = pd.DataFrame(
            {
                "col_name": ["amount", "partition_date", "# col_name", "partition_date"],
                "data_type": ["decimal", "date", "", "date"],
            }
        )
        backend = self._make_minimal_backend(nw.from_native(describe_df))

        result = backend._columns_from_describe("ws.sales")

        # partition_date should appear only once (first occurrence)
        assert result == [("amount", "decimal"), ("partition_date", "date")]


class TestBaseBackendPartitionColumnsFromDescribe:
    """Backend._partition_columns_from_describe() parser behavior."""

    def _make_minimal_backend(self, execute_result):
        from pydatalake.backends.base import Backend

        class _DescribeBackend(Backend):
            name = "describe"
            target_dialect = "spark"

            def execute(self, query, **kwargs):
                return execute_result

            async def execute_async(self, query, **kwargs):
                raise NotImplementedError

        return _DescribeBackend()

    def test_returns_partition_rows_after_partition_marker(self):
        describe_df = pd.DataFrame(
            {
                "col_name": [
                    "id",
                    "amount",
                    "# Partition Information",
                    "# col_name",
                    "partition_date",
                    "tax_year",
                ],
                "data_type": ["bigint", "double", "", "", "date", "string"],
            }
        )
        backend = self._make_minimal_backend(nw.from_native(describe_df))

        result = backend._partition_columns_from_describe("my_schema.sales")

        assert result == ["partition_date", "tax_year"]

    def test_returns_empty_when_marker_absent(self):
        describe_df = pd.DataFrame(
            {
                "col_name": ["id", "name"],
                "data_type": ["bigint", "string"],
            }
        )
        backend = self._make_minimal_backend(nw.from_native(describe_df))

        result = backend._partition_columns_from_describe("my_schema.events")

        assert result == []


class TestAthenaBackendConnectionStatus:
    """_check_authentication() keeps connection status in sync."""

    @patch("pydatalake.backends.athena.save_status")
    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_saves_connected_when_already_authenticated(
        self, mock_session_cls, mock_is_auth, mock_save_status
    ):
        """When credentials are valid, status is saved as connected."""
        backend = AthenaBackend()
        backend._check_authentication()

        mock_save_status.assert_called_once_with(ATHENA, ConnectionStatus.connected)

    @patch("pydatalake.backends.athena.save_status")
    @patch("pydatalake.backends.athena.validate_credentials")
    @patch("pydatalake.backends.athena.is_authenticated", return_value=False)
    @patch("boto3.Session")
    def test_saves_connected_after_auto_auth_succeeds(
        self, mock_session_cls, mock_is_auth, mock_validate, mock_save_status
    ):
        """When auto_auth re-authenticates successfully, status is saved as connected."""
        backend = AthenaBackend(auto_auth=True)
        backend._check_authentication()

        mock_save_status.assert_called_once_with(ATHENA, ConnectionStatus.connected)

    @patch("pydatalake.backends.athena.save_status")
    @patch("pydatalake.backends.athena.is_authenticated", return_value=False)
    @patch("boto3.Session")
    def test_saves_failed_when_auto_auth_disabled(
        self, mock_session_cls, mock_is_auth, mock_save_status
    ):
        """When auto_auth=False and not authenticated, status is saved as failed."""
        backend = AthenaBackend(auto_auth=False)

        with pytest.raises(AuthenticationError):
            backend._check_authentication()

        mock_save_status.assert_called_once_with(ATHENA, ConnectionStatus.failed)

    @patch("pydatalake.backends.athena.save_status")
    @patch(
        "pydatalake.backends.athena.validate_credentials",
        side_effect=Exception("creds failed"),
    )
    @patch("pydatalake.backends.athena.is_authenticated", return_value=False)
    @patch("boto3.Session")
    def test_saves_failed_when_auto_auth_raises(
        self, mock_session_cls, mock_is_auth, mock_validate, mock_save_status
    ):
        """When auto_auth re-authentication fails, status is saved as failed."""
        backend = AthenaBackend(auto_auth=True)

        with pytest.raises(AuthenticationError):
            backend._check_authentication()

        mock_save_status.assert_called_once_with(ATHENA, ConnectionStatus.failed)


class TestAthenaBackendColumns:
    """AthenaBackend.columns() — lines 189-195."""

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_columns_returns_name_type_pairs(self, mock_session_cls, mock_is_auth):
        backend = AthenaBackend()

        # columns() calls self.execute(query) which hits awswrangler; mock execute directly
        columns_df = pd.DataFrame(
            {
                "column_name": ["id", "name", "ts"],
                "data_type": ["bigint", "varchar", "timestamp"],
            }
        )
        with patch.object(backend, "execute", return_value=nw.from_native(columns_df)):
            result = backend.columns("my_schema.events")

        assert result == [("id", "bigint"), ("name", "varchar"), ("ts", "timestamp")]

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_columns_passes_table_in_query(self, mock_session_cls, mock_is_auth):
        backend = AthenaBackend(database="test_db")

        columns_df = pd.DataFrame({"column_name": ["x"], "data_type": ["int"]})
        with patch.object(backend, "execute", return_value=nw.from_native(columns_df)) as mock_exec:
            backend.columns("analytics.pageviews")

        # The query passed to execute() should reference the table name
        executed_query = mock_exec.call_args[0][0]
        assert "pageviews" in executed_query.lower()
        assert "analytics" in executed_query.lower()


class TestAthenaBackendPartitionColumns:
    """AthenaBackend.partition_columns() Glue metadata behavior."""

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_partition_columns_returns_glue_partition_keys(self, mock_session_cls, mock_is_auth):
        session = MagicMock()
        mock_session_cls.return_value = session
        glue = MagicMock()
        session.client.return_value = glue
        glue.get_table.return_value = {
            "Table": {
                "PartitionKeys": [
                    {"Name": "partition_date", "Type": "date"},
                    {"Name": "tax_year", "Type": "string"},
                ]
            }
        }

        backend = AthenaBackend()
        result = backend.partition_columns("analytics.sales")

        assert result == ["partition_date", "tax_year"]
        glue.get_table.assert_called_once_with(DatabaseName="analytics", Name="sales")

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_partition_columns_requires_qualified_table(self, mock_session_cls, mock_is_auth):
        backend = AthenaBackend()

        with pytest.raises(ValueError, match="schema.table"):
            backend.partition_columns("sales")


# ---------------------------------------------------------------------------
# CSE_KMS fallback – _uses_cse_kms / _read_via_api / _cast_athena_types
# ---------------------------------------------------------------------------


def _make_get_work_group_response(enc_option: str) -> dict:
    """Helper to build a mock ``get_work_group`` response."""
    return {
        "WorkGroup": {
            "Configuration": {
                "ResultConfiguration": {
                    "EncryptionConfiguration": {
                        "EncryptionOption": enc_option,
                    }
                }
            }
        }
    }


def _make_query_results_page(
    columns: list[tuple[str, str]],
    rows: list[list[str | None]],
    *,
    include_header: bool = False,
    next_token: str | None = None,
) -> dict:
    """Build a mock ``get_query_results`` page."""
    col_info = [{"Name": name, "Type": typ} for name, typ in columns]
    api_rows = []
    if include_header:
        api_rows.append({"Data": [{"VarCharValue": name} for name, _ in columns]})
    for row in rows:
        api_rows.append({"Data": [{} if v is None else {"VarCharValue": v} for v in row]})
    page: dict = {
        "ResultSet": {
            "Rows": api_rows,
            "ResultSetMetadata": {"ColumnInfo": col_info},
        },
    }
    if next_token:
        page["NextToken"] = next_token
    return page


class TestUsesCseKms:
    """_uses_cse_kms detection and caching."""

    @patch("boto3.Session")
    def test_detects_cse_kms(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_client = MagicMock()
        mock_session.client.return_value = mock_client
        mock_client.get_work_group.return_value = _make_get_work_group_response("CSE_KMS")

        backend = AthenaBackend()
        assert backend._uses_cse_kms() is True

    @patch("boto3.Session")
    def test_returns_false_for_sse(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_client = MagicMock()
        mock_session.client.return_value = mock_client
        mock_client.get_work_group.return_value = _make_get_work_group_response("SSE_S3")

        backend = AthenaBackend()
        assert backend._uses_cse_kms() is False

    @patch("boto3.Session")
    def test_returns_false_on_error(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_client = MagicMock()
        mock_session.client.return_value = mock_client
        mock_client.get_work_group.side_effect = Exception("AccessDenied")

        backend = AthenaBackend()
        assert backend._uses_cse_kms() is False

    @patch("boto3.Session")
    def test_caches_result(self, mock_session_cls):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_client = MagicMock()
        mock_session.client.return_value = mock_client
        mock_client.get_work_group.return_value = _make_get_work_group_response("CSE_KMS")

        backend = AthenaBackend()
        backend._uses_cse_kms()
        backend._uses_cse_kms()
        # get_work_group called only once despite two _uses_cse_kms calls
        mock_client.get_work_group.assert_called_once()


class TestReadViaApi:
    """_read_via_api and routing from execute()."""

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_execute_routes_to_api_for_cse_kms(self, mock_session_cls, mock_is_auth):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_athena_client = MagicMock()
        mock_session.client.return_value = mock_athena_client

        backend = AthenaBackend()
        backend._cse_kms = True  # pre-cache

        page = _make_query_results_page(
            columns=[("ping", "integer")],
            rows=[["1"]],
            include_header=True,
        )
        mock_athena_client.get_query_results.return_value = page

        with patch("awswrangler.athena.start_query_execution") as mock_start:
            mock_start.return_value = {"QueryExecutionId": "abc-123"}
            result = backend.execute("SELECT 1 AS ping")

        assert isinstance(result, nw.DataFrame)
        native = result.to_native()
        assert list(native.columns) == ["ping"]
        assert native["ping"].iloc[0] == 1

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_pagination(self, mock_session_cls, mock_is_auth):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_athena_client = MagicMock()
        mock_session.client.return_value = mock_athena_client

        backend = AthenaBackend()
        backend._cse_kms = True

        page1 = _make_query_results_page(
            columns=[("id", "integer"), ("name", "varchar")],
            rows=[["1", "alice"]],
            include_header=True,
            next_token="token-2",
        )
        page2 = _make_query_results_page(
            columns=[("id", "integer"), ("name", "varchar")],
            rows=[["2", "bob"]],
            include_header=False,
        )
        mock_athena_client.get_query_results.side_effect = [page1, page2]

        with patch("awswrangler.athena.start_query_execution") as mock_start:
            mock_start.return_value = {"QueryExecutionId": "abc-456"}
            result = backend.execute("SELECT id, name FROM users")

        native = result.to_native()
        assert len(native) == 2
        assert list(native["name"]) == ["alice", "bob"]

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_null_handling(self, mock_session_cls, mock_is_auth):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session
        mock_athena_client = MagicMock()
        mock_session.client.return_value = mock_athena_client

        backend = AthenaBackend()
        backend._cse_kms = True

        page = _make_query_results_page(
            columns=[("val", "varchar")],
            rows=[["hello"], [None]],
            include_header=True,
        )
        mock_athena_client.get_query_results.return_value = page

        with patch("awswrangler.athena.start_query_execution") as mock_start:
            mock_start.return_value = {"QueryExecutionId": "abc-789"}
            result = backend.execute("SELECT val FROM t")

        native = result.to_native()
        assert native["val"].iloc[0] == "hello"
        assert native["val"].iloc[1] is None

    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    @patch("boto3.Session")
    def test_non_cse_kms_uses_existing_path(self, mock_session_cls, mock_is_auth):
        mock_session = MagicMock()
        mock_session_cls.return_value = mock_session

        backend = AthenaBackend()
        backend._cse_kms = False

        mock_df = pd.DataFrame({"x": [1]})
        with patch("awswrangler.athena.read_sql_query", return_value=mock_df) as mock_read:
            result = backend.execute("SELECT 1")

        mock_read.assert_called_once()
        assert isinstance(result, nw.DataFrame)


class TestCastAthenaTypes:
    """_cast_athena_types helper."""

    def test_integer_types(self):
        from pydatalake.backends.athena import _cast_athena_types

        df = pd.DataFrame({"a": ["1", "2"], "b": ["100", "200"]})
        result = _cast_athena_types(df, ["a", "b"], ["integer", "bigint"])
        assert result["a"].dtype.name == "Int32"
        assert result["b"].dtype.name == "Int64"

    def test_float_types(self):
        from pydatalake.backends.athena import _cast_athena_types

        df = pd.DataFrame({"x": ["1.5", "2.5"]})
        result = _cast_athena_types(df, ["x"], ["double"])
        assert result["x"].dtype.name == "Float64"

    def test_boolean_type(self):
        from pydatalake.backends.athena import _cast_athena_types

        df = pd.DataFrame({"flag": ["true", "false"]})
        result = _cast_athena_types(df, ["flag"], ["boolean"])
        assert result["flag"].dtype.name == "boolean"
        assert result["flag"].iloc[0] == True  # noqa: E712

    def test_timestamp_type(self):
        from pydatalake.backends.athena import _cast_athena_types

        df = pd.DataFrame({"ts": ["2025-01-01 00:00:00"]})
        result = _cast_athena_types(df, ["ts"], ["timestamp"])
        assert pd.api.types.is_datetime64_any_dtype(result["ts"])

    def test_varchar_unchanged(self):
        from pydatalake.backends.athena import _cast_athena_types

        df = pd.DataFrame({"s": ["hello"]})
        result = _cast_athena_types(df, ["s"], ["varchar"])
        assert result["s"].dtype == object

    def test_decimal_with_precision(self):
        from pydatalake.backends.athena import _cast_athena_types

        df = pd.DataFrame({"d": ["3.14", "2.72"]})
        result = _cast_athena_types(df, ["d"], ["decimal(10,2)"])
        assert result["d"].dtype.name == "Float64"
