"""Tests for the DatabricksSQLBackend (sqlwarehouse backend)."""

import warnings
from unittest.mock import MagicMock, patch

import narwhals as nw
import pyarrow as pa
import pytest

from pydatalake.backends import dbxsql as _dbxsql_mod
from pydatalake.backends.dbxsql import DatabricksSQLBackend
from pydatalake.cli._internal.connection_status import ConnectionStatus
from pydatalake.dbx import _auth as _auth_mod
from pydatalake.dbx._warehouse import ResolvedWarehouse
from pydatalake.exceptions import AuthenticationError


def _reset_lazy(proxy) -> None:
    """Clear a lazy_import proxy's cached module so sys.modules is re-read."""
    object.__setattr__(proxy, "_module", None)


class TestDatabricksSQLBackend:
    def _make_backend(self, **kwargs):
        defaults = {
            "server_hostname": "test.cloud.databricks.com",
            "http_path": "/sql/1.0/warehouses/abc123",
        }
        defaults.update(kwargs)
        return DatabricksSQLBackend(**defaults)

    def test_target_dialect(self):
        backend = self._make_backend()
        assert backend.target_dialect == "spark"

    def test_execute_returns_narwhals(self):
        backend = self._make_backend(access_token="tok123")
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor

        arrow_table = pa.table({"col1": [1, 2], "col2": ["a", "b"]})
        mock_cursor.fetchall_arrow.return_value = arrow_table
        backend._connection = mock_conn

        result = backend.execute("SELECT 1")

        assert isinstance(result, nw.DataFrame)
        assert result.shape == (2, 2)
        mock_cursor.execute.assert_called_once_with("SELECT 1")
        mock_cursor.close.assert_called_once()

    def test_execute_returns_arrow_backed_narwhals(self):
        """Verify narwhals wraps the Arrow table directly (no pandas intermediate)."""
        backend = self._make_backend(access_token="tok123")
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor

        arrow_table = pa.table({"x": [1, 2, 3], "y": ["a", "b", "c"]})
        mock_cursor.fetchall_arrow.return_value = arrow_table
        backend._connection = mock_conn

        result = backend.execute("SELECT 1")

        assert isinstance(result, nw.DataFrame)
        # Native backing should be PyArrow, not pandas
        native = result.to_native()
        assert isinstance(native, pa.Table)
        # Verify narwhals operations work on Arrow-backed DataFrame
        assert result.shape == (3, 2)
        assert result.columns == ["x", "y"]
        # to_pandas() conversion still works
        pdf = result.to_pandas()
        assert pdf["x"].tolist() == [1, 2, 3]

    def test_execute_closes_cursor_on_error(self):
        backend = self._make_backend(access_token="tok123")
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor
        mock_cursor.execute.side_effect = RuntimeError("query failed")
        backend._connection = mock_conn

        with pytest.raises(RuntimeError, match="query failed"):
            backend.execute("SELECT bad")

        mock_cursor.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_execute_async_delegates(self):
        backend = self._make_backend(access_token="tok123")
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor

        arrow_table = pa.table({"x": [42]})
        mock_cursor.fetchall_arrow.return_value = arrow_table
        backend._connection = mock_conn

        result = await backend.execute_async("SELECT 42")

        assert isinstance(result, nw.DataFrame)
        assert result.to_pandas()["x"].tolist() == [42]

    def test_close(self):
        backend = self._make_backend()
        mock_conn = MagicMock()
        backend._connection = mock_conn

        backend.close()

        mock_conn.close.assert_called_once()
        assert backend._connection is None

    def test_close_noop_when_no_connection(self):
        backend = self._make_backend()
        backend._connection = None
        backend.close()  # should not raise

    def _connect(self, backend):
        """Open a connection through a mocked connector and return it."""
        mock_dbsql = MagicMock()
        resolved = MagicMock(was_redirected=False, original_state="RUNNING")
        with (
            patch.dict("sys.modules", {"databricks.sql": mock_dbsql}),
            patch.object(_dbxsql_mod, "resolve_warehouse", return_value=resolved),
        ):
            _reset_lazy(_dbxsql_mod.dbsql)
            return backend._get_connection()

    def test_connection_closed_by_finalizer(self):
        """An unclosed connection is closed via ``weakref.finalize`` (atexit-safe)."""
        backend = self._make_backend(access_token="tok")
        conn = self._connect(backend)

        finalizer = backend._close_connection
        assert finalizer is not None
        finalizer()

        conn.close.assert_called_once()

    def test_close_detaches_finalizer(self):
        backend = self._make_backend(access_token="tok")
        conn = self._connect(backend)
        finalizer = backend._close_connection

        backend.close()

        conn.close.assert_called_once()
        assert finalizer is not None and not finalizer.alive
        assert backend._close_connection is None

    def test_get_connection_with_access_token(self):
        backend = self._make_backend(access_token="my-token")

        mock_dbsql = MagicMock()
        mock_conn = MagicMock()
        mock_dbsql.connect.return_value = mock_conn
        mock_resolved = MagicMock(was_redirected=False, original_state="RUNNING")

        with (
            patch.dict("sys.modules", {"databricks.sql": mock_dbsql}),
            patch("pydatalake.backends.dbxsql.resolve_warehouse", return_value=mock_resolved),
        ):
            _reset_lazy(_dbxsql_mod.dbsql)
            conn = backend._get_connection()

        assert conn is mock_conn
        mock_dbsql.connect.assert_called_once_with(
            server_hostname="test.cloud.databricks.com",
            http_path="/sql/1.0/warehouses/abc123",
            access_token="my-token",
        )

    def test_get_connection_with_catalog_and_schema(self):
        backend = self._make_backend(access_token="tok", catalog="my_catalog", schema="my_schema")

        mock_dbsql = MagicMock()
        mock_conn = MagicMock()
        mock_dbsql.connect.return_value = mock_conn
        mock_resolved = MagicMock(was_redirected=False, original_state="RUNNING")

        with (
            patch.dict("sys.modules", {"databricks.sql": mock_dbsql}),
            patch("pydatalake.backends.dbxsql.resolve_warehouse", return_value=mock_resolved),
        ):
            _reset_lazy(_dbxsql_mod.dbsql)
            backend._get_connection()

        call_kwargs = mock_dbsql.connect.call_args[1]
        assert call_kwargs["catalog"] == "my_catalog"
        assert call_kwargs["schema"] == "my_schema"

    def test_connection_is_reused(self):
        backend = self._make_backend(access_token="tok")
        mock_conn = MagicMock()
        backend._connection = mock_conn

        assert backend._get_connection() is mock_conn

    def test_get_connection_raises_with_dbx_install_hint_when_connector_missing(self):
        backend = self._make_backend(access_token="tok")

        with patch.dict("sys.modules", {"databricks.sql": None}):
            _reset_lazy(_dbxsql_mod.dbsql)
            with pytest.raises(ImportError, match="databricks-sql-connector") as exc_info:
                backend._get_connection()

        msg = str(exc_info.value)
        assert "[dbx]" in msg
        assert "[local]" in msg

    def test_get_access_token_raises_with_dbx_install_hint_when_sdk_missing(self):
        backend = self._make_backend(profile="my-profile")

        with patch.dict("sys.modules", {"databricks.sdk": None}):
            _reset_lazy(_dbxsql_mod.dbx_sdk)
            _reset_lazy(_auth_mod.dbx_sdk)
            with pytest.raises(ImportError, match="databricks-sdk") as exc_info:
                backend._get_access_token()

        msg = str(exc_info.value)
        assert "[dbx]" in msg
        assert "[local]" in msg

    def test_reconnect_on_closed_file_error(self):
        """Auto-reconnect when cursor.execute raises 'I/O operation on closed file'."""
        backend = self._make_backend(access_token="tok123")
        stale_conn = MagicMock()
        stale_cursor = MagicMock()
        stale_conn.cursor.return_value = stale_cursor
        stale_cursor.execute.side_effect = OSError("I/O operation on closed file")

        fresh_conn = MagicMock()
        fresh_cursor = MagicMock()
        fresh_conn.cursor.return_value = fresh_cursor
        arrow_table = pa.table({"x": [1]})
        fresh_cursor.fetchall_arrow.return_value = arrow_table

        backend._connection = stale_conn

        # _get_connection returns stale_conn first (from cache), then fresh_conn (after reset)
        with patch.object(backend, "_get_connection", side_effect=[stale_conn, fresh_conn]):
            result = backend.execute("SELECT 1")

        assert isinstance(result, nw.DataFrame)
        assert result.shape == (1, 1)
        # Stale cursor was closed in the finally block
        stale_cursor.close.assert_called_once()
        # Fresh cursor executed successfully
        fresh_cursor.execute.assert_called_once_with("SELECT 1")

    def test_reconnect_on_broken_pipe(self):
        """Auto-reconnect on BrokenPipeError."""
        backend = self._make_backend(access_token="tok123")
        stale_conn = MagicMock()
        stale_cursor = MagicMock()
        stale_conn.cursor.return_value = stale_cursor
        stale_cursor.execute.side_effect = BrokenPipeError("broken pipe")

        fresh_conn = MagicMock()
        fresh_cursor = MagicMock()
        fresh_conn.cursor.return_value = fresh_cursor
        arrow_table = pa.table({"y": [42]})
        fresh_cursor.fetchall_arrow.return_value = arrow_table

        backend._connection = stale_conn

        with patch.object(backend, "_get_connection", side_effect=[stale_conn, fresh_conn]):
            result = backend.execute("SELECT 42")

        assert result.to_pandas()["y"].tolist() == [42]

    def test_reconnect_raises_if_retry_also_fails(self):
        """If reconnect also fails, raise the retry error."""
        backend = self._make_backend(access_token="tok123")
        stale_conn = MagicMock()
        stale_cursor = MagicMock()
        stale_conn.cursor.return_value = stale_cursor
        stale_cursor.execute.side_effect = OSError("I/O operation on closed file")

        fresh_conn = MagicMock()
        fresh_cursor = MagicMock()
        fresh_conn.cursor.return_value = fresh_cursor
        fresh_cursor.execute.side_effect = RuntimeError("reconnect failed")

        backend._connection = stale_conn

        with patch.object(backend, "_get_connection", side_effect=[stale_conn, fresh_conn]):
            with pytest.raises(RuntimeError, match="reconnect failed"):
                backend.execute("SELECT 1")

    def test_non_connection_error_not_retried(self):
        """Non-connection errors should propagate immediately without retry."""
        backend = self._make_backend(access_token="tok123")
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor
        mock_cursor.execute.side_effect = ValueError("syntax error")
        backend._connection = mock_conn

        with pytest.raises(ValueError, match="syntax error"):
            backend.execute("SELECT bad syntax")

        # Connection should NOT have been reset
        assert backend._connection is mock_conn

    @pytest.mark.parametrize(
        "msg,expected",
        [
            ("I/O operation on closed file", True),
            ("connection reset by peer", True),
            ("broken pipe", True),
            ("Connection refused", True),
            ("connection lost", True),
            ("syntax error near SELECT", False),
            ("table not found", False),
            ("connection pool size exceeded", False),
        ],
    )
    def test_is_connection_error(self, msg, expected):
        exc = OSError(msg)
        assert DatabricksSQLBackend._is_connection_error(exc) is expected

    def test_get_access_token_wraps_auth_error(self):
        """SDK 'cannot configure default credentials' error becomes AuthenticationError."""
        backend = self._make_backend(profile="my-profile")
        mock_sdk = MagicMock()
        mock_wc = MagicMock()
        mock_wc.config.token = None
        mock_wc.config.authenticate.side_effect = Exception(
            "default auth: cannot configure default credentials, please check "
            "https://docs.databricks.com/en/dev-tools/auth.html"
        )
        mock_sdk.WorkspaceClient.return_value = mock_wc
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _reset_lazy(_dbxsql_mod.dbx_sdk)
            _reset_lazy(_auth_mod.dbx_sdk)
            with pytest.raises(
                AuthenticationError, match="pydatalake auth --connection databricks"
            ):
                backend._get_access_token()

    def test_get_access_token_wraps_workspace_client_auth_error(self):
        """SDK auth error during WorkspaceClient construction becomes AuthenticationError."""
        backend = self._make_backend(profile="my-profile")
        mock_sdk = MagicMock()
        mock_sdk.WorkspaceClient.side_effect = Exception(
            "default auth: cannot configure default credentials"
        )
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _reset_lazy(_dbxsql_mod.dbx_sdk)
            _reset_lazy(_auth_mod.dbx_sdk)
            with pytest.raises(
                AuthenticationError, match="pydatalake auth --connection databricks"
            ):
                backend._get_access_token()

    def test_get_access_token_non_auth_error_propagates(self):
        """Non-auth errors from the SDK propagate unchanged."""
        backend = self._make_backend(profile="my-profile")
        mock_sdk = MagicMock()
        mock_sdk.WorkspaceClient.side_effect = RuntimeError("network timeout")
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _reset_lazy(_dbxsql_mod.dbx_sdk)
            _reset_lazy(_auth_mod.dbx_sdk)
            with pytest.raises(RuntimeError, match="network timeout"):
                backend._get_access_token()


