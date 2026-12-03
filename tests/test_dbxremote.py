"""Tests for DatabricksRemoteBackend and DataFetcher fallback logic."""

from unittest.mock import AsyncMock, MagicMock, patch

import narwhals as nw
import pandas as pd
import pytest

from pydatalake.backends.base import Backend
from pydatalake.backends.dbxremote import DatabricksRemoteBackend
from pydatalake.core._fetcher import DataFetcher, _is_access_denied_error
from pydatalake.dbx._sql import DatabricksSQLExecutor
from pydatalake.exceptions import AuthenticationError

# --- _is_access_denied_error tests ---


class TestIsAthenaAccessError:
    def test_client_error_access_denied(self):
        exc = type("ClientError", (Exception,), {})()
        exc.response = {"Error": {"Code": "AccessDeniedException"}}
        assert _is_access_denied_error(exc) is True

    def test_client_error_access_denied_short(self):
        exc = type("ClientError", (Exception,), {})()
        exc.response = {"Error": {"Code": "AccessDenied"}}
        assert _is_access_denied_error(exc) is True

    def test_client_error_other_code(self):
        exc = type("ClientError", (Exception,), {})()
        exc.response = {"Error": {"Code": "InvalidRequestException"}}
        assert _is_access_denied_error(exc) is False

    def test_generic_access_denied_message(self):
        exc = Exception("An error occurred: Access Denied for table foo")
        assert _is_access_denied_error(exc) is True

    def test_generic_not_authorized_message(self):
        exc = Exception("User is not authorized to perform this action")
        assert _is_access_denied_error(exc) is True

    def test_permission_denied_delta_lake(self):
        exc = Exception("PERMISSION_DENIED: Cannot query Delta Lake table 'schema.table'")
        assert _is_access_denied_error(exc) is True

    def test_unrelated_error(self):
        exc = Exception("Connection timeout")
        assert _is_access_denied_error(exc) is False


# --- DatabricksRemoteBackend tests ---


class TestDatabricksRemoteBackend:
    def test_execute_returns_narwhals(self):
        mock_executor = MagicMock()
        mock_executor.run_sql.return_value = pd.DataFrame({"a": [1, 2], "b": [3, 4]})

        backend = DatabricksRemoteBackend.__new__(DatabricksRemoteBackend)
        backend._executor = mock_executor

        result = backend.execute("SELECT * FROM test")
        assert isinstance(result, nw.DataFrame)
        mock_executor.run_sql.assert_called_once_with(
            "SELECT * FROM test", max_rows=100000, timeout=600
        )

    def test_execute_custom_max_rows(self):
        mock_executor = MagicMock()
        mock_executor.run_sql.return_value = pd.DataFrame({"a": [1]})

        backend = DatabricksRemoteBackend.__new__(DatabricksRemoteBackend)
        backend._executor = mock_executor

        backend.execute("SELECT 1", max_rows=500, timeout_seconds=30)
        mock_executor.run_sql.assert_called_once_with("SELECT 1", max_rows=500, timeout=30)

    def test_target_dialect_is_spark(self):
        assert DatabricksRemoteBackend.target_dialect == "spark"

    def test_import_error_when_sdk_missing(self):
        with patch.dict("sys.modules", {"databricks": None, "databricks.sdk": None}):
            with patch("pydatalake.dbx._sql._config") as mock_config:
                mock_config.get.return_value = None

                from pydatalake.backends.dbxremote import (
                    DatabricksRemoteBackend,
                )

                with pytest.raises(ImportError, match="databricks-sdk is required"):
                    DatabricksRemoteBackend(cluster_id="test")

    def test_close_delegates(self):
        mock_executor = MagicMock()
        backend = DatabricksRemoteBackend.__new__(DatabricksRemoteBackend)
        backend._executor = mock_executor

        backend.close()
        mock_executor.close.assert_called_once()

    def test_host_forwarded_to_executor(self):
        """host is forwarded from DatabricksRemoteBackend to DatabricksSQLExecutor."""
        with patch.object(DatabricksSQLExecutor, "__init__", return_value=None) as mock_init:
            DatabricksRemoteBackend(
                cluster_id="c1", profile="p1", host="https://myhost.example.com"
            )

        assert mock_init.call_count == 1
        assert mock_init.call_args.kwargs == {
            "cluster_id": "c1",
            "profile": "p1",
            "host": "https://myhost.example.com",
        }


