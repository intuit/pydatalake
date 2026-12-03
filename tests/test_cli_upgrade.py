"""Tests for pydatalake CLI upgrade command."""

from __future__ import annotations

import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest
import typer

from pydatalake._constants import PACKAGE_NAME
from pydatalake.cli.maintenance.upgrade import (
    _detect_install_method,
    _InstallMethod,
    _run_post_upgrade_step,
    upgrade,
)

# ---------------------------------------------------------------------------
# _detect_install_method
# ---------------------------------------------------------------------------


def _mock_dist(editable: bool = False):
    """Return a mock distribution with optional editable direct_url.json."""
    dist = MagicMock()
    if editable:
        import json

        dist.read_text.return_value = json.dumps(
            {"url": "file:///home/user/pydatalake", "dir_info": {"editable": True}}
        )
    else:
        dist.read_text.return_value = None
    return dist


def test_detect_editable_install():
    with patch(
        "pydatalake.cli.maintenance.upgrade._meta.distribution",
        return_value=_mock_dist(editable=True),
    ):
        assert _detect_install_method() == _InstallMethod.editable


def test_detect_pipx_install():
    pkg_normalized = PACKAGE_NAME.replace(".", "-").lower()
    pipx_output = f"{pkg_normalized} 0.11.7\n"

    with (
        patch("pydatalake.cli.maintenance.upgrade._meta.distribution", return_value=_mock_dist()),
        patch(
            "pydatalake.cli.maintenance.upgrade.shutil.which", return_value="/usr/local/bin/pipx"
        ),
        patch(
            "pydatalake.cli.maintenance.upgrade.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout=pipx_output, stderr=""),
        ),
    ):
        assert _detect_install_method() == _InstallMethod.pipx


def test_detect_pip_when_pipx_does_not_manage_package():
    with (
        patch("pydatalake.cli.maintenance.upgrade._meta.distribution", return_value=_mock_dist()),
        patch(
            "pydatalake.cli.maintenance.upgrade.shutil.which", return_value="/usr/local/bin/pipx"
        ),
        patch(
            "pydatalake.cli.maintenance.upgrade.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout="other-pkg 1.0\n", stderr=""),
        ),
    ):
        assert _detect_install_method() == _InstallMethod.pip


def test_detect_pip_when_pipx_not_installed():
    with (
        patch("pydatalake.cli.maintenance.upgrade._meta.distribution", return_value=_mock_dist()),
        patch("pydatalake.cli.maintenance.upgrade.shutil.which", return_value=None),
    ):
        assert _detect_install_method() == _InstallMethod.pip


def test_detect_pip_when_pipx_list_times_out():
    with (
        patch("pydatalake.cli.maintenance.upgrade._meta.distribution", return_value=_mock_dist()),
        patch(
            "pydatalake.cli.maintenance.upgrade.shutil.which", return_value="/usr/local/bin/pipx"
        ),
        patch(
            "pydatalake.cli.maintenance.upgrade.subprocess.run",
            side_effect=subprocess.TimeoutExpired("pipx", 10),
        ),
    ):
        assert _detect_install_method() == _InstallMethod.pip


# ---------------------------------------------------------------------------
# _run_post_upgrade_step
# ---------------------------------------------------------------------------


def test_run_post_upgrade_step_spawns_fresh_interpreter():
    with patch("pydatalake.cli.maintenance.upgrade.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess([], 0)
        _run_post_upgrade_step("Doing thing...", "do-thing", "thing failed.")

    cmd = mock_run.call_args[0][0]
    assert cmd == [sys.executable, "-m", "pydatalake", "do-thing"]
    assert mock_run.call_args.kwargs["check"] is True


def test_run_post_upgrade_step_warns_on_nonzero_exit(capsys):
    """A non-zero subprocess exit (check=True -> CalledProcessError) must warn, not pass silently."""
    with patch(
        "pydatalake.cli.maintenance.upgrade.subprocess.run",
        side_effect=subprocess.CalledProcessError(1, "do-thing"),
    ):
        _run_post_upgrade_step("Doing thing...", "do-thing", "thing failed. Run [bold]fix[/].")

    captured = capsys.readouterr()
    assert "Warning" in captured.err
    assert "thing failed" in captured.err


# ---------------------------------------------------------------------------
# upgrade command
# ---------------------------------------------------------------------------


def test_upgrade_editable_exits():
    with patch(
        "pydatalake.cli.maintenance.upgrade._detect_install_method",
        return_value=_InstallMethod.editable,
    ):
        with pytest.raises(typer.Exit) as exc:
            upgrade(force=False)
        assert exc.value.exit_code == 1


def test_upgrade_already_up_to_date(capsys):
    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="1.0.0"),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version", return_value="1.0.0"),
    ):
        upgrade(force=False)
    captured = capsys.readouterr()
    assert "Already up to date" in captured.err


def test_upgrade_force_skips_version_check():
    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version") as mock_fetch,
        patch(
            "pydatalake.cli.maintenance.upgrade.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.cli.maintenance.upgrade.update"),
    ):
        upgrade(force=True)
        mock_fetch.assert_not_called()