class TestDatabricksSQLBackendInFetcher:
    """Integration tests for sqlwarehouse backend wired through DataFetcher."""

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch(
        "pydatalake.backends._registry._dbx_load_config",
        return_value={
            "databricks": {"profile": "my-profile"},
            "databricks_sql": {
                "server_hostname": "test.databricks.com",
                "http_path": "/sql/1.0/warehouses/wh1",
            },
        },
    )
    def test_sqlwarehouse_creates_dbxsql_backend(self, mock_load_config, mock_is_db):
        from pydatalake.core._fetcher import DataFetcher

        fetcher = DataFetcher(backend="sqlwarehouse", fallback_backend=None)
        assert isinstance(fetcher._backend, DatabricksSQLBackend)
        assert fetcher._backend._server_hostname == "test.databricks.com"
        assert fetcher._backend._http_path == "/sql/1.0/warehouses/wh1"
        assert fetcher._backend._profile == "my-profile"

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    def test_sqlwarehouse_uses_defaults_when_not_configured(self, mock_load_config, mock_is_db):
        from pydatalake._constants import (
            DEFAULT_DBX_HTTP_PATH,
            DEFAULT_DBX_SERVER_HOSTNAME,
        )
        from pydatalake.core._fetcher import DataFetcher

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            fetcher = DataFetcher(backend="sqlwarehouse", fallback_backend=None)

        assert isinstance(fetcher._backend, DatabricksSQLBackend)
        assert fetcher._backend._server_hostname == DEFAULT_DBX_SERVER_HOSTNAME
        assert fetcher._backend._http_path == DEFAULT_DBX_HTTP_PATH
        assert any("not configured" in str(warning.message) for warning in w)

    @patch("pydatalake.core._fetcher.is_databricks", return_value=False)
    def test_unknown_backend_string_includes_sqlwarehouse(self, mock_is_db):
        from pydatalake.core._fetcher import DataFetcher

        with pytest.raises(ValueError, match="sqlwarehouse"):
            DataFetcher(backend="foo")


