"""Tests for fetcher module."""

import logging
import sys
import warnings
from unittest.mock import AsyncMock, MagicMock, patch

import narwhals as nw
import pandas as pd
import pytest

from pydatalake import DataFetcher
from pydatalake._constants import (
    DEFAULT_AWS_PROFILE,
    DEFAULT_DATA_SOURCE,
    DEFAULT_DATABASE,
    DEFAULT_REGION,
    DEFAULT_WORKGROUP,
)
from pydatalake._internal.query_tag import Caller
from pydatalake.backends.base import Backend
from pydatalake.exceptions import (
    AuthenticationError,
    MutationNotAllowedError,
    SensitiveDataAccessError,
)
from pydatalake.sql import _pii


def _make_mock_backend(target_dialect="trino", name="mock"):
    """Create a mock backend that returns narwhals DataFrames."""
    backend = MagicMock(spec=Backend)
    backend.name = name
    backend.target_dialect = target_dialect
    mock_df = pd.DataFrame({"col1": [1, 2], "col2": ["a", "b"]})
    backend.execute.return_value = nw.from_native(mock_df)
    backend.execute_async = AsyncMock(return_value=nw.from_native(mock_df))
    return backend


class TestDataFetcher:
    """Test the DataFetcher class."""

    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_init_default_params(self, mock_is_db, mock_athena_cfg, mock_dbx_cfg):
        """Test DataFetcher initialization with default parameters."""
        fetcher = DataFetcher()

        assert fetcher.database == DEFAULT_DATABASE
        assert fetcher.data_source == DEFAULT_DATA_SOURCE
        assert fetcher.workgroup == DEFAULT_WORKGROUP
        assert fetcher.aws_profile == DEFAULT_AWS_PROFILE
        assert fetcher.region == DEFAULT_REGION
        assert fetcher.auto_auth is True
        assert fetcher.sql_dialect == "spark"
        assert fetcher._backend.target_dialect == "spark"

    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("boto3.Session")
    def test_init_custom_params(self, mock_session_cls, mock_is_db, mock_athena_cfg):
        """Test DataFetcher initialization with custom parameters."""
        fetcher = DataFetcher(
            database="custom_db",
            data_source="custom_source",
            workgroup="custom_workgroup",
            aws_profile="custom_profile",
            region="eu-west-1",
            auto_auth=False,
        )

        assert fetcher.database == "custom_db"
        assert fetcher.data_source == "custom_source"
        assert fetcher.workgroup == "custom_workgroup"
        assert fetcher.aws_profile == "custom_profile"
        assert fetcher.region == "eu-west-1"
        assert fetcher.auto_auth is False

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_init_explicit_backend(self, mock_is_db):
        """Test DataFetcher with an explicit backend."""
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)
        assert fetcher._backend is backend

    @patch("pydatalake.core._fetcher.is_databricks", return_value=True)
    def test_init_databricks_auto_detect(self, mock_is_db):
        """Test auto-detection creates SparkBackend in Databricks."""
        mock_pyspark = MagicMock()
        mock_spark = MagicMock()
        mock_pyspark.sql.SparkSession.builder.getOrCreate.return_value = mock_spark

        with patch.dict(sys.modules, {"pyspark": mock_pyspark, "pyspark.sql": mock_pyspark.sql}):
            fetcher = DataFetcher()
            assert fetcher._backend.target_dialect == "spark"

    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_init_local_auto_detect(self, mock_is_db, mock_athena_cfg, mock_dbx_cfg):
        """Test auto-detection creates DatabricksSQLBackend locally."""
        fetcher = DataFetcher()
        assert fetcher._backend.target_dialect == "spark"

    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("boto3.Session")
    def test_sqlwarehouse_default_warning_on_fallback_init(
        self, mock_session, mock_is_db, mock_athena_cfg, mock_load_cfg
    ):
        """Warning is emitted when sqlwarehouse fallback is lazily created with defaults."""
        fetcher = DataFetcher(backend="athena", fallback_backend="sqlwarehouse")
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            fetcher._get_fallback_backend()

        assert any("not configured" in str(warning.message) for warning in w)

    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_athena_fallback_disabled_when_no_athena_config(
        self, mock_is_db, mock_athena_cfg, mock_dbx_cfg
    ):
        """Athena fallback auto-disables when no athena config is present."""
        fetcher = DataFetcher()
        assert fetcher._fallback_backend_spec is None

    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch(
        "pydatalake.core._fetcher._get_athena_config",
        return_value={"aws_account_id": "123", "aws_role": "r"},
    )
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_athena_fallback_kept_when_athena_configured(
        self, mock_is_db, mock_athena_cfg, mock_dbx_cfg
    ):
        """Athena fallback remains when athena config is present."""
        fetcher = DataFetcher()
        assert fetcher._fallback_backend_spec == "athena"

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_pii_query_refused_before_dispatch(self, mock_is_db):
        """An untrusted caller is refused before the backend is ever touched."""
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        with patch.object(_pii, "detect_caller", return_value=Caller.CLAUDE):
            with patch.dict("os.environ", {"PYDATALAKE_SENSITIVE_UDFS": "decrypt_ssn"}, clear=True):
                with pytest.raises(SensitiveDataAccessError):
                    fetcher.sql("SELECT decrypt_ssn(ssn) FROM t")

        backend.execute.assert_not_called()

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_pii_query_allowed_for_trusted_caller(self, mock_is_db):
        """A trusted caller reaches the backend normally."""
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        with patch.object(_pii, "detect_caller", return_value=Caller.HUMAN):
            with patch.dict("os.environ", {"PYDATALAKE_SENSITIVE_UDFS": "decrypt_ssn"}, clear=True):
                fetcher.sql("SELECT decrypt_ssn(ssn) FROM t")

        backend.execute.assert_called_once()

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_clean_query_unaffected_for_untrusted_caller(self, mock_is_db):
        """Queries without sensitive UDFs are untouched."""
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        with patch.object(_pii, "detect_caller", return_value=Caller.CLAUDE):
            with patch.dict("os.environ", {"PYDATALAKE_SENSITIVE_UDFS": "decrypt_ssn"}, clear=True):
                fetcher.sql("SELECT a FROM t")

        backend.execute.assert_called_once()


