"""Tests for the pdl install-mcp command."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import typer

from pydatalake.cli.integrations import mcp as mcp_module
from pydatalake.cli.integrations.mcp import (
    _MCP_SERVER_KEY,
    _claude_config_path,
    _copy_server_script,
    _ensure_venv,
    _install_mcp_package,
    _patch_claude_config,
    _venv_python,
    install_mcp,
    mcp_is_installed,
    refresh_mcp_if_installed,
)

# ---------------------------------------------------------------------------
# Cross-platform path helpers
# ---------------------------------------------------------------------------


def test_venv_python_windows(monkeypatch):
    monkeypatch.setattr(mcp_module.sys, "platform", "win32")
    result = _venv_python(Path("C:/env"))
    assert result == Path("C:/env") / "Scripts" / "python.exe"


def test_venv_python_macos(monkeypatch):
    """macOS must resolve to the exact pre-fix POSIX layout (backward compat)."""
    monkeypatch.setattr(mcp_module.sys, "platform", "darwin")
    env = Path("/home/u/.pydatalake/mcp-env")
    assert _venv_python(env) == env / "bin" / "python"


def test_venv_python_linux(monkeypatch):
    monkeypatch.setattr(mcp_module.sys, "platform", "linux")
    env = Path("/home/u/.pydatalake/mcp-env")
    assert _venv_python(env) == env / "bin" / "python"


def test_claude_config_path_windows_uses_appdata(monkeypatch):
    monkeypatch.setattr(mcp_module.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", "C:/Users/you/AppData/Roaming")
    result = _claude_config_path()
    assert result == Path("C:/Users/you/AppData/Roaming") / "Claude" / "claude_desktop_config.json"


def test_claude_config_path_windows_falls_back_without_appdata(monkeypatch):
    monkeypatch.setattr(mcp_module.sys, "platform", "win32")
    monkeypatch.delenv("APPDATA", raising=False)
    result = _claude_config_path()
    assert result.parts[-3:] == ("Roaming", "Claude", "claude_desktop_config.json")


def test_claude_config_path_macos_matches_legacy_path(monkeypatch):
    """macOS must resolve to the exact pre-fix path (backward compat)."""
    monkeypatch.setattr(mcp_module.sys, "platform", "darwin")
    expected = (
        Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    )
    assert _claude_config_path() == expected


def test_claude_config_path_linux(monkeypatch):
    monkeypatch.setattr(mcp_module.sys, "platform", "linux")
    expected = Path.home() / ".config" / "Claude" / "claude_desktop_config.json"
    assert _claude_config_path() == expected


# ---------------------------------------------------------------------------
# _ensure_venv
# ---------------------------------------------------------------------------


def test_ensure_venv_skips_when_already_exists(tmp_path):
    fake_python = tmp_path / "mcp-env" / "bin" / "python"
    fake_python.parent.mkdir(parents=True)
    fake_python.touch()

    with (
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch("pydatalake.cli.integrations.mcp.subprocess.run") as mock_run,
    ):
        result = _ensure_venv()

    assert result is False
    mock_run.assert_not_called()


def test_ensure_venv_creates_when_missing(tmp_path):
    fake_python = tmp_path / "mcp-env" / "bin" / "python"

    with (
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch("pydatalake.cli.integrations.mcp._PDL_DATA_DIR", tmp_path),
        patch("pydatalake.cli.integrations.mcp._MCP_ENV_DIR", tmp_path / "mcp-env"),
        patch("pydatalake.cli.integrations.mcp.subprocess.run") as mock_run,
    ):
        mock_run.return_value = subprocess.CompletedProcess([], 0)
        result = _ensure_venv()

    assert result is True
    args = mock_run.call_args[0][0]
    assert "-m" in args
    assert "venv" in args
    assert str(tmp_path / "mcp-env") == args[-1]


def test_ensure_venv_timeout_exits(tmp_path):
    fake_python = tmp_path / "mcp-env" / "bin" / "python"

    with (
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch("pydatalake.cli.integrations.mcp._PDL_DATA_DIR", tmp_path),
        patch("pydatalake.cli.integrations.mcp._MCP_ENV_DIR", tmp_path / "mcp-env"),
        patch(
            "pydatalake.cli.integrations.mcp.subprocess.run",
            side_effect=subprocess.TimeoutExpired("venv", 60),
        ),
        pytest.raises(typer.Exit) as exc,
    ):
        _ensure_venv()

    assert exc.value.exit_code == 1


def test_ensure_venv_nonzero_exits(tmp_path):
    fake_python = tmp_path / "mcp-env" / "bin" / "python"

    with (
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch("pydatalake.cli.integrations.mcp._PDL_DATA_DIR", tmp_path),
        patch("pydatalake.cli.integrations.mcp._MCP_ENV_DIR", tmp_path / "mcp-env"),
        patch(
            "pydatalake.cli.integrations.mcp.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, "venv"),
        ),
        pytest.raises(typer.Exit) as exc,
    ):
        _ensure_venv()

    assert exc.value.exit_code == 1


# ---------------------------------------------------------------------------
# _install_mcp_package
# ---------------------------------------------------------------------------


def test_install_mcp_package_runs_pip(tmp_path):
    fake_python = tmp_path / "bin" / "python"

    with (
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch("pydatalake.cli.integrations.mcp.subprocess.run") as mock_run,
    ):
        mock_run.return_value = subprocess.CompletedProcess([], 0)
        _install_mcp_package()

    args = mock_run.call_args[0][0]
    assert args[0] == str(fake_python)
    assert "pip" in args
    assert "--upgrade" in args
    assert "mcp" in args


def test_install_mcp_package_exits_on_failure(tmp_path):
    fake_python = tmp_path / "bin" / "python"

    with (
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch(
            "pydatalake.cli.integrations.mcp.subprocess.run",
            return_value=subprocess.CompletedProcess([], 1),
        ),
        pytest.raises(typer.Exit) as exc,
    ):
        _install_mcp_package()

    assert exc.value.exit_code == 1


def test_install_mcp_package_timeout_exits(tmp_path):
    fake_python = tmp_path / "bin" / "python"

    with (
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch(
            "pydatalake.cli.integrations.mcp.subprocess.run",
            side_effect=subprocess.TimeoutExpired("pip", 120),
        ),
        pytest.raises(typer.Exit) as exc,
    ):
        _install_mcp_package()

    assert exc.value.exit_code == 1


def test_install_mcp_package_oserror_exits(tmp_path):
    fake_python = tmp_path / "bin" / "python"

    with (
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch(
            "pydatalake.cli.integrations.mcp.subprocess.run",
            side_effect=OSError("no such file"),
        ),
        pytest.raises(typer.Exit) as exc,
    ):
        _install_mcp_package()

    assert exc.value.exit_code == 1


# ---------------------------------------------------------------------------
# _copy_server_script
# ---------------------------------------------------------------------------


def test_copy_server_script_copies_file(tmp_path):
    src = tmp_path / "server.py"
    src.write_text("# MCP server")
    dest = tmp_path / ".pydatalake" / "pydatalake_mcp_server.py"
    dest.parent.mkdir(parents=True)

    with patch("pydatalake.cli.integrations.mcp.importlib.resources.files") as mock_files:
        with patch("pydatalake.cli.integrations.mcp._SERVER_DEST", dest):
            mock_files.return_value.joinpath.return_value = src
            _copy_server_script()

    assert dest.is_file()
    assert dest.read_text() == "# MCP server"


# ---------------------------------------------------------------------------
# _patch_claude_config
# ---------------------------------------------------------------------------


def test_patch_claude_config_creates_file(tmp_path):
    config_path = tmp_path / "claude_desktop_config.json"
    fake_python = tmp_path / "mcp-env" / "bin" / "python"
    server_dest = tmp_path / "pydatalake_mcp_server.py"

    with (
        patch("pydatalake.cli.integrations.mcp._CLAUDE_CONFIG", config_path),
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch("pydatalake.cli.integrations.mcp._SERVER_DEST", server_dest),
    ):
        _patch_claude_config()

    data = json.loads(config_path.read_text())
    assert _MCP_SERVER_KEY in data["mcpServers"]
    entry = data["mcpServers"][_MCP_SERVER_KEY]
    assert entry["command"] == str(fake_python)
    assert entry["args"] == [str(server_dest)]


def test_patch_claude_config_preserves_other_keys(tmp_path):
    config_path = tmp_path / "claude_desktop_config.json"
    initial = {
        "mcpServers": {"other-server": {"command": "/usr/bin/node", "args": []}},
        "preferences": {"theme": "dark"},
    }
    config_path.write_text(json.dumps(initial))
    fake_python = tmp_path / "mcp-env" / "bin" / "python"
    server_dest = tmp_path / "pydatalake_mcp_server.py"

    with (
        patch("pydatalake.cli.integrations.mcp._CLAUDE_CONFIG", config_path),
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch("pydatalake.cli.integrations.mcp._SERVER_DEST", server_dest),
    ):
        _patch_claude_config()

    data = json.loads(config_path.read_text())
    assert data["mcpServers"]["other-server"]["command"] == "/usr/bin/node"
    assert data["preferences"]["theme"] == "dark"
    assert _MCP_SERVER_KEY in data["mcpServers"]


def test_patch_claude_config_updates_existing_entry(tmp_path):
    config_path = tmp_path / "claude_desktop_config.json"
    initial = {
        "mcpServers": {_MCP_SERVER_KEY: {"command": "/old/python", "args": ["/old/server.py"]}}
    }
    config_path.write_text(json.dumps(initial))
    fake_python = tmp_path / "mcp-env" / "bin" / "python"
    server_dest = tmp_path / "pydatalake_mcp_server.py"

    with (
        patch("pydatalake.cli.integrations.mcp._CLAUDE_CONFIG", config_path),
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch("pydatalake.cli.integrations.mcp._SERVER_DEST", server_dest),
    ):
        _patch_claude_config()

    data = json.loads(config_path.read_text())
    entry = data["mcpServers"][_MCP_SERVER_KEY]
    assert entry["command"] == str(fake_python)
    assert entry["args"] == [str(server_dest)]


def test_patch_claude_config_bad_json_exits(tmp_path):
    config_path = tmp_path / "claude_desktop_config.json"
    config_path.write_text("NOT JSON {{{")

    with (
        patch("pydatalake.cli.integrations.mcp._CLAUDE_CONFIG", config_path),
        pytest.raises(typer.Exit) as exc,
    ):
        _patch_claude_config()

    assert exc.value.exit_code == 1


def test_patch_claude_config_trailing_newline(tmp_path):
    config_path = tmp_path / "claude_desktop_config.json"
    fake_python = tmp_path / "bin" / "python"
    server_dest = tmp_path / "server.py"

    with (
        patch("pydatalake.cli.integrations.mcp._CLAUDE_CONFIG", config_path),
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", new=fake_python),
        patch("pydatalake.cli.integrations.mcp._SERVER_DEST", server_dest),
    ):
        _patch_claude_config()

    assert config_path.read_text(encoding="utf-8").endswith("\n")


# ---------------------------------------------------------------------------
# install_mcp (orchestration)
# ---------------------------------------------------------------------------


def test_install_mcp_happy_path():
    with patch("pydatalake.cli.integrations.mcp._ensure_venv", return_value=True) as mock_venv:
        with patch("pydatalake.cli.integrations.mcp._install_mcp_package") as mock_pip:
            with patch("pydatalake.cli.integrations.mcp._copy_server_script") as mock_copy:
                with patch("pydatalake.cli.integrations.mcp._patch_claude_config") as mock_patch:
                    install_mcp()

    mock_venv.assert_called_once()
    mock_pip.assert_called_once()
    mock_copy.assert_called_once()
    mock_patch.assert_called_once()


def test_install_mcp_propagates_exit_from_ensure_venv():
    with (
        patch("pydatalake.cli.integrations.mcp._ensure_venv", side_effect=typer.Exit(1)),
        pytest.raises(typer.Exit) as exc,
    ):
        install_mcp()

    assert exc.value.exit_code == 1


def test_install_mcp_propagates_exit_from_pip():
    with (
        patch("pydatalake.cli.integrations.mcp._ensure_venv", return_value=True),
        patch("pydatalake.cli.integrations.mcp._install_mcp_package", side_effect=typer.Exit(1)),
        pytest.raises(typer.Exit) as exc,
    ):
        install_mcp()

    assert exc.value.exit_code == 1


# ---------------------------------------------------------------------------
# mcp_is_installed / refresh_mcp_if_installed
# ---------------------------------------------------------------------------


def test_mcp_is_installed_true_when_both_artifacts_exist(tmp_path):
    server = tmp_path / "server.py"
    python = tmp_path / "bin" / "python"
    server.touch()
    python.parent.mkdir(parents=True)
    python.touch()

    with (
        patch("pydatalake.cli.integrations.mcp._SERVER_DEST", server),
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", python),
    ):
        assert mcp_is_installed() is True


def test_mcp_is_installed_false_when_artifact_missing(tmp_path):
    server = tmp_path / "server.py"
    server.touch()  # script present, but venv python missing

    with (
        patch("pydatalake.cli.integrations.mcp._SERVER_DEST", server),
        patch("pydatalake.cli.integrations.mcp._MCP_PYTHON", tmp_path / "bin" / "python"),
    ):
        assert mcp_is_installed() is False


def test_refresh_mcp_skips_when_not_installed():
    with (
        patch("pydatalake.cli.integrations.mcp.mcp_is_installed", return_value=False),
        patch("pydatalake.cli.integrations.mcp._copy_server_script") as mock_copy,
        patch("pydatalake.cli.integrations.mcp._patch_claude_config") as mock_patch,
    ):
        refresh_mcp_if_installed()

    mock_copy.assert_not_called()
    mock_patch.assert_not_called()


def test_refresh_mcp_copies_script_without_reinstalling_package():
    """Refresh re-copies the script + config but skips the costly pip/venv steps."""
    with (
        patch("pydatalake.cli.integrations.mcp.mcp_is_installed", return_value=True),
        patch("pydatalake.cli.integrations.mcp._copy_server_script") as mock_copy,
        patch("pydatalake.cli.integrations.mcp._patch_claude_config") as mock_patch,
        patch("pydatalake.cli.integrations.mcp._install_mcp_package") as mock_pip,
        patch("pydatalake.cli.integrations.mcp._ensure_venv") as mock_venv,
    ):
        refresh_mcp_if_installed()

    mock_copy.assert_called_once()
    mock_patch.assert_called_once()
    mock_pip.assert_not_called()
    mock_venv.assert_not_called()


def test_refresh_mcp_swallows_failure_when_installed():
    """A failed refresh must never propagate — the upgrade has already succeeded."""
    with (
        patch("pydatalake.cli.integrations.mcp.mcp_is_installed", return_value=True),
        patch(
            "pydatalake.cli.integrations.mcp._copy_server_script",
            side_effect=OSError("disk full"),
        ),
    ):
        refresh_mcp_if_installed()  # does not raise


def test_refresh_mcp_command_delegates(monkeypatch):
    """The hidden refresh-mcp command delegates to refresh_mcp_if_installed."""
    called = False

    def _fake_refresh():
        nonlocal called
        called = True

    monkeypatch.setattr(mcp_module, "refresh_mcp_if_installed", _fake_refresh)
    mcp_module.refresh_mcp()

    assert called is True
