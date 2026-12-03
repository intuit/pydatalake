"""Tests for pydatalake run CLI command."""

import json
from io import StringIO
from unittest.mock import patch

import pytest

from pydatalake.cli import main
from pydatalake.dbx._remote_exec import RemoteExecutionResult


def _run_main(argv):
    """Run CLI main() with the given argv list."""
    with patch("sys.argv", ["pydatalake"] + argv):
        try:
            main()
        except SystemExit as exc:
            if exc.code != 0:
                raise


def _make_result(stdout="", stderr="", exit_code=0, error_message=None):
    return RemoteExecutionResult(
        status="Finished" if exit_code == 0 else "Error",
        stdout=stdout,
        stderr=stderr,
        error_message=error_message,
        exit_code=exit_code,
    )


@pytest.fixture
def run_env():
    """Mock run_on_databricks and config for run tests."""
    with (
        patch(
            "pydatalake.cli.integrations.run.load_config",
            return_value={"databricks": {"cluster_id": "abc-123"}},
        ),
        patch("pydatalake.cli.integrations.run.run_with_fallback") as mock_run,
    ):
        mock_run.return_value = _make_result(stdout="hello")
        yield mock_run


# ---------------------------------------------------------------------------
# --code flag
# ---------------------------------------------------------------------------


def test_run_code_flag(capsys, run_env):
    _run_main(["run", "--code", "print('hello')"])

    run_env.assert_called_once()
    args = run_env.call_args
    assert args[0][0] == "print('hello')"
    out = capsys.readouterr().out
    assert "hello" in out


# ---------------------------------------------------------------------------
# stdin via '-'
# ---------------------------------------------------------------------------


def test_run_stdin(capsys, run_env):
    with patch("sys.stdin", StringIO("print('from stdin')")):
        _run_main(["run", "-"])

    run_env.assert_called_once()
    args = run_env.call_args
    assert args[0][0] == "print('from stdin')"


# ---------------------------------------------------------------------------
# file still works
# ---------------------------------------------------------------------------


def test_run_file(tmp_path, capsys, run_env):
    py_file = tmp_path / "script.py"
    py_file.write_text("print('from file')")

    _run_main(["run", str(py_file)])

    run_env.assert_called_once()
    args = run_env.call_args
    assert args[0][0] == "print('from file')"


# ---------------------------------------------------------------------------
# Mutual exclusivity
# ---------------------------------------------------------------------------


def test_run_code_and_file_error(tmp_path, capsys, run_env):
    py_file = tmp_path / "script.py"
    py_file.write_text("print(1)")

    with pytest.raises(SystemExit) as exc:
        _run_main(["run", str(py_file), "--code", "print(1)"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "not both" in err


def test_run_no_input_error(capsys):
    with (
        patch(
            "pydatalake.cli.integrations.run.load_config",
            return_value={"databricks": {"cluster_id": "abc-123"}},
        ),
    ):
        with pytest.raises(SystemExit) as exc:
            _run_main(["run"])

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "file" in err.lower() or "code" in err.lower() or "stdin" in err.lower()


# ---------------------------------------------------------------------------
# --format json success
# ---------------------------------------------------------------------------


def test_run_format_json_success(capsys, run_env):
    run_env.return_value = _make_result(stdout="42\n")

    _run_main(["run", "--code", "print(42)", "--format", "json"])

    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["status"] == "SUCCESS"
    assert envelope["stdout"] == "42\n"
    assert envelope["exit_code"] == 0
    assert "execution_time_seconds" in envelope


# ---------------------------------------------------------------------------
# --format json error
# ---------------------------------------------------------------------------


def test_run_format_json_error(capsys, run_env):
    run_env.return_value = _make_result(
        stderr="NameError: name 'x' is not defined",
        exit_code=1,
        error_message="NameError: name 'x' is not defined",
    )

    with pytest.raises(SystemExit) as exc:
        _run_main(["run", "--code", "print(x)", "--format", "json"])

    assert exc.value.code == 1
    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["status"] == "FAILED"
    assert envelope["exit_code"] == 1
    assert "error" in envelope


# ---------------------------------------------------------------------------
# --format json on exception during setup
# ---------------------------------------------------------------------------


def test_run_format_json_exception(capsys, run_env):
    run_env.side_effect = Exception("Cluster not running")

    with pytest.raises(SystemExit) as exc:
        _run_main(["run", "--code", "print(1)", "--format", "json"])

    assert exc.value.code == 1
    out = capsys.readouterr().out
    envelope = json.loads(out)
    assert envelope["status"] == "FAILED"
    assert "Cluster not running" in envelope["error"]