class TestSparkremoteBackend:
    """Tests for backend='sparkremote' shorthand."""

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("pydatalake.backends.dbxremote.DatabricksRemoteBackend")
    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    def test_sparkremote_uses_dbxremote_backend_locally(
        self, mock_load_config, mock_dbxremote_cls, mock_is_db
    ):
        """Locally, backend='sparkremote' uses DatabricksRemoteBackend."""
        fetcher = DataFetcher(backend="sparkremote")
        assert fetcher._backend is mock_dbxremote_cls.return_value

    @patch("pydatalake.core._fetcher.is_databricks", return_value=True)
    def test_sparkremote_uses_spark_backend_in_databricks(self, mock_is_db):
        """In Databricks, backend='sparkremote' falls back to SparkBackend."""
        mock_pyspark = MagicMock()
        mock_spark = MagicMock()
        mock_pyspark.sql.SparkSession.builder.getOrCreate.return_value = mock_spark

        with patch.dict(sys.modules, {"pyspark": mock_pyspark, "pyspark.sql": mock_pyspark.sql}):
            from pydatalake.backends.spark import SparkBackend

            fetcher = DataFetcher(backend="sparkremote")
            assert isinstance(fetcher._backend, SparkBackend)

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("pydatalake.backends.dbxremote.DatabricksRemoteBackend")
    @patch(
        "pydatalake.backends._registry._dbx_cfg_get",
        side_effect=lambda k: {"cluster_id": "config-cluster_id", "profile": "config-profile"}.get(
            k
        ),
    )
    def test_sparkremote_passes_config_to_backend(
        self, mock_cfg_get, mock_dbxremote_cls, mock_is_db
    ):
        """Config values are forwarded to DatabricksRemoteBackend."""
        DataFetcher(backend="sparkremote")

        mock_dbxremote_cls.assert_called_once_with(
            cluster_id="config-cluster_id",
            profile="config-profile",
            host=None,
        )

    @patch("pydatalake.core._fetcher._get_athena_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("boto3.Session")
    def test_athena_backend_string_locally(self, mock_session, mock_is_db, mock_athena_cfg):
        """backend='athena' creates AthenaBackend locally."""
        fetcher = DataFetcher(backend="athena")
        assert fetcher._backend.target_dialect == "trino"

    @patch("pydatalake.core._fetcher.is_databricks", return_value=True)
    def test_databricks_always_uses_spark(self, mock_is_db):
        """In Databricks, backend param is ignored — always SparkBackend."""
        mock_pyspark = MagicMock()
        mock_pyspark.sql.SparkSession.builder.getOrCreate.return_value = MagicMock()

        with patch.dict(sys.modules, {"pyspark": mock_pyspark, "pyspark.sql": mock_pyspark.sql}):
            from pydatalake.backends.spark import SparkBackend

            for b in ("athena", "sparkremote", None, _make_mock_backend()):
                fetcher = DataFetcher(backend=b)
                assert isinstance(
                    fetcher._backend, SparkBackend
                ), f"Expected SparkBackend for backend={b!r}"

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_unknown_backend_string_raises(self, mock_is_db):
        """An unknown backend string raises ValueError."""
        with pytest.raises(ValueError, match="Unknown backend string"):
            DataFetcher(backend="foo")


class TestDataFetcherAuth:
    """Test authentication-related functionality."""

    def test_authenticate_delegates_to_backend(self):
        """Test authenticate() delegates to backend."""
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)
        fetcher.authenticate()
        backend.authenticate.assert_called_once()

    def test_authenticate_failure(self):
        """Test authentication failure from backend."""
        backend = _make_mock_backend()
        backend.authenticate.side_effect = AuthenticationError("Failed")
        fetcher = DataFetcher(backend=backend)

        with pytest.raises(AuthenticationError):
            fetcher.authenticate()


