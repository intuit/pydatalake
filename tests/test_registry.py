"""Tests for the backend factory registry."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from pydatalake.backends._registry import (
    _BACKEND_FACTORIES,
    make_backend,
    supported_backends,
)
from pydatalake.backends.base import Backend


def _ctx(**overrides) -> SimpleNamespace:
    """Build a minimal DataFetcher-like context for factory tests."""
    defaults = dict(
        database="db",
        data_source="ds",
        workgroup="wg",
        aws_profile="prof",
        region="us-west-2",
        auto_auth=True,
        aws_account_id="1234",
        aws_role="role",
        session=None,
        _athena_cache_seconds=None,
        _athena_result_reuse_minutes=None,
        _dbx_cluster_id="cluster-1",
        _dbx_profile="dbx-profile",
        _dbx_host="https://dbx.example.com",
        _sql_server_hostname="sql.example.com",
        _sql_http_path="/sql/1.0/warehouses/abc",
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class TestSupportedBackends:
    def test_lists_expected_names(self):
        assert supported_backends() == frozenset(
            {"athena", "sparkremote", "sqlwarehouse", "duckdb", "bigquery"}
        )

    def test_matches_factory_map(self):
        assert supported_backends() == frozenset(_BACKEND_FACTORIES)


class TestMakeBackendDispatch:
    def test_unknown_backend_raises_value_error(self):
        with pytest.raises(ValueError, match="Unknown backend string"):
            make_backend("nope", _ctx())

    def test_unknown_error_lists_supported(self):
        with pytest.raises(ValueError, match="athena.*duckdb.*sparkremote.*sqlwarehouse"):
            make_backend("xyz", _ctx())


class TestMakeAthena:
    @patch("boto3.Session")
    def test_forwards_athena_params(self, _mock_session):
        backend = make_backend("athena", _ctx())
        assert isinstance(backend, Backend)
        assert backend.target_dialect == "trino"
        assert backend.database == "db"
        assert backend.workgroup == "wg"
        assert backend.aws_profile == "prof"

    def test_forwards_injected_session(self):
        """A ctx.session is threaded to the Athena backend and used verbatim."""
        injected = MagicMock()
        backend = make_backend("athena", _ctx(session=injected, aws_profile="prof"))
        assert backend.session is injected


class TestMakeSparkremote:
    @patch("pydatalake.backends._registry._dbx_cfg_get", return_value=None)
    @patch("pydatalake.backends.dbxremote.DatabricksRemoteBackend")
    def test_forwards_ctx_fields(self, mock_cls, _mock_cfg):
        make_backend("sparkremote", _ctx())
        mock_cls.assert_called_once_with(
            cluster_id="cluster-1",
            profile="dbx-profile",
            host="https://dbx.example.com",
        )

    @patch("pydatalake.backends._registry._dbx_cfg_get")
    @patch("pydatalake.backends.dbxremote.DatabricksRemoteBackend")
    def test_falls_back_to_config(self, mock_cls, mock_cfg):
        mock_cfg.side_effect = lambda k: {
            "cluster_id": "cfg-cluster",
            "profile": "cfg-prof",
            "host": "cfg-host",
        }[k]
        ctx = _ctx(_dbx_cluster_id=None, _dbx_profile=None, _dbx_host=None)
        make_backend("sparkremote", ctx)
        mock_cls.assert_called_once_with(
            cluster_id="cfg-cluster",
            profile="cfg-prof",
            host="cfg-host",
        )


class TestMakeSqlwarehouse:
    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch("pydatalake.backends.dbxsql.DatabricksSQLBackend")
    def test_uses_ctx_overrides(self, mock_cls, _mock_cfg):
        make_backend("sqlwarehouse", _ctx())
        kwargs = mock_cls.call_args.kwargs
        assert kwargs["server_hostname"] == "sql.example.com"
        assert kwargs["http_path"] == "/sql/1.0/warehouses/abc"

    @patch(
        "pydatalake.backends._registry._dbx_load_config",
        return_value={
            "databricks": {"profile": "cfg-prof"},
            "databricks_sql": {
                "server_hostname": "cfg-host",
                "http_path": "/sql/1.0/warehouses/cfg",
                "catalog": "cat",
                "schema": "sch",
            },
        },
    )
    @patch("pydatalake.backends.dbxsql.DatabricksSQLBackend")
    def test_falls_back_to_config(self, mock_cls, _mock_cfg):
        ctx = _ctx(_sql_server_hostname=None, _sql_http_path=None)
        make_backend("sqlwarehouse", ctx)
        kwargs = mock_cls.call_args.kwargs
        assert kwargs["server_hostname"] == "cfg-host"
        assert kwargs["http_path"] == "/sql/1.0/warehouses/cfg"
        assert kwargs["profile"] == "cfg-prof"
        assert kwargs["catalog"] == "cat"
        assert kwargs["schema"] == "sch"

    @patch("pydatalake.backends._registry._dbx_load_config", return_value={})
    @patch("pydatalake.backends.dbxsql.DatabricksSQLBackend")
    def test_warns_on_defaults(self, _mock_cls, _mock_cfg):
        ctx = _ctx(_sql_server_hostname=None, _sql_http_path=None)
        with pytest.warns(UserWarning, match="not configured"):
            make_backend("sqlwarehouse", ctx)


class TestMakeDuckdb:
    def test_forwards_ctx_fields(self):
        with patch("pydatalake.backends.duckdb.DuckDBBackend") as mock_cls:
            make_backend("duckdb", _ctx())
        mock_cls.assert_called_once_with(
            aws_profile="prof",
            region="us-west-2",
            database="db",
            auto_auth=True,
            aws_account_id="1234",
            aws_role="role",
        )