# --- DataFetcher fallback tests ---
# These tests bypass backend init by providing a mock backend directly.


def _make_access_denied_error():
    """Create a mock ClientError with AccessDeniedException."""
    exc = type("ClientError", (Exception,), {})()
    exc.response = {"Error": {"Code": "AccessDeniedException"}}
    return exc


def _setup_fetcher_with_fallback(
    primary_side_effect=None,
    primary_return=None,
    fallback_return=None,
    fallback_backend_spec="sqlwarehouse",
    primary_dialect="trino",
    sql_dialect=None,
    dbx_cluster_id=None,
    dbx_profile=None,
    dbx_host=None,
    sql_server_hostname=None,
    sql_http_path=None,
):
    """Create a DataFetcher with mocked primary and fallback backends."""
    mock_primary = MagicMock(spec=Backend)
    mock_primary.name = "athena"
    mock_primary.target_dialect = primary_dialect
    if primary_side_effect:
        mock_primary.execute.side_effect = primary_side_effect
        mock_primary.execute_async.side_effect = primary_side_effect
    elif primary_return is not None:
        mock_primary.execute.return_value = primary_return
        mock_primary.execute_async = AsyncMock(return_value=primary_return)

    fetcher = DataFetcher.__new__(DataFetcher)
    fetcher.database = "analytics"
    fetcher.data_source = "AwsDataCatalog"
    fetcher.workgroup = "primary"
    fetcher.aws_profile = "default"
    fetcher.region = "us-west-2"
    fetcher.auto_auth = True
    fetcher.aws_account_id = "000000000000"
    fetcher.aws_role = "my_analyst_role"
    fetcher.sql_dialect = sql_dialect
    fetcher._fallback_backend_spec = fallback_backend_spec
    fetcher._backend = mock_primary
    fetcher._fallback_backend = None
    fetcher._dbx_cluster_id = dbx_cluster_id
    fetcher._dbx_profile = dbx_profile
    fetcher._dbx_host = dbx_host
    fetcher._sql_server_hostname = sql_server_hostname
    fetcher._sql_http_path = sql_http_path
    fetcher._query_cache_seconds = None
    fetcher._query_cache_dir = None
    fetcher._is_databricks = False
    fetcher._last_backend_name = None
    fetcher._last_cache_hit = False

    mock_fallback = None
    if fallback_return is not None:
        mock_fallback = MagicMock(spec=Backend)
        mock_fallback.name = "sqlwarehouse"
        mock_fallback.target_dialect = "spark"
        mock_fallback.execute.return_value = fallback_return
        mock_fallback.execute_async = AsyncMock(return_value=fallback_return)
        fetcher._fallback_backend = mock_fallback

    return fetcher, mock_primary, mock_fallback