class TestWarehouseResolverIntegration:
    def _make_backend(self, **kwargs):
        defaults = {
            "server_hostname": "test.cloud.databricks.com",
            "http_path": "/sql/1.0/warehouses/abc123",
        }
        defaults.update(kwargs)
        return DatabricksSQLBackend(**defaults)

    def test_get_connection_swaps_http_path_on_redirect(self):
        backend = self._make_backend(access_token="tok")
        resolved = ResolvedWarehouse(
            warehouse_id="xyz789",
            name="Fast-WH",
            http_path="/sql/1.0/warehouses/xyz789",
            was_redirected=True,
            original_name="Main-WH",
            original_state="STOPPED",
        )

        mock_dbsql = MagicMock()
        mock_conn = MagicMock()
        mock_dbsql.connect.return_value = mock_conn

        with (
            patch.dict("sys.modules", {"databricks.sql": mock_dbsql}),
            patch("pydatalake.backends.dbxsql.resolve_warehouse", return_value=resolved),
        ):
            _reset_lazy(_dbxsql_mod.dbsql)
            conn = backend._get_connection()

        assert conn is mock_conn
        assert backend._http_path == "/sql/1.0/warehouses/xyz789"
        call_kwargs = mock_dbsql.connect.call_args[1]
        assert call_kwargs["http_path"] == "/sql/1.0/warehouses/xyz789"

    def test_get_connection_skips_resolver_for_cluster_path(self):
        backend = self._make_backend(
            access_token="tok",
            http_path="/sql/protocolv1/o/1234567890/0123-456789-abcdef",
        )

        mock_dbsql = MagicMock()
        mock_conn = MagicMock()
        mock_dbsql.connect.return_value = mock_conn

        with (
            patch.dict("sys.modules", {"databricks.sql": mock_dbsql}),
            patch("pydatalake.backends.dbxsql.resolve_warehouse") as mock_resolve,
        ):
            _reset_lazy(_dbxsql_mod.dbsql)
            backend._get_connection()

        mock_resolve.assert_not_called()

    def test_get_connection_saves_connected_status(self):
        backend = self._make_backend(access_token="tok")
        mock_dbsql = MagicMock()
        mock_dbsql.connect.return_value = MagicMock()
        mock_resolved = MagicMock(was_redirected=False, original_state="RUNNING")

        with (
            patch.dict("sys.modules", {"databricks.sql": mock_dbsql}),
            patch("pydatalake.backends.dbxsql.resolve_warehouse", return_value=mock_resolved),
            patch("pydatalake.backends.dbxsql.save_status") as mock_save,
        ):
            _reset_lazy(_dbxsql_mod.dbsql)
            backend._get_connection()

        mock_save.assert_called_once_with("databricks", ConnectionStatus.connected)
