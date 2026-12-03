"""Tests for pydatalake ls-tables CLI command."""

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
def list_tables_env():
    """Mock DataFetcher and config for ls-tables tests."""
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={"bigquery": {"project": "my-gcp-project"}},
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.list_tables.return_value = ["daily_mau", "events"]
        fetcher.last_backend_name = "bigquery"
        yield mock_cls, fetcher


def test_list_tables_basic_csv(capsys, list_tables_env):
    _, fetcher = list_tables_env

    _run_main(["ls-tables", "my_dataset", "--format", "csv"])

    out = capsys.readouterr().out
    assert "daily_mau\n" in out
    assert "events\n" in out


def test_list_tables_json(capsys, list_tables_env):
    _, fetcher = list_tables_env

    _run_main(["ls-tables", "my_dataset", "--format", "json"])

    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == "SUCCESS"
    assert envelope["database"] == "my_dataset"
    assert envelope["tables"] == ["daily_mau", "events"]
    assert envelope["table_count"] == 2
    assert envelope["backend"] == "bigquery"
    assert "execution_time_ms" in envelope


def test_list_tables_calls_fetcher_correctly(list_tables_env):
    mock_cls, fetcher = list_tables_env

    _run_main(["ls-tables", "my_dataset", "--format", "csv"])

    fetcher.list_tables.assert_called_once_with("my_dataset")
    # BigQuery-only feature: no fallback backend wired in.
    assert mock_cls.call_args.kwargs["backend"] == "bigquery"
    assert mock_cls.call_args.kwargs["fallback_backend"] is None


def test_list_tables_json_error(capsys):
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={"bigquery": {"project": "p"}},
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.list_tables.side_effect = Exception("dataset not found")

        with pytest.raises(SystemExit) as exc:
            _run_main(["ls-tables", "nope", "--format", "json"])

    assert exc.value.code == 1
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == "FAILED"
    assert "dataset not found" in envelope["error"]


def test_list_tables_alias_works(capsys, list_tables_env):
    _, fetcher = list_tables_env

    _run_main(["list-tables", "my_dataset", "--format", "csv"])

    out = capsys.readouterr().out
    assert "daily_mau\n" in out
    fetcher.list_tables.assert_called_once_with("my_dataset")