class TestDataFetcherFallback:
    def test_fallback_on_access_denied(self):
        fallback_df = nw.from_native(pd.DataFrame({"x": [42]}))
        fetcher, mock_primary, mock_fallback = _setup_fetcher_with_fallback(
            primary_side_effect=_make_access_denied_error(),
            fallback_return=fallback_df,
        )

        result = fetcher.fetch("SELECT * FROM restricted_table")
        assert isinstance(result, nw.DataFrame)
        mock_primary.execute.assert_called_once()
        mock_fallback.execute.assert_called_once()

    def test_fallback_on_authentication_error(self):
        fallback_df = nw.from_native(pd.DataFrame({"x": [42]}))
        fetcher, mock_primary, mock_fallback = _setup_fetcher_with_fallback(
            primary_side_effect=AuthenticationError("AWS credentials are expired"),
            fallback_return=fallback_df,
        )

        result = fetcher.fetch("SELECT * FROM t")
        assert isinstance(result, nw.DataFrame)
        mock_primary.execute.assert_called_once()
        mock_fallback.execute.assert_called_once()

    def test_no_fallback_on_other_errors(self):
        fetcher, _, _ = _setup_fetcher_with_fallback(
            primary_side_effect=RuntimeError("timeout"),
        )

        with pytest.raises(RuntimeError, match="timeout"):
            fetcher.fetch("SELECT 1")

    def test_fallback_disabled(self):
        fetcher, _, _ = _setup_fetcher_with_fallback(
            primary_side_effect=_make_access_denied_error(),
            fallback_backend_spec=None,
        )

        with pytest.raises(Exception):
            fetcher.fetch("SELECT 1")

    def test_no_fallback_when_primary_succeeds(self):
        primary_df = nw.from_native(pd.DataFrame({"a": [1]}))
        fetcher, mock_primary, _ = _setup_fetcher_with_fallback(
            primary_return=primary_df,
        )

        result = fetcher.fetch("SELECT 1")
        assert isinstance(result, nw.DataFrame)
        assert fetcher._fallback_backend is None

    def test_fallback_triggers_for_any_primary_backend(self):
        """Fallback should trigger for any primary backend, not just Athena."""
        fallback_df = nw.from_native(pd.DataFrame({"x": [42]}))
        fetcher, _, mock_fallback = _setup_fetcher_with_fallback(
            primary_side_effect=_make_access_denied_error(),
            fallback_return=fallback_df,
            primary_dialect="spark",
        )
        mock_fallback.target_dialect = "trino"

        result = fetcher.fetch("SELECT 1")
        assert isinstance(result, nw.DataFrame)
        mock_fallback.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_fallback_async(self):
        fallback_df = nw.from_native(pd.DataFrame({"x": [1]}))
        fetcher, mock_primary, mock_fallback = _setup_fetcher_with_fallback(
            primary_side_effect=_make_access_denied_error(),
            fallback_return=fallback_df,
        )

        result = await fetcher.fetch_async("SELECT * FROM restricted")
        assert isinstance(result, nw.DataFrame)
        mock_fallback.execute_async.assert_called_once()

    def test_fallback_query_transpiled_to_spark(self):
        """When falling back, the query should be transpiled to Spark dialect."""
        fallback_df = nw.from_native(pd.DataFrame({"x": [1]}))
        fetcher, _, mock_fallback = _setup_fetcher_with_fallback(
            primary_side_effect=_make_access_denied_error(),
            fallback_return=fallback_df,
            sql_dialect="trino",
        )

        fetcher.fetch("SELECT CAST(x AS VARCHAR) FROM t", limit=100)

        sent_query = mock_fallback.execute.call_args[0][0]
        # sqlglot converts VARCHAR -> TEXT/STRING for spark, and LIMIT should be present
        assert "LIMIT 100" in sent_query

    def test_fallback_lazy_init(self):
        """Fallback backend should not be created until needed."""
        primary_df = nw.from_native(pd.DataFrame({"a": [1]}))
        fetcher, _, _ = _setup_fetcher_with_fallback(primary_return=primary_df)
        assert fetcher._fallback_backend is None

    @patch(
        "pydatalake.core._fetcher._get_athena_config",
        return_value={"aws_account_id": "123", "aws_role": "r"},
    )
    def test_fallback_default_enabled(self, _mock_athena_cfg):
        """fallback_backend should default to 'athena' when athena is configured."""
        mock_backend = MagicMock(spec=Backend)
        mock_backend.target_dialect = "trino"
        fetcher = DataFetcher(backend=mock_backend)
        assert fetcher._fallback_backend_spec == "athena"


