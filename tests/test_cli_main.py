"""Tests for the CLI entry point's handling of global options before the command."""

from unittest.mock import patch

import pytest

import pydatalake.cli as cli_mod
from pydatalake.cli import _command_name, main


@pytest.fixture(autouse=True)
def _reset_debug():
    """Ensure DEBUG is reset after every test."""
    yield
    cli_mod.DEBUG = False


@pytest.fixture()
def hooks():
    """Mock the app and the hooks main() runs around it."""
    with (
        patch.object(cli_mod, "app") as app,
        patch("pydatalake._skill_sync.sync_skills"),
        patch("pydatalake.cli._internal.connection_status.print_status_panel") as panel,
        patch("pydatalake.cli._internal.connection_status.print_info_footer"),
        patch("pydatalake.cli._internal.update_check.check_for_updates") as update,
    ):
        yield app, panel, update


def _run_main(argv: list[str]) -> None:
    """Run CLI main() with the given argv list."""
    with patch("sys.argv", ["pdl"] + argv):
        main()


# ---------------------------------------------------------------------------
# _command_name
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ([], ""),
        (["status"], "status"),
        (["--debug", "status"], "status"),
        (["--debug", "query", "SELECT 1", "--format", "csv"], "query"),
        (["query", "--debug"], "query"),
        (["--debug"], ""),
        (["--version"], "--version"),
        (["-V"], "-V"),
        (["--debug", "-V"], "-V"),
        (["--version", "query"], "--version"),
        (["--", "status"], "status"),
    ],
)
def test_command_name(args: list[str], expected: str) -> None:
    """The command is the first non-option argument; --version/-V win if they come first."""
    assert _command_name(args) == expected


# ---------------------------------------------------------------------------
# main(): status panel and update check
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["status", "ping", "version"])
def test_global_option_before_status_command_skips_panel_and_update(hooks, command: str) -> None:
    """`pdl --debug status` behaves like `pdl status`: no panel, no update check."""
    _, panel, update = hooks
    _run_main(["--debug", command])
    panel.assert_not_called()
    update.assert_not_called()


@pytest.mark.parametrize("command", ["status", "ping", "version"])
def test_status_command_skips_panel_and_update(hooks, command: str) -> None:
    """A status command without global options skips the panel and update check."""
    _, panel, update = hooks
    _run_main([command])
    panel.assert_not_called()
    update.assert_not_called()


@pytest.mark.parametrize("argv", [["--version"], ["-V"], ["--debug", "--version"]])
def test_version_flag_skips_panel_and_update(hooks, argv: list[str]) -> None:
    """The eager --version / -V flag still counts as a status command."""
    app, panel, update = hooks
    app.side_effect = SystemExit(0)
    with pytest.raises(SystemExit):
        _run_main(argv)
    panel.assert_not_called()
    update.assert_not_called()


@pytest.mark.parametrize("argv", [["upgrade"], ["--debug", "upgrade"]])
def test_upgrade_skips_update_check(hooks, argv: list[str]) -> None:
    """`upgrade` never runs the update check, with or without global options."""
    _, panel, update = hooks
    _run_main(argv)
    panel.assert_called_once()
    update.assert_not_called()


@pytest.mark.parametrize("argv", [["query", "SELECT 1"], ["--debug", "query", "SELECT 1"]])
def test_other_command_shows_panel_and_checks_updates(hooks, argv: list[str]) -> None:
    """Other commands still get the status panel and the update check."""
    _, panel, update = hooks
    _run_main(argv)
    panel.assert_called_once()
    update.assert_called_once()


def test_global_option_before_status_command_on_exit(hooks) -> None:
    """The skip also applies when the command exits through SystemExit."""
    app, panel, update = hooks
    app.side_effect = SystemExit(0)
    with pytest.raises(SystemExit):
        _run_main(["--debug", "status"])
    panel.assert_not_called()
    update.assert_not_called()
