"""Tests for pydatalake columns CLI command."""

import json
from unittest.mock import MagicMock, patch

import pytest

from pydatalake.cli import main


def _run_main(argv):
    """Run CLI main() with the given argv list."""
    with patch("sys.argv", ["pydatalake"] + argv):
        try:
            main()
        except SystemExit as exc:
            if exc.code != 0:
                raise


@pytest.fixture
def columns_env():
    """Mock DataFetcher and config for columns tests."""
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={
                "databricks_sql": {
                    "server_hostname": "test.cloud.databricks.com",
                    "http_path": "/sql/1.0/warehouses/test",
                },
            },
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.columns.return_value = ["id", "name", "age"]
        fetcher.last_backend_name = "sqlwarehouse"
        yield mock_cls, fetcher


# ---------------------------------------------------------------------------
# Basic output
# ---------------------------------------------------------------------------


def test_columns_basic_csv(capsys, columns_env):
    _, fetcher = columns_env

    _run_main(["columns", "my_schema.my_table", "--format", "csv"])

    out = capsys.readouterr().out
    assert "id\n" in out
    assert "name\n" in out
    assert "age\n" in out


def test_columns_basic_table(capsys, columns_env):
    _, fetcher = columns_env

    _run_main(["columns", "my_schema.my_table", "--format", "table"])

    out = capsys.readouterr().out
    assert "id" in out
    assert "name" in out
    assert "3 columns" in out


# ---------------------------------------------------------------------------
# --format json
# ---------------------------------------------------------------------------


def test_columns_format_json(capsys, columns_env):
    _, fetcher = columns_env
    fetcher.last_backend_name = "sqlwarehouse"

    _run_main(["columns", "my_schema.my_table", "--format", "json"])

    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["status"] == "SUCCESS"
    assert envelope["columns"] == ["id", "name", "age"]
    assert envelope["column_count"] == 3
    assert envelope["table"] == "my_schema.my_table"
    assert envelope["backend"] == "sqlwarehouse"
    assert "execution_time_ms" in envelope


# ---------------------------------------------------------------------------
# --types flag
# ---------------------------------------------------------------------------


def test_columns_with_types_csv(capsys, columns_env):
    _, fetcher = columns_env
    fetcher.columns.return_value = [("id", "bigint"), ("name", "string")]

    _run_main(["columns", "my_schema.my_table", "--types", "--format", "csv"])

    out = capsys.readouterr().out
    assert "id,bigint" in out
    assert "name,string" in out


def test_columns_with_types_json(capsys, columns_env):
    _, fetcher = columns_env
    fetcher.columns.return_value = [("id", "bigint"), ("name", "string")]
    fetcher.last_backend_name = "sqlwarehouse"

    _run_main(["columns", "my_schema.my_table", "--types", "--format", "json"])

    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["columns"] == [
        {"name": "id", "type": "bigint"},
        {"name": "name", "type": "string"},
    ]


# ---------------------------------------------------------------------------
# Default backend is athena with sqlwarehouse fallback
# ---------------------------------------------------------------------------


def test_columns_default_backend_sqlwarehouse(columns_env):
    mock_cls, _ = columns_env

    _run_main(["columns", "my_schema.my_table", "--format", "csv"])

    mock_cls.assert_called_once()
    call_kwargs = mock_cls.call_args.kwargs
    assert call_kwargs["backend"] == "sqlwarehouse"
    assert call_kwargs["fallback_backend"] == "athena"


# ---------------------------------------------------------------------------
# --backend sqlwarehouse validates config
# ---------------------------------------------------------------------------


def test_columns_sqlwarehouse_missing_config(capsys):
    with patch("pydatalake.cli._internal.helpers.load_config", return_value={}):
        with pytest.raises(SystemExit) as exc:
            _run_main(["columns", "my_schema.my_table", "--backend", "sqlwarehouse"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "SQL warehouse not configured" in err


# ---------------------------------------------------------------------------
# --backend sparkremote validates config
# ---------------------------------------------------------------------------


def test_columns_sparkremote_missing_config(capsys):
    with patch("pydatalake.cli._internal.helpers.load_config", return_value={}):
        with pytest.raises(SystemExit) as exc:
            _run_main(["columns", "my_schema.my_table", "--backend", "sparkremote"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "cluster_id" in err


# ---------------------------------------------------------------------------
# JSON error envelope
# ---------------------------------------------------------------------------


def test_columns_json_error(capsys):
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={
                "databricks_sql": {
                    "server_hostname": "test.cloud.databricks.com",
                    "http_path": "/sql/1.0/warehouses/test",
                },
            },
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as MockFetcher,
    ):
        mock_fetcher = MagicMock()
        MockFetcher.return_value = mock_fetcher
        mock_fetcher.columns.side_effect = Exception("table not found")

        with pytest.raises(SystemExit) as exc:
            _run_main(["columns", "my_schema.bad_table", "--format", "json"])

    assert exc.value.code == 1
    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["status"] == "FAILED"
    assert "table not found" in envelope["error"]


# ---------------------------------------------------------------------------
# Calls fetcher.columns() with correct args
# ---------------------------------------------------------------------------


def test_columns_calls_fetcher_correctly(columns_env):
    _, fetcher = columns_env

    _run_main(["columns", "my_schema.my_table", "--format", "csv"])

    fetcher.columns.assert_called_once_with("my_schema.my_table", include_types=False)


def test_columns_with_types_calls_fetcher_correctly(columns_env):
    _, fetcher = columns_env
    fetcher.columns.return_value = [("id", "bigint")]

    _run_main(["columns", "my_schema.my_table", "--types", "--format", "csv"])

    fetcher.columns.assert_called_once_with("my_schema.my_table", include_types=True)


# ---------------------------------------------------------------------------
# Alias and short-flag tests
# ---------------------------------------------------------------------------


def test_cols_alias_works(capsys, columns_env):
    """The 'cols' hidden alias delegates to 'columns'."""
    _, fetcher = columns_env

    _run_main(["cols", "my_schema.my_table", "--format", "csv"])

    out = capsys.readouterr().out
    assert "id\n" in out
    fetcher.columns.assert_called_once()


def test_cols_short_backend_flag(capsys, columns_env):
    """The -b short flag works for --backend in columns."""
    mock_cls, fetcher = columns_env

    _run_main(["cols", "my_schema.my_table", "-b", "sqlwarehouse", "--format", "csv"])

    mock_cls.assert_called_once()
    assert mock_cls.call_args.kwargs.get("backend") == "sqlwarehouse"
