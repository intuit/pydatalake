"""Tests for pydatalake ls-databases CLI command."""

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
def list_databases_env():
    """Mock DataFetcher and config for ls-databases tests."""
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={"bigquery": {"project": "my-gcp-project"}},
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.list_databases.return_value = ["analytics", "my_dataset"]
        fetcher.last_backend_name = "bigquery"
        yield mock_cls, fetcher


def test_list_databases_basic_csv(capsys, list_databases_env):
    _, fetcher = list_databases_env

    _run_main(["ls-databases", "--format", "csv"])

    out = capsys.readouterr().out
    assert "analytics\n" in out
    assert "my_dataset\n" in out


def test_list_databases_json(capsys, list_databases_env):
    _, fetcher = list_databases_env

    _run_main(["ls-databases", "--format", "json"])

    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == "SUCCESS"
    assert envelope["databases"] == ["analytics", "my_dataset"]
    assert envelope["database_count"] == 2
    assert envelope["backend"] == "bigquery"
    assert "execution_time_ms" in envelope


def test_list_databases_calls_fetcher_correctly(list_databases_env):
    mock_cls, fetcher = list_databases_env

    _run_main(["ls-databases", "--format", "csv"])

    fetcher.list_databases.assert_called_once_with()
    assert mock_cls.call_args.kwargs["backend"] == "bigquery"
    assert mock_cls.call_args.kwargs["fallback_backend"] is None


def test_list_databases_json_error(capsys):
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={"bigquery": {"project": "p"}},
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.list_databases.side_effect = Exception("access denied")

        with pytest.raises(SystemExit) as exc:
            _run_main(["ls-databases", "--format", "json"])

    assert exc.value.code == 1
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["status"] == "FAILED"
    assert "access denied" in envelope["error"]


def test_list_databases_alias_works(capsys, list_databases_env):
    _, fetcher = list_databases_env

    _run_main(["list-databases", "--format", "csv"])

    out = capsys.readouterr().out
    assert "analytics\n" in out
    fetcher.list_databases.assert_called_once_with()