class TestDataFetcherFetch:
    """Test the fetch functionality."""

    def test_fetch_success(self):
        """Test successful fetch operation."""
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        result = fetcher.fetch("SELECT * FROM test", limit=100)

        assert isinstance(result, nw.DataFrame)
        backend.execute.assert_called_once()
        call_args = backend.execute.call_args
        assert "LIMIT 100" in call_args[0][0]

    def test_fetch_with_kwargs(self):
        """Test fetch passes kwargs to backend."""
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        fetcher.fetch("SELECT * FROM test", limit=100, ctas_approach=True)

        call_kwargs = backend.execute.call_args[1]
        assert call_kwargs["ctas_approach"] is True

    def test_fetch_with_transpilation(self):
        """Test that sql_dialect triggers transpilation."""
        backend = _make_mock_backend(target_dialect="trino")
        fetcher = DataFetcher(backend=backend, sql_dialect="spark")

        fetcher.fetch("SELECT date_format(ts, 'yyyy-MM-dd') FROM t", limit=100)

        # The query should have been transpiled from spark to trino
        executed_query = backend.execute.call_args[0][0]
        assert "LIMIT 100" in executed_query

    def test_fetch_no_transpilation_without_dialect(self):
        """Test no transpilation when sql_dialect is None."""
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        fetcher.fetch("SELECT * FROM test", limit=100)

        executed_query = backend.execute.call_args[0][0]
        assert "SELECT * FROM test LIMIT 100" in executed_query

    def test_fetch_no_transpilation_same_dialect(self):
        """Test no transpilation when sql_dialect matches target."""
        backend = _make_mock_backend(target_dialect="trino")
        fetcher = DataFetcher(backend=backend, sql_dialect="trino")

        fetcher.fetch("SELECT * FROM test", limit=100)

        executed_query = backend.execute.call_args[0][0]
        assert "SELECT * FROM test LIMIT 100" in executed_query


class TestDataFetcherReadParquet:
    """Test DataFetcher.read_parquet delegation to the configured backend."""

    def test_delegates_to_backend(self):
        backend = _make_mock_backend()
        arrow_df = nw.from_native(pd.DataFrame({"col1": [1]}))
        backend.read_parquet.return_value = arrow_df
        fetcher = DataFetcher(backend=backend)

        result = fetcher.read_parquet(
            "s3://bucket/file.parquet",
            columns=["col1"],
            where="col1 > 0",
            limit=5,
        )

        assert isinstance(result, nw.DataFrame)
        backend.read_parquet.assert_called_once_with(
            "s3://bucket/file.parquet",
            columns=["col1"],
            where="col1 > 0",
            limit=5,
        )

    def test_non_duckdb_backend_raises_not_implemented(self):
        class _NoReadParquetBackend(Backend):
            name = "athena"
            target_dialect = "trino"

            def execute(self, query, **kwargs):
                raise NotImplementedError

            async def execute_async(self, query, **kwargs):
                raise NotImplementedError

        fetcher = DataFetcher(backend=_NoReadParquetBackend())

        with pytest.raises(NotImplementedError, match="cannot read raw S3 parquet"):
            fetcher.read_parquet("s3://bucket/file.parquet")

    @pytest.mark.asyncio
    async def test_read_parquet_async(self):
        backend = _make_mock_backend()
        arrow_df = nw.from_native(pd.DataFrame({"x": [1]}))
        backend.read_parquet.return_value = arrow_df
        fetcher = DataFetcher(backend=backend)

        result = await fetcher.read_parquet_async("s3://bucket/file.parquet")

        assert isinstance(result, nw.DataFrame)
        backend.read_parquet.assert_called_once()


class TestDataFetcherAsync:
    """Test the async fetch functionality."""

    @pytest.mark.asyncio
    async def test_fetch_async_success(self):
        """Test successful async fetch operation."""
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        result = await fetcher.fetch_async("SELECT * FROM test", limit=100)

        assert isinstance(result, nw.DataFrame)
        backend.execute_async.assert_called_once()

    @pytest.mark.asyncio
    async def test_fetch_async_with_transpilation(self):
        """Test async fetch with transpilation."""
        backend = _make_mock_backend(target_dialect="trino")
        fetcher = DataFetcher(backend=backend, sql_dialect="spark")

        await fetcher.fetch_async("SELECT * FROM test", limit=100)

        executed_query = backend.execute_async.call_args[0][0]
        assert "LIMIT 100" in executed_query


class TestConfigResolution:
    """Test that DataFetcher resolves params from config file."""

    @patch(
        "pydatalake.core._fetcher._get_athena_config",
        return_value={
            "database": "cfg_db",
            "data_source": "cfg_src",
            "workgroup": "cfg_wg",
            "aws_profile": "cfg_profile",
            "region": "eu-west-1",
            "aws_account_id": "111111111111",
            "aws_role": "cfg_role",
        },
    )
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("boto3.Session")
    def test_config_values_used_when_no_explicit_params(
        self, mock_session, mock_is_db, mock_athena_cfg
    ):
        """Config values are used when no explicit params passed."""
        fetcher = DataFetcher()

        assert fetcher.database == "cfg_db"
        assert fetcher.data_source == "cfg_src"
        assert fetcher.workgroup == "cfg_wg"
        assert fetcher.aws_profile == "cfg_profile"
        assert fetcher.region == "eu-west-1"
        assert fetcher.aws_account_id == "111111111111"
        assert fetcher.aws_role == "cfg_role"

    @patch(
        "pydatalake.core._fetcher._get_athena_config",
        return_value={
            "database": "cfg_db",
            "region": "eu-west-1",
        },
    )
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("boto3.Session")
    def test_explicit_params_override_config(self, mock_session, mock_is_db, mock_athena_cfg):
        """Explicit params take precedence over config values."""
        fetcher = DataFetcher(database="explicit_db", region="ap-southeast-1")

        assert fetcher.database == "explicit_db"
        assert fetcher.region == "ap-southeast-1"


