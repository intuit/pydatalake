"""Tests for ``pdl install-menubar`` / ``uninstall-menubar`` and their helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from pydatalake.cli import app
from pydatalake.cli._internal import swiftbar
from pydatalake.cli._internal.swiftbar import pdl_executable
from pydatalake.cli.integrations import menubar as menubar_mod
from pydatalake.cli.integrations.menubar import (
    PLUGIN_FILENAME,
    plugin_script,
    swiftbar_plugin_dir,
)


def _defaults(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")


# ── helpers ──────────────────────────────────────────────────────────────────


def test_plugin_dir_from_defaults(tmp_path: Path) -> None:
    with patch.object(
        menubar_mod.subprocess, "run", return_value=_defaults(f"{tmp_path}\n")
    ) as run:
        assert swiftbar_plugin_dir() == tmp_path
    assert run.call_args.args[0] == ["defaults", "read", "com.ameba.SwiftBar", "PluginDirectory"]


@pytest.mark.parametrize(
    "run_kwargs",
    [
        {"return_value": _defaults(returncode=1)},
        {"return_value": _defaults(stdout="\n")},
        {"side_effect": FileNotFoundError("defaults")},
    ],
)
def test_plugin_dir_none_when_defaults_missing(run_kwargs: dict[str, Any]) -> None:
    with patch.object(menubar_mod.subprocess, "run", **run_kwargs):
        assert swiftbar_plugin_dir() is None


def test_plugin_dir_none_on_timeout() -> None:
    timeout = subprocess.TimeoutExpired(["defaults"], 5)
    with patch.object(menubar_mod.subprocess, "run", side_effect=timeout):
        assert swiftbar_plugin_dir() is None


def test_plugin_dir_none_when_folder_absent(tmp_path: Path) -> None:
    with patch.object(
        menubar_mod.subprocess, "run", return_value=_defaults(str(tmp_path / "gone"))
    ):
        assert swiftbar_plugin_dir() is None


def test_plugin_script_quotes_path() -> None:
    lines = plugin_script("/Users/Jane Doe/bin/pdl", "/usr/bin").splitlines()
    assert lines[0] == "#!/bin/bash"
    assert "# <swiftbar.title>pydatalake</swiftbar.title>" in lines
    assert lines[-1] == "exec '/Users/Jane Doe/bin/pdl' status --live --format swiftbar"


def test_plugin_script_exports_path_before_exec() -> None:
    # SwiftBar's bare PATH hides the databricks CLI the SDK shells out to, which
    # would record a false "failed" for Databricks.
    lines = plugin_script("/u/bin/pdl", "/opt/homebrew/bin:/my dir/bin").splitlines()
    assert lines[-2] == "export PATH='/opt/homebrew/bin:/my dir/bin'"
    assert lines[-1].startswith("exec ")


def test_pdl_executable_prefers_argv0(tmp_path: Path) -> None:
    pdl = tmp_path / "pdl"
    pdl.write_text("#!/bin/sh\n")
    pdl.chmod(0o755)
    with patch.object(swiftbar.sys, "argv", [str(pdl)]):
        assert pdl_executable() == str(pdl)


def test_pdl_executable_uses_the_script_beside_the_interpreter(tmp_path: Path) -> None:
    pdl = tmp_path / "pdl"
    pdl.write_text("#!/bin/sh\n")
    pdl.chmod(0o755)
    with (
        patch.object(swiftbar.sys, "argv", ["/x/pydatalake/__main__.py"]),
        patch.object(swiftbar.sys, "executable", str(tmp_path / "python")),
    ):
        assert pdl_executable() == str(pdl)


def test_pdl_executable_falls_back_to_which(tmp_path: Path) -> None:
    with (
        patch.object(swiftbar.sys, "argv", ["-c"]),
        patch.object(swiftbar.sys, "executable", str(tmp_path / "python")),
        patch.object(swiftbar.shutil, "which", return_value="/x/pdl"),
    ):
        assert pdl_executable() == "/x/pdl"


def test_pdl_executable_raises_when_not_found(tmp_path: Path) -> None:
    with (
        patch.object(swiftbar.sys, "argv", ["-c"]),
        patch.object(swiftbar.sys, "executable", str(tmp_path / "python")),
        patch.object(swiftbar.shutil, "which", return_value=None),
        pytest.raises(RuntimeError),
    ):
        pdl_executable()


# ── commands ─────────────────────────────────────────────────────────────────


def _invoke(args: list[str], *, plugin_dir: Path | None, platform: str = "darwin"):
    with (
        patch.object(menubar_mod.sys, "platform", platform),
        patch.object(menubar_mod, "swiftbar_plugin_dir", return_value=plugin_dir) as find,
        patch.object(menubar_mod, "pdl_executable", return_value="/u/bin/pdl"),
    ):
        result = CliRunner().invoke(app, args)
    return result, find


def test_install_writes_executable_script(tmp_path: Path) -> None:
    result, _ = _invoke(["install-menubar"], plugin_dir=tmp_path)
    script = tmp_path / PLUGIN_FILENAME
    assert result.exit_code == 0
    assert script.stat().st_mode & 0o111
    assert script.read_text().startswith("#!/bin/bash\n")
    assert "Installed" in result.output
    assert "every 10 minutes" in result.output


def test_install_bakes_in_pdl_dir_and_current_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/opt/homebrew/bin:/usr/bin")
    _invoke(["install-menubar"], plugin_dir=tmp_path)
    text = (tmp_path / PLUGIN_FILENAME).read_text()
    assert text == plugin_script("/u/bin/pdl", "/u/bin:/opt/homebrew/bin:/usr/bin")


def test_install_twice_reports_updated(tmp_path: Path) -> None:
    _invoke(["install-menubar"], plugin_dir=tmp_path)
    result, _ = _invoke(["install-menubar"], plugin_dir=tmp_path)
    assert result.exit_code == 0
    assert "Updated" in result.output


def test_install_without_swiftbar_prints_brew_and_exits_1() -> None:
    result, _ = _invoke(["install-menubar"], plugin_dir=None)
    assert result.exit_code == 1
    assert "brew install --cask swiftbar" in result.output
    assert "re-run pdl install-menubar" in result.output


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_install_on_non_macos_fails_gracefully(platform: str, tmp_path: Path) -> None:
    result, find = _invoke(["install-menubar"], plugin_dir=tmp_path, platform=platform)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)  # a clean exit, no traceback
    assert "needs macOS" in result.output
    find.assert_not_called()
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_uninstall_on_non_macos_is_noop(platform: str) -> None:
    result, find = _invoke(["uninstall-menubar"], plugin_dir=None, platform=platform)
    assert result.exit_code == 0
    assert "Nothing to remove" in result.output
    find.assert_not_called()


def test_uninstall_removes_script(tmp_path: Path) -> None:
    (tmp_path / PLUGIN_FILENAME).write_text("x")
    result, _ = _invoke(["uninstall-menubar"], plugin_dir=tmp_path)
    assert result.exit_code == 0
    assert "Removed" in result.output
    assert not (tmp_path / PLUGIN_FILENAME).exists()


@pytest.mark.parametrize("has_swiftbar", [True, False])
def test_uninstall_when_absent_is_ok(has_swiftbar: bool, tmp_path: Path) -> None:
    result, _ = _invoke(["uninstall-menubar"], plugin_dir=tmp_path if has_swiftbar else None)
    assert result.exit_code == 0
    assert "No pydatalake menubar plugin found" in result.output


# ── menubar-reconnect (the Reconnect menu action) ────────────────────────────

_REFRESH = ["open", "-g", "swiftbar://refreshplugin?name=pydatalake"]


def _reconnect(args: list[str], auth_returncode: int = 0):
    with (
        patch.object(menubar_mod, "pdl_executable", return_value="/u/bin/pdl"),
        patch.object(
            menubar_mod.subprocess, "run", return_value=_defaults(returncode=auth_returncode)
        ) as run,
    ):
        result = CliRunner().invoke(app, ["menubar-reconnect", *args])
    return result, [call.args[0] for call in run.call_args_list]


def test_reconnect_runs_auth_then_refreshes_menu() -> None:
    result, commands = _reconnect(["aws"])
    assert result.exit_code == 0
    assert commands == [["/u/bin/pdl", "auth", "-c", "aws"], _REFRESH]


def test_reconnect_refreshes_even_when_auth_fails() -> None:
    result, commands = _reconnect(["databricks"], auth_returncode=1)
    assert result.exit_code == 1
    assert commands[-1] == _REFRESH


def test_reconnect_rejects_unknown_connection() -> None:
    result, commands = _reconnect(["athena"])
    assert result.exit_code == 2
    assert commands == []


def test_reconnect_is_hidden_from_help() -> None:
    assert "menubar-reconnect" not in CliRunner().invoke(app, ["--help"]).output
