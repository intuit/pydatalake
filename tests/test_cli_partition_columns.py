"""Tests for pydatalake part-cols CLI command."""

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
def partition_env():
    """Mock DataFetcher and config for part-cols tests."""
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={
                "databricks_sql": {
                    "server_hostname": "test.cloud.databricks.com",
                    "http_path": "/sql/1.0/warehouses/test",
                },
                "athena": {
                    "aws_account_id": "123",
                    "aws_role": "role",
                },
            },
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.partition_columns.return_value = ["partition_date", "tax_year"]
        fetcher.last_backend_name = "duckdb"
        yield mock_cls, fetcher


def test_partition_columns_basic_csv(capsys, partition_env):
    _, fetcher = partition_env

    _run_main(["part-cols", "my_schema.my_table", "--format", "csv", "--backend", "duckdb"])

    out = capsys.readouterr().out
    assert "partition_date\n" in out
    assert "tax_year\n" in out


def test_partition_columns_json(capsys, partition_env):
    _, fetcher = partition_env
    fetcher.last_backend_name = "duckdb"

    _run_main(["part-cols", "my_schema.my_table", "--format", "json", "--backend", "duckdb"])

    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["status"] == "SUCCESS"
    assert envelope["partition_columns"] == ["partition_date", "tax_year"]
    assert envelope["partition_column_count"] == 2
    assert envelope["backend"] == "duckdb"


def test_partition_columns_auto_prefers_duckdb_when_available(partition_env):
    mock_cls, _ = partition_env

    with patch(
        "pydatalake.cli.query.partition_columns._duckdb_metadata_available", return_value=True
    ):
        _run_main(["part-cols", "my_schema.my_table", "--format", "csv"])

    call_kwargs = mock_cls.call_args.kwargs
    assert call_kwargs["backend"] == "duckdb"
    assert call_kwargs["fallback_backend"] == "sqlwarehouse"


def test_partition_columns_auto_falls_back_to_sqlwarehouse(partition_env):
    mock_cls, _ = partition_env

    with patch(
        "pydatalake.cli.query.partition_columns._duckdb_metadata_available", return_value=False
    ):
        _run_main(["part-cols", "my_schema.my_table", "--format", "csv"])

    call_kwargs = mock_cls.call_args.kwargs
    assert call_kwargs["backend"] == "sqlwarehouse"
    assert call_kwargs["fallback_backend"] == "athena"


def test_partition_columns_json_error(capsys):
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={
                "databricks_sql": {
                    "server_hostname": "test.cloud.databricks.com",
                    "http_path": "/sql/1.0/warehouses/test",
                }
            },
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.partition_columns.side_effect = Exception("table not found")

        with pytest.raises(SystemExit) as exc:
            _run_main(
                [
                    "part-cols",
                    "my_schema.my_table",
                    "--format",
                    "json",
                    "--backend",
                    "sqlwarehouse",
                ]
            )

    assert exc.value.code == 1
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == "FAILED"
    assert "table not found" in envelope["error"]


def test_partition_columns_alias_works(capsys, partition_env):
    _, fetcher = partition_env

    _run_main(["partition-columns", "my_schema.my_table", "--format", "csv", "--backend", "duckdb"])

    out = capsys.readouterr().out
    assert "partition_date\n" in out
    fetcher.partition_columns.assert_called_once()