class TestSessionInjection:
    """Test the injected-``session=`` path for headless Athena auth."""

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_injected_session_reaches_backend(self, mock_is_db):
        """An injected session is stored and threaded into the Athena backend verbatim."""
        injected = MagicMock()
        with patch("boto3.Session") as mock_session_cls:
            fetcher = DataFetcher(backend="athena", auto_auth=False, session=injected)
        assert fetcher.session is injected
        assert fetcher._backend.session is injected
        # boto3.Session must not be constructed when a session is injected.
        mock_session_cls.assert_not_called()

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("boto3.Session")
    def test_session_with_explicit_profile_raises(self, mock_session, mock_is_db):
        """Passing both session= and an explicit aws_profile is a ValueError."""
        with pytest.raises(ValueError, match="aws_profile"):
            DataFetcher(session=MagicMock(), aws_profile="my-profile")

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_session_without_explicit_profile_ok(self, mock_is_db):
        """session= with the default (sentinel) profile must NOT raise — the must-not-break case."""
        injected = MagicMock()
        with patch("boto3.Session"):
            fetcher = DataFetcher(backend="athena", auto_auth=False, session=injected)
        assert fetcher.aws_profile == "default"

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("boto3.Session")
    def test_positional_backend_still_binds(self, mock_session, mock_is_db):
        """`session` is keyword-only, so legacy positional args (through `backend`) are unshifted."""
        # 9 positional args: database..aws_role, then backend as the 9th.
        fetcher = DataFetcher(
            "default",
            "my_catalog",
            "primary",
            "default",
            "us-east-1",
            True,
            "000000000000",
            "my_analyst_role",
            "athena",
        )
        assert fetcher._backend.name == "athena"
        assert fetcher.session is None

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("pydatalake.backends.athena.is_authenticated", return_value=True)
    def test_no_session_constructs_boto3_session(self, mock_is_auth, mock_is_db):
        """Regression anchor: with no session=, boto3.Session is built exactly as today."""
        with patch("boto3.Session") as mock_session_cls:
            fetcher = DataFetcher(backend="athena")
        assert fetcher.session is None
        mock_session_cls.assert_called_once_with(region_name="us-east-1", profile_name="default")


