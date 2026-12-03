"""Tests for the SQL warehouse resolver."""

import time
from unittest.mock import MagicMock, patch

import pytest

from pydatalake.dbx._warehouse import (
    ResolvedWarehouse,
    WarehouseInfo,
    _cache,
    _fetch_warehouses,
    _start_warehouse_background,
    resolve_warehouse,
)


class TestWarehouseDataTypes:
    def test_warehouse_info_is_frozen(self):
        info = WarehouseInfo(id="abc", name="My WH", state="RUNNING")
        assert info.id == "abc"
        assert info.name == "My WH"
        assert info.state == "RUNNING"
        with pytest.raises(AttributeError):
            info.id = "mutated"  # type: ignore[misc]

    def test_resolved_warehouse_fields(self):
        result = ResolvedWarehouse(
            warehouse_id="abc",
            name="My WH",
            http_path="/sql/1.0/warehouses/abc",
            was_redirected=False,
            original_name="My WH",
            original_state="RUNNING",
        )
        assert result.warehouse_id == "abc"
        assert result.name == "My WH"
        assert result.http_path == "/sql/1.0/warehouses/abc"
        assert result.was_redirected is False
        assert result.original_name == "My WH"
        assert result.original_state == "RUNNING"


class TestFetchWarehouses:
    def setup_method(self):
        _cache.clear()

    def test_fetches_from_sdk_and_caches(self):
        mock_sdk = MagicMock()
        wh1 = MagicMock()
        wh1.id = "id1"
        wh1.name = "Alpha"
        wh1.state.value = "RUNNING"
        wh2 = MagicMock()
        wh2.id = "id2"
        wh2.name = "Beta"
        wh2.state.value = "STOPPED"
        mock_sdk.WorkspaceClient.return_value.warehouses.list.return_value = [wh1, wh2]

        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            result = _fetch_warehouses("host.com", "profile1")

        assert len(result) == 2
        assert result[0] == WarehouseInfo(id="id1", name="Alpha", state="RUNNING")
        assert result[1] == WarehouseInfo(id="id2", name="Beta", state="STOPPED")
        # Second call uses cache
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            result2 = _fetch_warehouses("host.com", "profile1")
        assert result2 == result
        # SDK was called only once
        assert mock_sdk.WorkspaceClient.return_value.warehouses.list.call_count == 1

    def test_cache_expires_after_ttl(self):
        mock_sdk = MagicMock()
        wh1 = MagicMock()
        wh1.id = "id1"
        wh1.name = "Alpha"
        wh1.state.value = "RUNNING"
        mock_sdk.WorkspaceClient.return_value.warehouses.list.return_value = [wh1]

        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _fetch_warehouses("host.com", "prof")

        # Expire the cache by backdating fetched_at
        key = ("host.com", "prof")
        _cache[key].fetched_at = time.monotonic() - 700  # 700s > 600s TTL

        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            _fetch_warehouses("host.com", "prof")

        assert mock_sdk.WorkspaceClient.return_value.warehouses.list.call_count == 2

    def test_sdk_import_failure_returns_empty(self):
        with patch.dict("sys.modules", {"databricks.sdk": None}):
            result = _fetch_warehouses("host.com", "prof")
        assert result == []

    def test_api_error_returns_empty(self):
        mock_sdk = MagicMock()
        mock_sdk.WorkspaceClient.return_value.warehouses.list.side_effect = RuntimeError(
            "network error"
        )
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            result = _fetch_warehouses("host.com", "prof")
        assert result == []