class TestDataFetcherDbxParams:
    def test_explicit_dbx_params_stored(self):
        """dbx_cluster_id, dbx_profile, dbx_host are stored as private attrs."""
        mock_backend = MagicMock(spec=Backend)
        mock_backend.target_dialect = "trino"
        fetcher = DataFetcher(
            backend=mock_backend,
            dbx_cluster_id="my-cluster",
            dbx_profile="my-profile",
            dbx_host="https://my.host",
        )
        assert fetcher._dbx_cluster_id == "my-cluster"
        assert fetcher._dbx_profile == "my-profile"
        assert fetcher._dbx_host == "https://my.host"

    def test_explicit_sql_params_stored(self):
        """sql_server_hostname, sql_http_path are stored as private attrs."""
        mock_backend = MagicMock(spec=Backend)
        mock_backend.target_dialect = "trino"
        fetcher = DataFetcher(
            backend=mock_backend,
            sql_server_hostname="my.host.com",
            sql_http_path="/sql/1.0/warehouses/wh1",
        )
        assert fetcher._sql_server_hostname == "my.host.com"
        assert fetcher._sql_http_path == "/sql/1.0/warehouses/wh1"

    def test_explicit_params_default_to_none(self):
        """All override params default to None when not provided."""
        mock_backend = MagicMock(spec=Backend)
        mock_backend.target_dialect = "trino"
        fetcher = DataFetcher(backend=mock_backend)
        assert fetcher._dbx_cluster_id is None
        assert fetcher._dbx_profile is None
        assert fetcher._dbx_host is None
        assert fetcher._sql_server_hostname is None
        assert fetcher._sql_http_path is None

    def test_explicit_sql_params_override_config_in_fallback(self):
        """Explicit sql params override config values in _get_fallback_backend."""
        fetcher, _, _ = _setup_fetcher_with_fallback(
            sql_server_hostname="explicit.host.com",
            sql_http_path="/sql/1.0/warehouses/explicit-wh",
        )

        mock_backend_cls = MagicMock(return_value=MagicMock(spec=Backend))
        with patch("pydatalake.backends.dbxsql.DatabricksSQLBackend", mock_backend_cls):
            with patch(
                "pydatalake.backends._registry._dbx_load_config",
                return_value={
                    "databricks_sql": {
                        "server_hostname": "config.host.com",
                        "http_path": "/sql/1.0/warehouses/config-wh",
                    },
                    "databricks": {"profile": "my-profile"},
                },
            ):
                fetcher._get_fallback_backend()

        mock_backend_cls.assert_called_once_with(
            server_hostname="explicit.host.com",
            http_path="/sql/1.0/warehouses/explicit-wh",
            profile="my-profile",
            catalog=None,
            schema=None,
        )

    def test_none_sql_params_fall_through_to_config(self):
        """None sql params fall through to config values."""
        fetcher, _, _ = _setup_fetcher_with_fallback(
            sql_server_hostname=None,
            sql_http_path=None,
        )

        mock_backend_cls = MagicMock(return_value=MagicMock(spec=Backend))
        with patch("pydatalake.backends.dbxsql.DatabricksSQLBackend", mock_backend_cls):
            with patch(
                "pydatalake.backends._registry._dbx_load_config",
                return_value={
                    "databricks_sql": {
                        "server_hostname": "config.host.com",
                        "http_path": "/sql/1.0/warehouses/config-wh",
                    },
                    "databricks": {"profile": "config-profile"},
                },
            ):
                fetcher._get_fallback_backend()

        mock_backend_cls.assert_called_once_with(
            server_hostname="config.host.com",
            http_path="/sql/1.0/warehouses/config-wh",
            profile="config-profile",
            catalog=None,
            schema=None,
        )