class TestDataFetcherSql:
    """Test the sql() method (mirrors TestDataFetcherFetch)."""

    def test_sql_success(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        result = fetcher.sql("SELECT * FROM test", limit=100)

        assert isinstance(result, nw.DataFrame)
        backend.execute.assert_called_once()
        assert "LIMIT 100" in backend.execute.call_args[0][0]

    def test_sql_with_kwargs(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        fetcher.sql("SELECT * FROM test", limit=100, ctas_approach=True)

        assert backend.execute.call_args[1]["ctas_approach"] is True

    def test_sql_with_transpilation(self):
        backend = _make_mock_backend(target_dialect="trino")
        fetcher = DataFetcher(backend=backend, sql_dialect="spark")

        fetcher.sql("SELECT date_format(ts, 'yyyy-MM-dd') FROM t", limit=100)

        executed_query = backend.execute.call_args[0][0]
        assert "LIMIT 100" in executed_query

    def test_sql_no_transpilation_without_dialect(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        fetcher.sql("SELECT * FROM test", limit=100)

        executed_query = backend.execute.call_args[0][0]
        assert "SELECT * FROM test LIMIT 100" in executed_query


class TestDataFetcherSqlAsync:
    """Test the sql_async() method."""

    @pytest.mark.asyncio
    async def test_sql_async_success(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        result = await fetcher.sql_async("SELECT * FROM test", limit=100)

        assert isinstance(result, nw.DataFrame)
        backend.execute_async.assert_called_once()

    @pytest.mark.asyncio
    async def test_sql_async_with_transpilation(self):
        backend = _make_mock_backend(target_dialect="trino")
        fetcher = DataFetcher(backend=backend, sql_dialect="spark")

        await fetcher.sql_async("SELECT * FROM test", limit=100)

        executed_query = backend.execute_async.call_args[0][0]
        assert "LIMIT 100" in executed_query


class TestDataFetcherTable:
    """Test the table() method."""

    def test_table_basic(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        result = fetcher.table("schema.my_table")

        assert isinstance(result, nw.DataFrame)
        executed_query = backend.execute.call_args[0][0]
        assert "schema.my_table" in executed_query

    def test_table_with_columns(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        fetcher.table("schema.t", columns=["id", "name"])

        executed_query = backend.execute.call_args[0][0]
        assert "id" in executed_query
        assert "name" in executed_query

    def test_table_with_filters(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        fetcher.table("schema.t", status="active", age__gt=25)

        executed_query = backend.execute.call_args[0][0]
        assert "status = 'active'" in executed_query
        assert "age > 25" in executed_query

    def test_table_with_transpilation(self):
        backend = _make_mock_backend(target_dialect="trino")
        fetcher = DataFetcher(backend=backend, sql_dialect="spark")

        fetcher.table("schema.t", columns=["id"])

        # Query should go through transpilation pipeline
        backend.execute.assert_called_once()

    def test_table_fallback_on_access_denied(self):
        backend = _make_mock_backend()
        backend.execute.side_effect = AuthenticationError("access denied")

        fallback = _make_mock_backend(target_dialect="spark")
        fetcher = DataFetcher(backend=backend, fallback_backend=fallback)

        result = fetcher.table("schema.t")

        assert isinstance(result, nw.DataFrame)
        fallback.execute.assert_called_once()


class TestDataFetcherTableAsync:
    """Test the table_async() method."""

    @pytest.mark.asyncio
    async def test_table_async_basic(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        result = await fetcher.table_async("schema.t")

        assert isinstance(result, nw.DataFrame)
        backend.execute_async.assert_called_once()

    @pytest.mark.asyncio
    async def test_table_async_with_filters(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        await fetcher.table_async("schema.t", status="active")

        executed_query = backend.execute_async.call_args[0][0]
        assert "status = 'active'" in executed_query


class TestRandomSample:
    """Test the random_sample parameter across query methods."""

    def test_sql_random_sample_produces_order_by_rand(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        fetcher.sql("SELECT * FROM test", limit=100, random_sample=True)

        executed_query = backend.execute.call_args[0][0]
        assert "ORDER BY RAND()" in executed_query
        assert "LIMIT 100" in executed_query

    def test_sql_default_uses_plain_limit(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        fetcher.sql("SELECT * FROM test", limit=100)

        executed_query = backend.execute.call_args[0][0]
        assert "ORDER BY RAND()" not in executed_query
        assert "LIMIT 100" in executed_query

    def test_random_sample_without_limit_raises(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        with pytest.raises(ValueError, match="random_sample=True requires a limit"):
            fetcher.sql("SELECT * FROM test", limit=None, random_sample=True)

    def test_table_random_sample(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        fetcher.table("schema.t", random_sample=True, limit=50)

        executed_query = backend.execute.call_args[0][0]
        assert "ORDER BY RAND()" in executed_query
        assert "LIMIT 50" in executed_query

    @pytest.mark.asyncio
    async def test_sql_async_random_sample(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        await fetcher.sql_async("SELECT * FROM test", limit=100, random_sample=True)

        executed_query = backend.execute_async.call_args[0][0]
        assert "ORDER BY RAND()" in executed_query
        assert "LIMIT 100" in executed_query

    def test_random_sample_with_fallback(self):
        backend = _make_mock_backend()
        backend.execute.side_effect = AuthenticationError("access denied")

        fallback = _make_mock_backend(target_dialect="spark")
        fetcher = DataFetcher(backend=backend, fallback_backend=fallback)

        fetcher.sql("SELECT * FROM test", limit=100, random_sample=True)

        fallback_query = fallback.execute.call_args[0][0]
        assert "ORDER BY RAND()" in fallback_query
        assert "LIMIT 100" in fallback_query


class TestFetchDeprecation:
    """Test that fetch() and fetch_async() emit DeprecationWarning."""

    def test_fetch_warns(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        with pytest.warns(DeprecationWarning, match="use sql\\(\\) instead"):
            fetcher.fetch("SELECT 1")

    @pytest.mark.asyncio
    async def test_fetch_async_warns(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        with pytest.warns(DeprecationWarning, match="use sql_async\\(\\) instead"):
            await fetcher.fetch_async("SELECT 1")

    def test_fetch_still_works(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            result = fetcher.fetch("SELECT * FROM test", limit=100)

        assert isinstance(result, nw.DataFrame)
        backend.execute.assert_called_once()


class TestQueryCache:
    """Test disk-based parquet query cache integration."""

    def test_cache_hit_skips_backend(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend, query_cache_seconds=300)

        fetcher.sql("SELECT * FROM test", limit=100)
        fetcher.sql("SELECT * FROM test", limit=100)

        backend.execute.assert_called_once()

    def test_cache_miss_on_different_queries(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend, query_cache_seconds=300)

        fetcher.sql("SELECT * FROM test", limit=100)
        fetcher.sql("SELECT * FROM other", limit=100)

        assert backend.execute.call_count == 2

    def test_cache_disabled_with_none(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        fetcher.sql("SELECT * FROM test", limit=100)
        fetcher.sql("SELECT * FROM test", limit=100)

        assert backend.execute.call_count == 2

    def test_random_sample_bypasses_cache(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend, query_cache_seconds=300)

        fetcher.sql("SELECT * FROM test", limit=100, random_sample=True)
        fetcher.sql("SELECT * FROM test", limit=100, random_sample=True)

        assert backend.execute.call_count == 2

    def test_clear_cache_forces_reexecution(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend, query_cache_seconds=300)

        fetcher.sql("SELECT * FROM test", limit=100)
        fetcher.clear_cache()
        fetcher.sql("SELECT * FROM test", limit=100)

        assert backend.execute.call_count == 2

    @pytest.mark.asyncio
    async def test_async_cache_hit(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend, query_cache_seconds=300)

        await fetcher.sql_async("SELECT * FROM test", limit=100)
        await fetcher.sql_async("SELECT * FROM test", limit=100)

        backend.execute_async.assert_called_once()

    def test_cache_returns_correct_data(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend, query_cache_seconds=300)

        result1 = fetcher.sql("SELECT * FROM test", limit=100)
        result2 = fetcher.sql("SELECT * FROM test", limit=100)

        assert result1.shape == result2.shape
        assert result1.columns == result2.columns


class TestDataFetcherMutationBlocking:
    """Test that DataFetcher blocks mutation queries."""

    def _make_fetcher(self):
        """Create a DataFetcher with a mock backend, bypassing real init."""
        fetcher = object.__new__(DataFetcher)
        backend = _make_mock_backend()
        fetcher._backend = backend
        fetcher._fallback_backend_spec = None
        fetcher._fallback_backend = None
        fetcher._is_databricks = False
        fetcher.sql_dialect = None
        fetcher._query_cache_seconds = 0
        fetcher._query_cache_dir = None
        return fetcher

    def test_select_allowed(self):
        fetcher = self._make_fetcher()
        fetcher.sql("SELECT * FROM my_table")  # should not raise

    def test_create_blocked(self):
        fetcher = self._make_fetcher()
        with pytest.raises(MutationNotAllowedError, match="CREATE"):
            fetcher.sql("CREATE TABLE t (id INT)")

    def test_drop_blocked(self):
        fetcher = self._make_fetcher()
        with pytest.raises(MutationNotAllowedError, match="DROP"):
            fetcher.sql("DROP TABLE t")

    def test_insert_blocked(self):
        fetcher = self._make_fetcher()
        with pytest.raises(MutationNotAllowedError, match="INSERT"):
            fetcher.sql("INSERT INTO t VALUES (1)")

    def test_delete_blocked(self):
        fetcher = self._make_fetcher()
        with pytest.raises(MutationNotAllowedError, match="DELETE"):
            fetcher.sql("DELETE FROM t WHERE id = 1")


class TestExecutionMetadata:
    """Test last_backend_name and last_cache_hit properties."""

    def test_last_backend_name_after_sql(self):
        backend = _make_mock_backend(name="athena")
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)
        fetcher.sql("SELECT 1")
        assert fetcher.last_backend_name == "athena"

    def test_last_cache_hit_false_on_miss(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)
        fetcher.sql("SELECT 1")
        assert fetcher.last_cache_hit is False

    def test_last_cache_hit_true_on_hit(self):
        backend = _make_mock_backend()
        fetcher = DataFetcher(backend=backend, query_cache_seconds=300)
        fetcher.sql("SELECT * FROM test", limit=100)
        fetcher.sql("SELECT * FROM test", limit=100)
        assert fetcher.last_cache_hit is True
        assert fetcher.last_backend_name == "cache"

    def test_last_backend_name_reflects_fallback(self):
        primary = _make_mock_backend(name="athena")
        primary.execute.side_effect = AuthenticationError("expired")
        fallback = _make_mock_backend(target_dialect="spark", name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)
        fetcher.sql("SELECT 1")
        assert fetcher.last_backend_name == "sqlwarehouse"

    def test_fallback_emits_user_warning(self):
        primary = _make_mock_backend(name="athena")
        primary.execute.side_effect = AuthenticationError("expired")
        fallback = _make_mock_backend(target_dialect="spark", name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            fetcher.sql("SELECT 1")
        assert len(w) == 1
        assert "fell back from 'athena' to 'sqlwarehouse'" in str(w[0].message)


class TestDataFetcherLogMessages:
    """Test that DataFetcher emits INFO logs at phase boundaries."""

    _LOGGER_NAME = "pydatalake.core._fetcher"

    def test_logs_execute_phases(self, caplog):
        backend = _make_mock_backend(name="athena")
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        with caplog.at_level(logging.INFO, logger=self._LOGGER_NAME):
            fetcher.sql("SELECT 1")

        messages = [r.message for r in caplog.records]
        assert any("Executing on athena" in m for m in messages)

    def test_logs_cache_hit(self, caplog):
        backend = _make_mock_backend(name="athena")
        fetcher = DataFetcher(backend=backend, query_cache_seconds=300)
        fetcher.sql("SELECT * FROM t", limit=10)

        with caplog.at_level(logging.INFO, logger=self._LOGGER_NAME):
            fetcher.sql("SELECT * FROM t", limit=10)

        messages = [r.message for r in caplog.records]
        assert any("Cache hit" in m for m in messages)

    def test_logs_fallback(self, caplog):
        primary = _make_mock_backend(name="athena")
        primary.execute.side_effect = AuthenticationError("expired")
        fallback = _make_mock_backend(target_dialect="spark", name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        with caplog.at_level(logging.INFO, logger=self._LOGGER_NAME):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                fetcher.sql("SELECT 1")

        messages = [r.message for r in caplog.records]
        assert any("Falling back to sqlwarehouse" in m for m in messages)


class TestDataFetcherColumns:
    """Test the columns() method."""

    def _make_columns_backend(self, columns_result, name="mock"):
        """Create a mock backend with a columns() return value."""
        backend = MagicMock(spec=Backend)
        backend.name = name
        backend.columns.return_value = columns_result
        return backend

    def test_columns_basic(self):
        backend = self._make_columns_backend([("id", "int"), ("name", "string"), ("age", "int")])
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        result = fetcher.columns("my_schema.my_table")

        assert result == ["id", "name", "age"]
        backend.columns.assert_called_once_with("my_schema.my_table")

    def test_columns_with_types(self):
        backend = self._make_columns_backend([("id", "bigint"), ("name", "string")])
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        result = fetcher.columns("my_schema.my_table", include_types=True)

        assert result == [("id", "bigint"), ("name", "string")]

    def test_columns_empty_result_triggers_fallback(self):
        primary = self._make_columns_backend([], name="athena")
        fallback = self._make_columns_backend(
            [("id", "int"), ("name", "string")], name="sqlwarehouse"
        )
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        result = fetcher.columns("my_schema.my_table")

        assert result == ["id", "name"]
        fallback.columns.assert_called_once_with("my_schema.my_table")

    def test_columns_no_fallback_when_disabled(self):
        primary = self._make_columns_backend([], name="athena")
        fetcher = DataFetcher(backend=primary, fallback_backend=None, query_cache_seconds=None)

        result = fetcher.columns("my_schema.my_table")

        assert result == []

    def test_columns_no_fallback_when_primary_has_results(self):
        primary = self._make_columns_backend([("id", "int")], name="athena")
        fallback = self._make_columns_backend(
            [("id", "int"), ("name", "string")], name="sqlwarehouse"
        )
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        result = fetcher.columns("my_schema.my_table")

        assert result == ["id"]
        fallback.columns.assert_not_called()

    @pytest.mark.asyncio
    async def test_columns_async_basic(self):
        backend = self._make_columns_backend([("id", "int"), ("name", "string")])
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        result = await fetcher.columns_async("my_schema.my_table")

        assert result == ["id", "name"]

    @pytest.mark.asyncio
    async def test_columns_async_empty_triggers_fallback(self):
        primary = self._make_columns_backend([], name="athena")
        fallback = self._make_columns_backend([("id", "int")], name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        result = await fetcher.columns_async("my_schema.my_table")

        assert result == ["id"]
        fallback.columns.assert_called_once()

    def test_columns_retriable_error_falls_back_and_uses_fallback(self):
        # Lines 724-729: when primary.columns() raises a retriable error (AuthenticationError)
        # and a fallback exists, the warning is logged and the fallback is used.
        primary = MagicMock(spec=Backend)
        primary.name = "athena"
        primary.columns.side_effect = AuthenticationError("token expired")

        fallback = self._make_columns_backend(
            [("id", "int"), ("name", "string")], name="sqlwarehouse"
        )
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        result = fetcher.columns("my_schema.my_table")

        assert result == ["id", "name"]
        fallback.columns.assert_called_once_with("my_schema.my_table")

    def test_columns_retriable_error_no_fallback_reraises(self):
        # Lines 728-729: retriable error with no fallback must propagate.
        primary = MagicMock(spec=Backend)
        primary.name = "athena"
        primary.columns.side_effect = AuthenticationError("token expired")

        fetcher = DataFetcher(backend=primary, fallback_backend=None, query_cache_seconds=None)

        with pytest.raises(AuthenticationError, match="token expired"):
            fetcher.columns("my_schema.my_table")

    def test_columns_non_retriable_error_always_reraises(self):
        # Lines 728-729: non-retriable errors (e.g. RuntimeError) must propagate even
        # when a fallback backend is configured.
        primary = MagicMock(spec=Backend)
        primary.name = "athena"
        primary.columns.side_effect = RuntimeError("syntax error in query")

        fallback = self._make_columns_backend([("id", "int")], name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        with pytest.raises(RuntimeError, match="syntax error in query"):
            fetcher.columns("my_schema.my_table")


class TestDataFetcherPartitionColumns:
    """Test the partition_columns() method."""

    def _make_partition_backend(self, partition_result, name="mock"):
        backend = MagicMock(spec=Backend)
        backend.name = name
        backend.partition_columns.return_value = partition_result
        return backend

    def test_partition_columns_basic(self):
        backend = self._make_partition_backend(["partition_date", "tax_year"])
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        result = fetcher.partition_columns("my_schema.my_table")

        assert result == ["partition_date", "tax_year"]
        backend.partition_columns.assert_called_once_with("my_schema.my_table")

    def test_partition_columns_empty_result_does_not_trigger_fallback(self):
        primary = self._make_partition_backend([], name="duckdb")
        fallback = self._make_partition_backend(["partition_date"], name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        result = fetcher.partition_columns("my_schema.my_table")

        assert result == []
        fallback.partition_columns.assert_not_called()

    def test_partition_columns_no_fallback_when_disabled(self):
        primary = self._make_partition_backend([], name="duckdb")
        fetcher = DataFetcher(backend=primary, fallback_backend=None, query_cache_seconds=None)

        result = fetcher.partition_columns("my_schema.my_table")

        assert result == []

    @pytest.mark.asyncio
    async def test_partition_columns_async_basic(self):
        backend = self._make_partition_backend(["partition_date"])
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        result = await fetcher.partition_columns_async("my_schema.my_table")

        assert result == ["partition_date"]

    def test_partition_columns_retriable_error_falls_back(self):
        primary = MagicMock(spec=Backend)
        primary.name = "duckdb"
        primary.partition_columns.side_effect = AuthenticationError("token expired")

        fallback = self._make_partition_backend(["partition_date"], name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        result = fetcher.partition_columns("my_schema.my_table")

        assert result == ["partition_date"]
        fallback.partition_columns.assert_called_once_with("my_schema.my_table")

    def test_partition_columns_non_retriable_error_reraises(self):
        primary = MagicMock(spec=Backend)
        primary.name = "duckdb"
        primary.partition_columns.side_effect = RuntimeError("bad metadata call")
        fallback = self._make_partition_backend(["partition_date"], name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        with pytest.raises(RuntimeError, match="bad metadata call"):
            fetcher.partition_columns("my_schema.my_table")


class TestDataFetcherListDatabases:
    """Test the list_databases() method."""

    def _make_backend(self, databases, name="bigquery"):
        backend = MagicMock(spec=Backend)
        backend.name = name
        backend.list_databases.return_value = databases
        return backend

    def test_list_databases_basic(self):
        backend = self._make_backend(["analytics", "my_dataset"])
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        result = fetcher.list_databases()

        assert result == ["analytics", "my_dataset"]
        backend.list_databases.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_list_databases_async_basic(self):
        backend = self._make_backend(["my_dataset"])
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        result = await fetcher.list_databases_async()

        assert result == ["my_dataset"]

    def test_list_databases_retriable_error_falls_back(self):
        primary = MagicMock(spec=Backend)
        primary.name = "bigquery"
        primary.list_databases.side_effect = AuthenticationError("token expired")
        fallback = self._make_backend(["my_dataset"], name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        result = fetcher.list_databases()

        assert result == ["my_dataset"]
        fallback.list_databases.assert_called_once_with()

    def test_list_databases_non_retriable_error_reraises(self):
        primary = MagicMock(spec=Backend)
        primary.name = "bigquery"
        primary.list_databases.side_effect = NotImplementedError("nope")
        fallback = self._make_backend(["my_dataset"], name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        with pytest.raises(NotImplementedError, match="nope"):
            fetcher.list_databases()


class TestDataFetcherListTables:
    """Test the list_tables() method."""

    def _make_backend(self, tables, name="bigquery"):
        backend = MagicMock(spec=Backend)
        backend.name = name
        backend.list_tables.return_value = tables
        return backend

    def test_list_tables_basic(self):
        backend = self._make_backend(["daily_mau", "events"])
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        result = fetcher.list_tables("my_dataset")

        assert result == ["daily_mau", "events"]
        backend.list_tables.assert_called_once_with("my_dataset")

    @pytest.mark.asyncio
    async def test_list_tables_async_basic(self):
        backend = self._make_backend(["daily_mau"])
        fetcher = DataFetcher(backend=backend, query_cache_seconds=None)

        result = await fetcher.list_tables_async("my_dataset")

        assert result == ["daily_mau"]

    def test_list_tables_retriable_error_falls_back(self):
        primary = MagicMock(spec=Backend)
        primary.name = "bigquery"
        primary.list_tables.side_effect = AuthenticationError("token expired")
        fallback = self._make_backend(["daily_mau"], name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        result = fetcher.list_tables("my_dataset")

        assert result == ["daily_mau"]
        fallback.list_tables.assert_called_once_with("my_dataset")

    def test_list_tables_non_retriable_error_reraises(self):
        primary = MagicMock(spec=Backend)
        primary.name = "bigquery"
        primary.list_tables.side_effect = RuntimeError("bad dataset")
        fallback = self._make_backend(["daily_mau"], name="sqlwarehouse")
        fetcher = DataFetcher(backend=primary, fallback_backend=fallback, query_cache_seconds=None)

        with pytest.raises(RuntimeError, match="bad dataset"):
            fetcher.list_tables("my_dataset")


class TestDataFetcherDescribe:
    """Test the describe() method."""

    def setup_method(self):
        self.backend = _make_mock_backend()
        self.fetcher = DataFetcher(backend=self.backend)

    def test_describe_executes_describe_sql(self):
        self.fetcher.describe("my_schema.my_table")

        executed_query = self.backend.execute.call_args[0][0]
        assert "DESCRIBE my_schema.my_table" in executed_query

    def test_describe_no_limit_appended(self):
        self.fetcher.describe("my_schema.my_table")

        executed_query = self.backend.execute.call_args[0][0]
        assert "LIMIT" not in executed_query.upper()

    def test_describe_returns_dataframe(self):
        result = self.fetcher.describe("my_schema.my_table")

        assert isinstance(result, nw.DataFrame)


# ---------------------------------------------------------------------------
# BigQuery backend wiring
# ---------------------------------------------------------------------------


def _mock_bq(monkeypatch):
    monkeypatch.setitem(sys.modules, "google", MagicMock())
    monkeypatch.setitem(sys.modules, "google.cloud", MagicMock())
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", MagicMock())


def test_bigquery_backend_no_fallback_by_default(monkeypatch):
    _mock_bq(monkeypatch)
    from pydatalake.core._fetcher import DataFetcher

    fetcher = DataFetcher(backend="bigquery")
    assert fetcher._fallback_backend_spec is None
    assert fetcher._backend.name == "bigquery"


def test_bigquery_instance_also_disables_fallback(monkeypatch):
    """Passing a BigQueryBackend *instance* must disable the athena fallback too.

    Guards against cross-cloud fallback when the primary is supplied as an
    instance rather than the ``"bigquery"`` string.
    """
    _mock_bq(monkeypatch)
    from pydatalake.backends.bigquery import BigQueryBackend
    from pydatalake.core._fetcher import DataFetcher

    fetcher = DataFetcher(backend=BigQueryBackend(project="p"))
    assert fetcher._fallback_backend_spec is None
    assert fetcher._backend.name == "bigquery"


def test_bigquery_project_resolves_default(monkeypatch):
    _mock_bq(monkeypatch)
    from pydatalake._constants import DEFAULT_BIGQUERY_PROJECT
    from pydatalake.core._fetcher import DataFetcher

    fetcher = DataFetcher(backend="bigquery")
    assert fetcher._bigquery_project == DEFAULT_BIGQUERY_PROJECT


def test_bigquery_project_explicit_override(monkeypatch):
    _mock_bq(monkeypatch)
    from pydatalake.core._fetcher import DataFetcher

    fetcher = DataFetcher(backend="bigquery", bigquery_project="my-proj")
    assert fetcher._bigquery_project == "my-proj"


def test_default_fetcher_unchanged(monkeypatch):
    # Regression guard: defaults must not move.
    from pydatalake.core._fetcher import DataFetcher

    monkeypatch.setattr("pydatalake.core._fetcher.is_databricks", lambda: False)
    import inspect

    sig = inspect.signature(DataFetcher.__init__)
    assert sig.parameters["backend"].default == "sqlwarehouse"
    assert sig.parameters["fallback_backend"].default == "athena"
    assert sig.parameters["sql_dialect"].default == "spark"