class TestResolveWarehouse:
    def setup_method(self):
        _cache.clear()

    @patch("pydatalake.dbx._warehouse._fetch_warehouses")
    def test_configured_warehouse_running(self, mock_fetch):
        mock_fetch.return_value = [
            WarehouseInfo(id="wh1", name="Alpha", state="RUNNING"),
            WarehouseInfo(id="wh2", name="Beta", state="STOPPED"),
        ]
        result = resolve_warehouse("wh1", "host.com", "prof")

        assert result.warehouse_id == "wh1"
        assert result.name == "Alpha"
        assert result.http_path == "/sql/1.0/warehouses/wh1"
        assert result.was_redirected is False
        assert result.original_name == "Alpha"
        assert result.original_state == "RUNNING"

    @patch("pydatalake.dbx._warehouse._fetch_warehouses")
    def test_fallback_to_running_warehouse_alphabetical(self, mock_fetch):
        mock_fetch.return_value = [
            WarehouseInfo(id="wh1", name="Main", state="STOPPED"),
            WarehouseInfo(id="wh2", name="beta-wh", state="RUNNING"),
            WarehouseInfo(id="wh3", name="Alpha", state="RUNNING"),
        ]
        result = resolve_warehouse("wh1", "host.com", "prof")

        # "Alpha" < "beta-wh" case-insensitively
        assert result.warehouse_id == "wh3"
        assert result.name == "Alpha"
        assert result.http_path == "/sql/1.0/warehouses/wh3"
        assert result.was_redirected is True
        assert result.original_name == "Main"
        assert result.original_state == "STOPPED"

    @patch("pydatalake.dbx._warehouse._fetch_warehouses")
    def test_no_running_alternatives_returns_original(self, mock_fetch):
        mock_fetch.return_value = [
            WarehouseInfo(id="wh1", name="Main", state="STOPPED"),
            WarehouseInfo(id="wh2", name="Beta", state="TERMINATED"),
        ]
        result = resolve_warehouse("wh1", "host.com", "prof")

        assert result.warehouse_id == "wh1"
        assert result.name == "Main"
        assert result.was_redirected is False
        assert result.original_state == "STOPPED"

    @patch("pydatalake.dbx._warehouse._fetch_warehouses")
    def test_warehouse_not_found_returns_passthrough(self, mock_fetch):
        mock_fetch.return_value = [
            WarehouseInfo(id="wh2", name="Beta", state="RUNNING"),
        ]
        result = resolve_warehouse("deleted-wh", "host.com", "prof")

        assert result.warehouse_id == "deleted-wh"
        assert result.name == "unknown"
        assert result.http_path == "/sql/1.0/warehouses/deleted-wh"
        assert result.was_redirected is False
        assert result.original_name == "unknown"

    @patch("pydatalake.dbx._warehouse._fetch_warehouses")
    def test_empty_warehouse_list_returns_passthrough(self, mock_fetch):
        mock_fetch.return_value = []
        result = resolve_warehouse("wh1", "host.com", "prof")

        assert result.warehouse_id == "wh1"
        assert result.name == "unknown"
        assert result.was_redirected is False


class TestBackgroundWarehouseStart:
    def setup_method(self):
        _cache.clear()

    @patch("pydatalake.dbx._warehouse._start_warehouse_background")
    @patch("pydatalake.dbx._warehouse._fetch_warehouses")
    def test_background_start_called_on_redirect_from_stopped(self, mock_fetch, mock_start):
        mock_fetch.return_value = [
            WarehouseInfo(id="wh1", name="Main", state="STOPPED"),
            WarehouseInfo(id="wh2", name="Alpha", state="RUNNING"),
        ]
        resolve_warehouse("wh1", "host.com", "prof")

        mock_start.assert_called_once_with("wh1", "host.com", "prof")

    @patch("pydatalake.dbx._warehouse._start_warehouse_background")
    @patch("pydatalake.dbx._warehouse._fetch_warehouses")
    def test_background_start_not_called_when_starting(self, mock_fetch, mock_start):
        mock_fetch.return_value = [
            WarehouseInfo(id="wh1", name="Main", state="STARTING"),
            WarehouseInfo(id="wh2", name="Alpha", state="RUNNING"),
        ]
        resolve_warehouse("wh1", "host.com", "prof")

        mock_start.assert_not_called()

    @patch("pydatalake.dbx._warehouse._start_warehouse_background")
    @patch("pydatalake.dbx._warehouse._fetch_warehouses")
    def test_background_start_not_called_when_no_redirect(self, mock_fetch, mock_start):
        mock_fetch.return_value = [
            WarehouseInfo(id="wh1", name="Main", state="RUNNING"),
        ]
        resolve_warehouse("wh1", "host.com", "prof")

        mock_start.assert_not_called()

    def test_start_warehouse_background_fires_sdk_call(self):
        mock_sdk = MagicMock()
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            t = _start_warehouse_background("wh1", "host.com", "prof")
            t.join(timeout=5)

        mock_sdk.WorkspaceClient.return_value.warehouses.start.assert_called_once_with("wh1")

    def test_start_warehouse_background_swallows_errors(self):
        mock_sdk = MagicMock()
        mock_sdk.WorkspaceClient.return_value.warehouses.start.side_effect = RuntimeError(
            "start failed"
        )
        with patch.dict("sys.modules", {"databricks.sdk": mock_sdk}):
            t = _start_warehouse_background("wh1", "host.com", "prof")
            t.join(timeout=5)
        # No exception raised — error was swallowed

    def test_start_warehouse_background_handles_missing_sdk(self):
        with patch.dict("sys.modules", {"databricks.sdk": None}):
            t = _start_warehouse_background("wh1", "host.com", "prof")
            t.join(timeout=5)
        # No exception raised — import error was swallowed
