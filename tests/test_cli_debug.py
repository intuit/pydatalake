"""Tests for the --debug CLI flag."""

import json
import logging
from unittest.mock import MagicMock, patch

import pytest

import pydatalake.cli as cli_mod
from pydatalake.cli import main


def _run_main(argv):
    """Run CLI main() with the given argv list."""
    with patch("sys.argv", ["pydatalake"] + argv):
        try:
            main()
        except SystemExit as exc:
            if exc.code != 0:
                raise


@pytest.fixture(autouse=True)
def _reset_debug():
    """Ensure DEBUG is reset after every test."""
    yield
    cli_mod.DEBUG = False


@pytest.fixture()
def query_env():
    """Mock DataFetcher, to_pandas, and config for query tests."""
    with (
        patch(
            "pydatalake.cli._internal.helpers.load_config",
            return_value={
                "databricks": {"cluster_id": "abc-123"},
                "databricks_sql": {
                    "server_hostname": "test.cloud.databricks.com",
                    "http_path": "/sql/1.0/warehouses/test",
                },
            },
        ),
        patch("pydatalake.core._fetcher.DataFetcher") as mock_cls,
        patch("pydatalake.core._dataframe.to_pandas") as mock_to_pandas,
    ):
        fetcher = MagicMock()
        mock_cls.return_value = fetcher
        fetcher.sql.return_value = MagicMock()
        yield mock_cls, fetcher, mock_to_pandas


# ---------------------------------------------------------------------------
# --debug flag is accepted
# ---------------------------------------------------------------------------


def test_debug_flag_accepted(capsys, query_env):
    """--debug does not cause an unrecognised-option error."""
    import pandas as pd

    _, _, mock_to_pandas = query_env
    mock_to_pandas.return_value = pd.DataFrame({"a": [1]})

    _run_main(["--debug", "query", "SELECT 1", "--format", "csv"])
    out = capsys.readouterr().out
    assert "a" in out


# ---------------------------------------------------------------------------
# --debug shows traceback on error
# ---------------------------------------------------------------------------


def test_debug_shows_traceback(capsys, query_env):
    """With --debug, a failing query prints the full traceback to stderr."""
    _, fetcher, _ = query_env
    fetcher.sql.side_effect = RuntimeError("boom from backend")

    with pytest.raises(SystemExit):
        _run_main(["--debug", "query", "SELECT 1", "--format", "csv"])

    err = capsys.readouterr().err
    assert "Traceback" in err or "RuntimeError" in err
    assert "boom from backend" in err


# ---------------------------------------------------------------------------
# Without --debug, traceback is hidden
# ---------------------------------------------------------------------------


def test_no_debug_hides_traceback(capsys, query_env):
    """Without --debug, only the single-line error is shown."""
    _, fetcher, _ = query_env
    fetcher.sql.side_effect = RuntimeError("boom from backend")

    with pytest.raises(SystemExit):
        _run_main(["query", "SELECT 1", "--format", "csv"])

    err = capsys.readouterr().err
    assert "Traceback" not in err
    assert "Error" in err


# ---------------------------------------------------------------------------
# --debug + --format json includes traceback key
# ---------------------------------------------------------------------------


def test_debug_json_no_traceback_in_envelope(capsys, query_env):
    """With --debug --format json, traceback goes to stderr, not the JSON envelope."""
    _, fetcher, _ = query_env
    fetcher.sql.side_effect = RuntimeError("json boom")

    with pytest.raises(SystemExit):
        _run_main(["--debug", "query", "SELECT 1", "--format", "json"])

    captured = capsys.readouterr()
    envelope = json.loads(captured.out)
    assert envelope["status"] == "FAILED"
    assert "traceback" not in envelope
    assert "json boom" in captured.err


# ---------------------------------------------------------------------------
# --debug sets logging level to DEBUG
# ---------------------------------------------------------------------------


def test_debug_sets_logging_level():
    """--debug sets the pydatalake logger to DEBUG."""
    cli_mod._callback(debug=True)
    assert logging.getLogger("pydatalake").level == logging.DEBUG

    # Restore
    logging.getLogger("pydatalake").setLevel(logging.INFO)


# ---------------------------------------------------------------------------
# PYDATALAKE_DEBUG env var
# ---------------------------------------------------------------------------


def test_env_var_activates_debug(capsys, query_env, monkeypatch):
    """PYDATALAKE_DEBUG=1 activates debug mode."""
    monkeypatch.setenv("PYDATALAKE_DEBUG", "1")
    _, fetcher, _ = query_env
    fetcher.sql.side_effect = RuntimeError("env var boom")

    with pytest.raises(SystemExit):
        _run_main(["query", "SELECT 1", "--format", "csv"])

    err = capsys.readouterr().err
    assert "Traceback" in err or "RuntimeError" in err
    assert "env var boom" in err