def test_upgrade_refreshes_mcp():
    """A successful upgrade spawns the MCP refresh in a fresh interpreter."""
    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch(
            "pydatalake.cli.maintenance.upgrade._fetch_latest_version",
            return_value="1.0.0",
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="0.9.0"),
        patch("pydatalake.cli.maintenance.upgrade.subprocess.run") as mock_run,
        patch("pydatalake.cli.maintenance.upgrade.update"),
    ):
        mock_run.return_value = subprocess.CompletedProcess([], 0)
        upgrade(force=False)

        # Three subprocess calls: upgrade, install-skills, refresh-mcp.
        assert mock_run.call_count == 3
        assert mock_run.call_args_list[2][0][0] == [
            sys.executable,
            "-m",
            "pydatalake",
            "refresh-mcp",
        ]


def test_upgrade_runs_pipx_when_detected():
    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pipx,
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="0.9.0"),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version", return_value="1.0.0"),
        patch("pydatalake.cli.maintenance.upgrade.subprocess.run") as mock_run,
        patch("pydatalake.cli.maintenance.upgrade.update"),
    ):
        mock_run.return_value = subprocess.CompletedProcess([], 0)
        upgrade(force=False)

        # First call should be pipx upgrade
        first_call = mock_run.call_args_list[0]
        assert first_call[0][0] == ["pipx", "upgrade", PACKAGE_NAME]


def test_upgrade_runs_pip_when_detected():
    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="0.9.0"),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version", return_value="1.0.0"),
        patch("pydatalake.cli.maintenance.upgrade.subprocess.run") as mock_run,
        patch("pydatalake.cli.maintenance.upgrade.update"),
    ):
        mock_run.return_value = subprocess.CompletedProcess([], 0)
        upgrade(force=False)

        first_call = mock_run.call_args_list[0]
        assert first_call[0][0] == [sys.executable, "-m", "pip", "install", "-U", PACKAGE_NAME]


def test_upgrade_fails_with_nonzero_exit():
    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="0.9.0"),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version", return_value="1.0.0"),
        patch(
            "pydatalake.cli.maintenance.upgrade.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2),
        ),
    ):
        with pytest.raises(typer.Exit) as exc:
            upgrade(force=False)
        assert exc.value.exit_code == 2


def test_upgrade_timeout_exits():
    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="0.9.0"),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version", return_value="1.0.0"),
        patch(
            "pydatalake.cli.maintenance.upgrade.subprocess.run",
            side_effect=subprocess.TimeoutExpired("pip", 120),
        ),
    ):
        with pytest.raises(typer.Exit) as exc:
            upgrade(force=False)
        assert exc.value.exit_code == 1


def test_upgrade_success_syncs_skills():
    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="0.9.0"),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version", return_value="1.0.0"),
        patch("pydatalake.cli.maintenance.upgrade.subprocess.run") as mock_run,
        patch("pydatalake.cli.maintenance.upgrade.update"),
    ):
        mock_run.return_value = subprocess.CompletedProcess([], 0)
        upgrade(force=False)

        # Three subprocess calls: the upgrade itself, then install-skills and refresh-mcp.
        assert mock_run.call_count == 3
        second_call = mock_run.call_args_list[1]
        assert "install-skills" in second_call[0][0]


def test_upgrade_skill_sync_failure_is_nonfatal(capsys):
    call_count = 0

    def _side_effect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return subprocess.CompletedProcess([], 0)
        raise OSError("skill sync failed")

    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="0.9.0"),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version", return_value="1.0.0"),
        patch("pydatalake.cli.maintenance.upgrade.subprocess.run", side_effect=_side_effect),
        patch("pydatalake.cli.maintenance.upgrade.update"),
    ):
        # Should NOT raise (autouse fixture stubs the plugin step)
        upgrade(force=False)
    captured = capsys.readouterr()
    assert "skill sync failed" in captured.err.lower() or "Warning" in captured.err


def test_upgrade_mcp_refresh_failure_is_nonfatal(capsys):
    call_count = 0

    def _side_effect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count < 3:  # upgrade + install-skills succeed
            return subprocess.CompletedProcess([], 0)
        raise OSError("mcp refresh failed")  # refresh-mcp subprocess blows up

    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="0.9.0"),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version", return_value="1.0.0"),
        patch("pydatalake.cli.maintenance.upgrade.subprocess.run", side_effect=_side_effect),
        patch("pydatalake.cli.maintenance.upgrade.update"),
    ):
        # Should NOT raise — a failed MCP refresh must not fail the upgrade.
        upgrade(force=False)
    captured = capsys.readouterr()
    assert "Warning" in captured.err


def test_upgrade_clears_cached_update_flag():
    with (
        patch(
            "pydatalake.cli.maintenance.upgrade._detect_install_method",
            return_value=_InstallMethod.pip,
        ),
        patch("pydatalake.cli.maintenance.upgrade.pkg_version", return_value="0.9.0"),
        patch("pydatalake.cli.maintenance.upgrade._fetch_latest_version", return_value="1.0.0"),
        patch("pydatalake.cli.maintenance.upgrade.subprocess.run") as mock_run,
        patch("pydatalake.cli.maintenance.upgrade.update") as mock_update,
    ):
        mock_run.return_value = subprocess.CompletedProcess([], 0)
        upgrade(force=False)

        mock_update.assert_called_once_with(
            {"cli": {"is_update_available": False, "latest_version": ""}}
        )
