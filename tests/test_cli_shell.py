"""Tests for the `pydatalake shell` CLI command."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from pydatalake._lazy import install_extras_hint
from pydatalake.cli import app

runner = CliRunner()


# shell.py imports RemoteSession/RemoteRepl at module level, so patch the names
# in the shell module's namespace where the command looks them up.
def test_shell_builds_session_and_interacts():
    with (
        patch("pydatalake.cli.integrations.shell.RemoteSession") as mock_sess_cls,
        patch("pydatalake.cli.integrations.shell.RemoteRepl") as mock_repl_cls,
    ):
        mock_repl = MagicMock()
        mock_repl_cls.return_value = mock_repl
        result = runner.invoke(app, ["shell", "-c", "cluster-xyz"])
    assert result.exit_code == 0
    mock_sess_cls.assert_called_once()
    assert mock_sess_cls.call_args.kwargs["cluster_id"] == "cluster-xyz"
    mock_repl_cls.assert_called_once_with(mock_sess_cls.return_value)
    mock_repl.interact.assert_called_once_with()


def test_shell_reports_connection_failure():
    with patch(
        "pydatalake.cli.integrations.shell.RemoteSession",
        side_effect=ValueError("No cluster_id found."),
    ):
        result = runner.invoke(app, ["shell"])
    assert result.exit_code != 0
    assert "No cluster_id found." in result.output


def test_shell_keeps_extras_brackets_in_install_hint():
    """Rich reads [dbx] and [local] as style tags unless the error text is escaped."""
    hint = install_extras_hint("dbx", "local")
    with patch(
        "pydatalake.cli.integrations.shell.RemoteSession",
        side_effect=ImportError(f"databricks-sdk is required but is not installed.\n{hint}"),
    ):
        result = runner.invoke(app, ["shell"])
    assert result.exit_code != 0
    assert "[dbx]" in result.output
    assert "[local]" in result.output