class TestDataFetcherFallbackErrorChaining:
    def test_fallback_failure_re_raises_original_error(self):
        """When fallback backend raises, the original error is re-raised."""
        original_error = _make_access_denied_error()
        fetcher, _, _ = _setup_fetcher_with_fallback(
            primary_side_effect=original_error,
        )

        fallback_backend = MagicMock(spec=Backend)
        fallback_backend.name = "mock_fallback"
        fallback_backend.target_dialect = "spark"
        fallback_backend.execute.side_effect = ValueError("No cluster_id found")
        fetcher._fallback_backend = fallback_backend

        with pytest.raises(type(original_error)) as exc_info:
            fetcher.fetch("SELECT * FROM restricted_table")

        assert exc_info.value is original_error

    def test_fallback_failure_attaches_notes(self):
        """When fallback backend raises, __notes__ contains the fallback failure reason."""
        original_error = _make_access_denied_error()
        fetcher, _, _ = _setup_fetcher_with_fallback(
            primary_side_effect=original_error,
        )

        fallback_backend = MagicMock(spec=Backend)
        fallback_backend.name = "mock_fallback"
        fallback_backend.target_dialect = "spark"
        fallback_backend.execute.side_effect = ValueError("No cluster_id found")
        fetcher._fallback_backend = fallback_backend

        with pytest.raises(Exception) as exc_info:
            fetcher.fetch("SELECT * FROM restricted_table")

        notes = getattr(exc_info.value, "__notes__", [])
        assert any("Fallback backend also failed" in note for note in notes)

    @pytest.mark.asyncio
    async def test_fallback_failure_re_raises_original_error_async(self):
        """When async fallback backend raises, the original error is re-raised."""
        original_error = _make_access_denied_error()
        fetcher, _, _ = _setup_fetcher_with_fallback(
            primary_side_effect=original_error,
        )

        fallback_backend = MagicMock(spec=Backend)
        fallback_backend.name = "mock_fallback"
        fallback_backend.target_dialect = "spark"
        fallback_backend.execute_async = AsyncMock(side_effect=ValueError("No cluster_id found"))
        fetcher._fallback_backend = fallback_backend

        with pytest.raises(type(original_error)) as exc_info:
            await fetcher.fetch_async("SELECT * FROM restricted_table")

        assert exc_info.value is original_error


class TestFallbackBackendValidation:
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch(
        "pydatalake.backends._registry._dbx_load_config",
        return_value={
            "databricks_sql": {
                "server_hostname": "test.databricks.com",
                "http_path": "/sql/1.0/warehouses/wh1",
            },
        },
    )
    def test_fallback_same_as_primary_warns_and_disables(
        self, mock_load_config, mock_is_db, caplog
    ):
        """fallback_backend same as primary backend warns and disables fallback."""
        import logging

        with caplog.at_level(logging.WARNING, logger="pydatalake.core._fetcher"):
            fetcher = DataFetcher(backend="sqlwarehouse", fallback_backend="sqlwarehouse")
        assert fetcher._should_fallback() is False
        assert any("Skipping fallback" in r.message for r in caplog.records)

    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_fallback_same_as_default_sqlwarehouse_warns_and_disables(
        self, mock_is_db, mock_dbx_cfg, caplog
    ):
        """fallback_backend='sqlwarehouse' with default backend (also
        sqlwarehouse) warns and disables."""
        import logging

        with caplog.at_level(logging.WARNING, logger="pydatalake.core._fetcher"):
            fetcher = DataFetcher(fallback_backend="sqlwarehouse")
        assert fetcher._should_fallback() is False
        assert any("Skipping fallback" in r.message for r in caplog.records)

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_fallback_unknown_string_raises(self, mock_is_db):
        """Unknown fallback_backend string raises ValueError."""
        mock_backend = MagicMock(spec=Backend)
        mock_backend.target_dialect = "trino"
        with pytest.raises(ValueError, match="Unknown fallback_backend string"):
            DataFetcher(backend=mock_backend, fallback_backend="foo")

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_fallback_backend_instance(self, mock_is_db):
        """A Backend instance can be used as fallback_backend."""
        mock_primary = MagicMock(spec=Backend)
        mock_primary.target_dialect = "trino"
        mock_fallback = MagicMock(spec=Backend)
        mock_fallback.target_dialect = "spark"
        fetcher = DataFetcher(backend=mock_primary, fallback_backend=mock_fallback)
        assert fetcher._fallback_backend_spec is mock_fallback

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_fallback_same_instance_as_primary_raises(self, mock_is_db):
        """fallback_backend same instance as backend raises ValueError."""
        mock_backend = MagicMock(spec=Backend)
        mock_backend.target_dialect = "trino"
        with pytest.raises(ValueError, match="fallback_backend cannot be the same instance"):
            DataFetcher(backend=mock_backend, fallback_backend=mock_backend)

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_fallback_none_disables(self, mock_is_db):
        """fallback_backend=None disables fallback."""
        mock_backend = MagicMock(spec=Backend)
        mock_backend.target_dialect = "trino"
        fetcher = DataFetcher(backend=mock_backend, fallback_backend=None)
        assert fetcher._fallback_backend_spec is None
        assert fetcher._should_fallback() is False
