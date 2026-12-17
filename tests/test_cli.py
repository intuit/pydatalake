"""Tests for pydatalake CLI commands."""

import dataclasses
import subprocess
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest
import typer
from typer.testing import CliRunner

from pydatalake import _constants, _site
from pydatalake._constants import (
    TEAM_PRESETS,
    TeamPreset,
)
from pydatalake.cli import app
from pydatalake.cli._internal.connection_status import (
    ATHENA,
    DATABRICKS,
    ConnectionStatus,
)
from pydatalake.cli.auth.config import cfg, config
from pydatalake.cli.auth.login import (
    _login_athena,
    _login_databricks,
    _login_team,
    _print_no_resources_error,
    _select_cluster,
    _select_warehouse,
    _validate_warehouse_access,
    login,
)
from pydatalake.dbx._config import _migrate_legacy_keys
from pydatalake.dbx._config import get as _dbx_cfg_get
from pydatalake.dbx._warehouse import WarehouseInfo
from pydatalake.exceptions import AuthenticationError

# ---------------------------------------------------------------------------
# Test team presets
#
# No presets ship with the package (they are deployment-specific), so the
# preset-driven tests below run against this fixed, neutral set.
# ---------------------------------------------------------------------------

TEST_HOST = "https://example.cloud.databricks.com"
TEST_PROFILE = "pydatalake"
ALT_HOST = "https://alt.cloud.databricks.com"
ALT_PROFILE = "pydatalake-alt"

_FULL_PRESET = TeamPreset(
    host=TEST_HOST,
    profile=TEST_PROFILE,
    server_hostname="example.cloud.databricks.com",
    http_path="/sql/1.0/warehouses/wh000000000001",
    aws_account_id="000000000000",
    aws_role="my_analyst_role",
    aws_profile="default",
    workgroup="primary",
)
_DBX_ONLY_PRESET = TeamPreset(host=TEST_HOST, profile=TEST_PROFILE)
_ALT_PRESET = TeamPreset(
    host=ALT_HOST,
    profile=ALT_PROFILE,
    aws_account_id="111111111111",
    aws_role="my_dev_role",
    aws_profile="default",
    workgroup="primary",
    data_source="alt_catalog",
)

TEST_PRESETS = {
    "full-team": _FULL_PRESET,
    "dbx-only-team": _DBX_ONLY_PRESET,
    "alt-team": _ALT_PRESET,
}


@pytest.fixture(autouse=True)
def _test_team_presets():
    """Install the neutral test presets for every test in this module."""
    with patch.dict(TEAM_PRESETS, TEST_PRESETS, clear=True):
        yield


# ---------------------------------------------------------------------------
# login: both tools missing exits
# ---------------------------------------------------------------------------


def test_login_no_tools_exits_with_message(capsys):
    """Default login exits when neither connection could be configured."""
    with (
        patch("pydatalake.cli.auth.login._check_databricks_cli", return_value=None),
        patch("pydatalake.cli.auth.login._login_athena", return_value=False),
        patch("pydatalake.cli.auth.login.save_status"),
    ):
        with pytest.raises(typer.Exit) as exc:
            login(host=None, profile=None)
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "No connection was configured" in captured.err


def test_login_prompts_for_host_when_no_default_or_saved_config():
    """With no packaged default and no saved host, the flow must ask rather than guess."""
    with (
        patch(
            "pydatalake.cli.auth.login._check_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch("pydatalake.cli.auth.login._check_aws_credentials", return_value=False),
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ) as mock_call,
        patch("pydatalake.cli.auth.login.get_config_section", side_effect=lambda _s: {}),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._select_warehouse"),
        patch("pydatalake.cli.auth.login._print_config"),
        patch(
            "pydatalake.cli.auth.login._prompt",
            return_value="https://prompted.cloud.databricks.com",
        ) as mock_prompt,
    ):
        login(host=None, profile=None)

    mock_prompt.assert_called()
    assert "https://prompted.cloud.databricks.com" in mock_call.call_args[0][0]


def test_login_falls_back_to_saved_host_without_prompting():
    """A saved [databricks] host is reused, so the user is not asked again."""
    with (
        patch(
            "pydatalake.cli.auth.login._check_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch("pydatalake.cli.auth.login._check_aws_credentials", return_value=False),
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ) as mock_call,
        patch(
            "pydatalake.cli.auth.login.get_config_section",
            side_effect=lambda section: (
                {"host": "https://saved.cloud.databricks.com"} if section == "databricks" else {}
            ),
        ),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._select_warehouse"),
        patch("pydatalake.cli.auth.login._print_config"),
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
    ):
        login(host=None, profile=None)

    assert not any("host" in str(call) for call in mock_prompt.call_args_list)
    assert "https://saved.cloud.databricks.com" in mock_call.call_args[0][0]


# ---------------------------------------------------------------------------
# login: uses saved host without prompting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _select_cluster: saves chosen cluster_id
# ---------------------------------------------------------------------------


def test_select_cluster_saves_choice():
    fake_cluster = MagicMock()
    fake_cluster.cluster_name = "my-cluster"
    fake_cluster.cluster_id = "0203-003041-abc123"
    fake_cluster.state.value = "RUNNING"
    fake_cluster.cluster_source.value = "UI"

    other_cluster = MagicMock()
    other_cluster.cluster_name = "other-cluster"
    other_cluster.cluster_id = "0203-003041-xyz789"
    other_cluster.state.value = "TERMINATED"
    other_cluster.cluster_source.value = "UI"

    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = [
        fake_cluster,
        other_cluster,
    ]

    with (
        patch(
            "pydatalake.cli.auth.login.update_config",
            return_value={"cluster_id": "0203-003041-abc123"},
        ) as mock_update,
        patch("pydatalake.cli.auth.login._prompt", return_value="1"),
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_cluster("https://myorg.databricks.com", "DEFAULT")

    mock_update.assert_called_once_with({"databricks": {"cluster_id": "0203-003041-abc123"}})


# ---------------------------------------------------------------------------
# _select_cluster: auto-selects when only one cluster exists
# ---------------------------------------------------------------------------


def test_select_cluster_auto_selects_single():
    fake_cluster = MagicMock()
    fake_cluster.cluster_name = "only-cluster"
    fake_cluster.cluster_id = "0101-single-abc"
    fake_cluster.state.value = "RUNNING"
    fake_cluster.cluster_source.value = "UI"

    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = [fake_cluster]

    with (
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_cluster("https://myorg.databricks.com", "DEFAULT")

    mock_update.assert_called_once_with({"databricks": {"cluster_id": "0101-single-abc"}})
    mock_prompt.assert_not_called()


# ---------------------------------------------------------------------------
# _select_cluster: a site module can add columns to the cluster table
# ---------------------------------------------------------------------------


def test_select_cluster_shows_site_columns(capsys, monkeypatch):
    clusters = []
    for name, mode in (("alpha", "USER_ISOLATION"), ("beta", None)):
        cluster = MagicMock()
        cluster.cluster_name = name
        cluster.cluster_id = f"id-{name}"
        cluster.state.value = "RUNNING"
        cluster.cluster_source.value = "UI"
        cluster.data_security_mode = MagicMock(value=mode) if mode else None
        clusters.append(cluster)
    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = clusters
    monkeypatch.setattr(
        _site, "cluster_columns", {"Access mode": lambda c: c.data_security_mode or "none"}
    )

    with (
        patch("pydatalake.cli.auth.login.update_config", return_value={}),
        patch("pydatalake.cli.auth.login._prompt", return_value="1"),
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_cluster("https://myorg.databricks.com", "DEFAULT")

    shown = capsys.readouterr().err
    assert "Access mode" in shown
    assert "USER_ISOLATION" in shown
    assert "none" in shown


# ---------------------------------------------------------------------------
# _select_cluster: SDK error is handled gracefully
# ---------------------------------------------------------------------------


def test_select_cluster_sdk_error_graceful(capsys):
    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.clusters.list.side_effect = Exception(
        "connection refused"
    )

    with patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}):
        _select_cluster("https://myorg.databricks.com", "DEFAULT")

    captured = capsys.readouterr()
    assert "Could not list clusters" in captured.err
    assert "pydatalake config -c" in captured.err


# ---------------------------------------------------------------------------
# _select_warehouse: auto-selects when only one warehouse exists
# ---------------------------------------------------------------------------


def test_select_warehouse_auto_selects_single():
    from pydatalake.cli.auth.login import _select_warehouse

    fake_wh = MagicMock()
    fake_wh.name = "only-warehouse"
    fake_wh.id = "abc123"
    fake_wh.state.value = "RUNNING"

    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.warehouses.list.return_value = [fake_wh]

    with (
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_warehouse("https://myorg.databricks.com", "DEFAULT")

    mock_update.assert_called_once_with(
        {
            "databricks_sql": {
                "server_hostname": "myorg.databricks.com",
                "http_path": "/sql/1.0/warehouses/abc123",
            }
        }
    )
    mock_prompt.assert_not_called()


# ---------------------------------------------------------------------------
# _select_cluster: auto-selects running cluster when team is set
# ---------------------------------------------------------------------------


def test_select_cluster_team_auto_selects_running():
    running = MagicMock()
    running.cluster_name = "running-cluster"
    running.cluster_id = "run-123"
    running.state.value = "RUNNING"
    running.cluster_source.value = "UI"

    terminated = MagicMock()
    terminated.cluster_name = "stopped-cluster"
    terminated.cluster_id = "term-456"
    terminated.state.value = "TERMINATED"
    terminated.cluster_source.value = "UI"

    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = [
        terminated,
        running,
    ]

    with (
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_cluster("https://myorg.databricks.com", "DEFAULT", team="dbx-only-team")

    mock_update.assert_called_once_with({"databricks": {"cluster_id": "run-123"}})
    mock_prompt.assert_not_called()


# ---------------------------------------------------------------------------
# _select_cluster: job clusters are not offered
# ---------------------------------------------------------------------------


def test_select_cluster_skips_job_clusters():
    job = MagicMock()
    job.cluster_name = "job-run"
    job.cluster_id = "job-id"
    job.state.value = "RUNNING"
    job.cluster_source.value = "JOB"

    interactive = MagicMock()
    interactive.cluster_name = "interactive"
    interactive.cluster_id = "ui-id"
    interactive.state.value = "TERMINATED"
    interactive.cluster_source.value = "UI"

    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = [job, interactive]

    with (
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_cluster("https://myorg.databricks.com", "DEFAULT", auto=True)

    mock_update.assert_called_once_with({"databricks": {"cluster_id": "ui-id"}})


# ---------------------------------------------------------------------------
# _select_cluster: falls back to first when none running (team mode)
# ---------------------------------------------------------------------------


def test_select_cluster_team_falls_back_to_first():
    c1 = MagicMock()
    c1.cluster_name = "alpha"
    c1.cluster_id = "alpha-id"
    c1.state.value = "TERMINATED"
    c1.cluster_source.value = "UI"

    c2 = MagicMock()
    c2.cluster_name = "beta"
    c2.cluster_id = "beta-id"
    c2.state.value = "TERMINATED"
    c2.cluster_source.value = "UI"

    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = [c1, c2]

    with (
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_cluster("https://myorg.databricks.com", "DEFAULT", team="dbx-only-team")

    mock_update.assert_called_once_with({"databricks": {"cluster_id": "alpha-id"}})
    mock_prompt.assert_not_called()


# ---------------------------------------------------------------------------
# _select_warehouse: auto-selects running warehouse when team is set
# ---------------------------------------------------------------------------


def test_select_warehouse_team_auto_selects_running():
    running_wh = MagicMock()
    running_wh.name = "running-wh"
    running_wh.id = "run-wh-123"
    running_wh.state.value = "RUNNING"

    stopped_wh = MagicMock()
    stopped_wh.name = "stopped-wh"
    stopped_wh.id = "stop-wh-456"
    stopped_wh.state.value = "STOPPED"

    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.warehouses.list.return_value = [
        stopped_wh,
        running_wh,
    ]

    with (
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_warehouse("https://myorg.databricks.com", "DEFAULT", team="dbx-only-team")

    mock_update.assert_called_once_with(
        {
            "databricks_sql": {
                "server_hostname": "myorg.databricks.com",
                "http_path": "/sql/1.0/warehouses/run-wh-123",
            }
        }
    )
    mock_prompt.assert_not_called()


# ---------------------------------------------------------------------------
# _print_no_resources_error: shows access_help when team is set
# ---------------------------------------------------------------------------


def test_no_resources_error_with_access_help(capsys):
    with pytest.raises(typer.Exit) as exc:
        _print_no_resources_error(
            "SQL warehouses",
            team="dbx-only-team",
            access_help="Custom: ask your admin.",
        )
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "No SQL warehouses are accessible" in captured.err
    assert "Custom: ask your admin." in captured.err
    assert "pydatalake login --preset dbx-only-team" in captured.err


def test_no_resources_error_default_fallback(capsys):
    with pytest.raises(typer.Exit) as exc:
        _print_no_resources_error("SQL warehouses", team="dbx-only-team")
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "No SQL warehouses are accessible" in captured.err
    assert "Ask whoever administers your Databricks workspace" in captured.err
    assert "pydatalake login --preset dbx-only-team" in captured.err


def test_no_resources_error_without_team(capsys):
    _print_no_resources_error("SQL warehouses")
    captured = capsys.readouterr()
    assert "No SQL warehouses found" in captured.err


# ---------------------------------------------------------------------------
# _select_warehouse: no warehouses with team exits
# ---------------------------------------------------------------------------


def test_select_warehouse_no_warehouses_team_shows_help(capsys):
    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.warehouses.list.return_value = []

    with pytest.raises(typer.Exit) as exc:
        with patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}):
            _select_warehouse(
                "https://myorg.databricks.com",
                "DEFAULT",
                team="dbx-only-team",
            )
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "No SQL warehouses are accessible" in captured.err
    assert "Ask whoever administers your Databricks workspace" in captured.err


# ---------------------------------------------------------------------------
# config: persists host
# ---------------------------------------------------------------------------


def test_config_stores_host():
    with patch("pydatalake.cli.auth.config.update_config") as mock_update:
        config(host="https://newhost.databricks.com")

    mock_update.assert_called_once_with({"databricks": {"host": "https://newhost.databricks.com"}})


# ---------------------------------------------------------------------------
# config: stores Athena params in [athena] section
# ---------------------------------------------------------------------------


def test_config_stores_athena_params():
    with patch("pydatalake.cli.auth.config.update_config") as mock_update:
        config(database="my_db", region="us-east-1", workgroup="my_wg")

    mock_update.assert_called_once_with(
        {"athena": {"database": "my_db", "region": "us-east-1", "workgroup": "my_wg"}}
    )


# ---------------------------------------------------------------------------
# config --show: renders sections
# ---------------------------------------------------------------------------


def test_config_show_with_athena(capsys):
    with patch(
        "pydatalake.cli.auth.config.load_config",
        return_value={
            "databricks": {"cluster_id": "abc"},
            "athena": {"database": "my_db", "region": "us-east-1"},
        },
    ):
        config(show=True)

    captured = capsys.readouterr()
    assert "athena" in captured.err or "athena" in captured.out
    assert "my_db" in captured.err or "my_db" in captured.out


# ---------------------------------------------------------------------------
# config: stores SQL warehouse params in [databricks_sql] section
# ---------------------------------------------------------------------------


def test_config_stores_sql_warehouse_params():
    with patch("pydatalake.cli.auth.config.update_config") as mock_update:
        config(server_hostname="test.databricks.com", http_path="/sql/1.0/warehouses/wh1")

    mock_update.assert_called_once_with(
        {
            "databricks_sql": {
                "server_hostname": "test.databricks.com",
                "http_path": "/sql/1.0/warehouses/wh1",
            }
        }
    )


# ---------------------------------------------------------------------------
# cfg alias
# ---------------------------------------------------------------------------


def test_cfg_alias_stores_host():
    """The 'cfg' alias delegates to 'config'."""
    with patch("pydatalake.cli.auth.config.update_config") as mock_update:
        cfg(host="https://alias.databricks.com")

    mock_update.assert_called_once_with({"databricks": {"host": "https://alias.databricks.com"}})


# ---------------------------------------------------------------------------
# login: unified flow (both backends)
# ---------------------------------------------------------------------------


def test_login_default_runs_both_backends():
    """login() with no flags runs Athena then Databricks."""
    with (
        patch(
            "pydatalake.cli.auth.login._check_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch("pydatalake.cli.auth.login._check_aws_credentials", return_value=True),
        patch("pydatalake.cli.auth.login._login_databricks") as mock_dbx,
        patch("pydatalake.cli.auth.login._login_athena") as mock_athena,
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        login(host=None, profile=None)

    mock_dbx.assert_called_once()
    mock_athena.assert_called_once()


def test_login_default_skips_databricks_when_cli_missing(capsys):
    """Missing databricks CLI produces warning, still runs Athena."""
    with (
        patch("pydatalake.cli.auth.login._check_databricks_cli", return_value=None),
        patch("pydatalake.cli.auth.login._check_aws_credentials", return_value=True),
        patch("pydatalake.cli.auth.login._login_athena") as mock_athena,
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        login(host=None, profile=None)

    mock_athena.assert_called_once()
    captured = capsys.readouterr()
    assert "Databricks CLI not found" in captured.err


def test_login_continues_to_databricks_when_aws_setup_skipped(capsys):
    """Skipping the AWS step still runs the Databricks step."""
    with (
        patch(
            "pydatalake.cli.auth.login._check_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch("pydatalake.cli.auth.login._login_athena", return_value=False),
        patch("pydatalake.cli.auth.login._login_databricks") as mock_dbx,
        patch("pydatalake.cli.auth.login.save_status"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        login(host=None, profile=None)

    mock_dbx.assert_called_once()
    captured = capsys.readouterr()
    assert "Skipping AWS" in captured.err


def test_login_print_config_called_once():
    """In the unified flow, _print_config is called exactly once."""
    with (
        patch(
            "pydatalake.cli.auth.login._check_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch("pydatalake.cli.auth.login._check_aws_credentials", return_value=True),
        patch("pydatalake.cli.auth.login._login_databricks"),
        patch("pydatalake.cli.auth.login._login_athena"),
        patch("pydatalake.cli.auth.login._print_config") as mock_print,
    ):
        login(host=None, profile=None)

    mock_print.assert_called_once()


def test_login_host_flag_skips_host_prompt():
    """--host flag skips the host prompt; profile is auto-resolved (no prompts)."""
    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._select_warehouse"),
        patch("pydatalake.cli.auth.login._print_config"),
        patch("pydatalake.cli.auth.login._prompt", return_value="pydatalake") as mock_prompt,
    ):
        login(host="https://myorg.cloud.databricks.com", profile=None)

    # No prompts (host via flag, profile auto-resolved)
    assert mock_prompt.call_count == 0


def test_login_athena_saves_config():
    """_login_athena() prompts for account/role/workgroup and saves to config."""
    prompt_values = iter(["999999999999", "my_role", "my-workgroup"])
    with (
        patch(
            "pydatalake.cli.auth.login._prompt",
            side_effect=lambda msg, **kw: next(prompt_values),
        ),
        patch("pydatalake.cli.auth.login.get_config_section", side_effect=lambda _s: {}),
        patch("pydatalake.auth.validate_credentials") as mock_validate,
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
    ):
        _login_athena()

    mock_validate.assert_called_once_with("999999999999", "my_role", "default", force_auth=True)
    mock_update.assert_called_once_with(
        {
            "athena": {
                "aws_account_id": "999999999999",
                "aws_role": "my_role",
                "aws_profile": "default",
                "workgroup": "my-workgroup",
            }
        }
    )


def test_login_athena_allow_skip_returns_false_on_skip():
    """_login_athena(allow_skip=True) returns False when user presses Enter (no saved config)."""
    with (
        patch("pydatalake.cli.auth.login._prompt", return_value="skip"),
        patch("pydatalake.cli.auth.login.get_config_section", side_effect=lambda _s: {}),
    ):
        assert _login_athena(allow_skip=True) is False


def test_login_athena_allow_skip_returns_false_on_empty():
    """_login_athena(allow_skip=True) returns False on empty input."""
    with (
        patch("pydatalake.cli.auth.login._prompt", return_value=""),
        patch("pydatalake.cli.auth.login.get_config_section", side_effect=lambda _s: {}),
    ):
        assert _login_athena(allow_skip=True) is False


def test_login_athena_allow_skip_proceeds_when_account_typed():
    """_login_athena(allow_skip=True) configures AWS when user types an account ID."""
    prompt_values = iter(["999999999999", "my_role", "my-workgroup"])
    with (
        patch(
            "pydatalake.cli.auth.login._prompt",
            side_effect=lambda msg, **kw: next(prompt_values),
        ),
        patch("pydatalake.cli.auth.login.get_config_section", side_effect=lambda _s: {}),
        patch("pydatalake.auth.validate_credentials") as mock_validate,
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
    ):
        result = _login_athena(allow_skip=True)

    assert result is True
    mock_validate.assert_called_once_with("999999999999", "my_role", "default", force_auth=True)
    mock_update.assert_called_once()


def test_login_athena_allow_skip_uses_saved_account_as_default():
    """_login_athena(allow_skip=True) uses saved account ID as default (no skip prompt)."""
    prompt_calls: list[tuple[str, str | None]] = []

    def _capture_prompt(msg: str, **kw: str) -> str:
        prompt_calls.append((msg, kw.get("default")))
        return kw.get("default", "")

    saved = {"aws_account_id": "111111111111", "aws_role": "saved_role", "workgroup": "saved-wg"}
    with (
        patch("pydatalake.cli.auth.login._prompt", side_effect=_capture_prompt),
        patch("pydatalake.cli.auth.login.get_config_section", return_value=saved),
        patch("pydatalake.auth.validate_credentials"),
        patch("pydatalake.cli.auth.login.update_config"),
    ):
        result = _login_athena(allow_skip=True)

    assert result is True
    # First prompt should show saved account ID, not "skip"
    assert prompt_calls[0] == ("AWS account ID", "111111111111")


def test_login_default_skip_aws_saves_not_configured():
    """Default login flow: skipping AWS saves not_configured status."""
    with (
        patch("pydatalake.cli.auth.login._login_athena", return_value=True),
        patch("pydatalake.cli.auth.login._login_athena", return_value=False),
        patch(
            "pydatalake.cli.auth.login._check_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch("pydatalake.cli.auth.login._login_databricks"),
        patch("pydatalake.cli.auth.login._print_config"),
        patch("pydatalake.cli.auth.login.save_status") as mock_save,
    ):
        login(host=None, profile=None)

    mock_save.assert_any_call(ATHENA, ConnectionStatus.not_configured)


# ---------------------------------------------------------------------------
# Backward-compat: [databricks] section + legacy top-level fallback
# ---------------------------------------------------------------------------


def test_get_reads_from_databricks_section(tmp_path):
    """get('host') reads from [databricks] section."""
    config_file = tmp_path / ".pydatalake.toml"
    config_file.write_text('[databricks]\nhost = "https://nested.databricks.com"\n')

    with patch("pydatalake.dbx._config.CONFIG_PATH", config_file):
        assert _dbx_cfg_get("host") == "https://nested.databricks.com"


def test_get_falls_back_to_top_level(tmp_path):
    """get('host') falls back to top-level for old configs."""
    config_file = tmp_path / ".pydatalake.toml"
    config_file.write_text('host = "https://legacy.databricks.com"\n')

    with patch("pydatalake.dbx._config.CONFIG_PATH", config_file):
        assert _dbx_cfg_get("host") == "https://legacy.databricks.com"


def test_get_prefers_nested_over_top_level(tmp_path):
    """get('host') prefers [databricks] over top-level."""
    config_file = tmp_path / ".pydatalake.toml"
    config_file.write_text(
        'host = "https://old.databricks.com"\n\n[databricks]\nhost = "https://new.databricks.com"\n'
    )

    with patch("pydatalake.dbx._config.CONFIG_PATH", config_file):
        assert _dbx_cfg_get("host") == "https://new.databricks.com"


def test_migrate_legacy_keys_moves_to_databricks():
    """_migrate_legacy_keys moves top-level keys into config['databricks']."""
    cfg = {"host": "https://h", "profile": "p", "cluster_id": "c", "other": "x"}
    result = _migrate_legacy_keys(cfg)

    assert "host" not in result
    assert "profile" not in result
    assert "cluster_id" not in result
    assert result["other"] == "x"
    assert result["databricks"] == {"host": "https://h", "profile": "p", "cluster_id": "c"}


def test_migrate_legacy_keys_preserves_existing_nested():
    """_migrate_legacy_keys does not overwrite values already in [databricks]."""
    cfg = {"host": "old", "databricks": {"host": "new", "profile": "p"}}
    result = _migrate_legacy_keys(cfg)

    assert result["databricks"]["host"] == "new"
    assert result["databricks"]["profile"] == "p"


def test_update_triggers_migration(tmp_path):
    """update() migrates legacy top-level keys into [databricks]."""
    from pydatalake.dbx._config import update

    config_file = tmp_path / ".pydatalake.toml"
    config_file.write_text('host = "https://legacy.databricks.com"\nprofile = "DEFAULT"\n')

    with patch("pydatalake.dbx._config.CONFIG_PATH", config_file):
        result = update({})

    assert "host" not in result
    assert result["databricks"]["host"] == "https://legacy.databricks.com"
    assert result["databricks"]["profile"] == "DEFAULT"


# ---------------------------------------------------------------------------
# login --team: team preset login
# ---------------------------------------------------------------------------


def test_login_team_writes_config_and_runs_auth():
    """--team replaces preset sections wholesale, then runs databricks + AWS auth."""
    preset = TEAM_PRESETS["full-team"]
    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ) as mock_call,
        patch("pydatalake.auth.validate_credentials") as mock_validate,
        patch("pydatalake.cli.auth.login.replace_sections") as mock_replace,
        patch("pydatalake.cli.auth.login.set_team") as mock_set_team,
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
        patch("pydatalake.cli.auth.login._validate_warehouse_access"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        _login_team("full-team")

    # Base sections are REPLACED wholesale (drops any stale prior-team keys);
    # the team name is set separately (merges into [cli]); databricks_sql is
    # written via update_config only after warehouse validation.
    full_cfg = preset.to_config()
    sql_cfg = full_cfg.pop("databricks_sql")
    mock_replace.assert_called_once_with(full_cfg)
    mock_set_team.assert_called_once_with("full-team")
    mock_update.assert_called_once_with({"databricks_sql": sql_cfg})
    mock_call.assert_called_once_with(
        [
            "/usr/local/bin/databricks",
            "auth",
            "login",
            "--host",
            preset.host,
            "--profile",
            preset.profile,
        ],
        timeout=60,
    )
    mock_validate.assert_called_once_with(
        preset.aws_account_id, preset.aws_role, preset.aws_profile, force_auth=True
    )


def test_login_team_aws_failure_shows_the_teams_help(capsys):
    preset = dataclasses.replace(
        TEAM_PRESETS["full-team"], aws_access_help="Ask for the role in\n#acme-data."
    )
    with (
        patch.dict(TEAM_PRESETS, {"full-team": preset}),
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.auth.validate_credentials", side_effect=AuthenticationError("denied")),
        patch("pydatalake.cli.auth.login.replace_sections"),
        patch("pydatalake.cli.auth.login.set_team"),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login.save_status"),
        patch("pydatalake.cli.auth.login._validate_warehouse_access"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        _login_team("full-team")

    shown = capsys.readouterr().err
    assert "denied\n  Ask for the role in\n  #acme-data.\n  Continuing with Databricks." in shown


def test_login_team_switch_drops_prior_team_keys(tmp_path, monkeypatch):
    """Switching teams clears a prior team's stale keys (data_source, cluster_id).

    Regression for the bug where logging in as alt-team then full-team
    left athena.data_source=alt_catalog and the e2e cluster_id in the active config.
    Exercises the real config round-trip (replace_sections + set_team).
    """
    config_path = tmp_path / ".pydatalake.toml"
    monkeypatch.setattr("pydatalake.dbx._config.CONFIG_PATH", config_path)

    # Seed config as if alt-team logged in (e2e data_source + cluster),
    # plus an update-check key that must survive.
    from pydatalake.dbx._config import load_config as real_load_config
    from pydatalake.dbx._config import save_config as real_save_config

    real_save_config(
        {
            "cli": {"team": "alt-team", "last_update_check": "2026-06-09T18:00:00Z"},
            "connections": {"athena_refreshed_at": "2026-06-09T18:00:00Z"},
            "databricks": {"host": "e2e", "profile": "pydatalake-e2e", "cluster_id": "0218-e2e"},
            "athena": {"aws_account_id": "111111111111", "data_source": "alt_catalog"},
        }
    )

    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.auth.validate_credentials"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._validate_warehouse_access"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        _login_team("full-team")

    final = real_load_config()
    # Stale e2e keys are gone.
    assert "data_source" not in final["athena"]
    assert "cluster_id" not in final["databricks"]
    # Prod values written.
    assert final["athena"]["aws_account_id"] == "000000000000"
    assert final["databricks"]["profile"] == "pydatalake"
    # Team updated; unrelated [cli] keys preserved (set_team merges).
    assert final["cli"]["team"] == "full-team"
    assert final["cli"]["last_update_check"] == "2026-06-09T18:00:00Z"
    # The stale pre-#188 athena_refreshed_at is pruned when the team login stamps
    # authed_at (self-heal), and a real athena_authed_at is written instead.
    assert "athena_refreshed_at" not in final["connections"]
    assert "athena_authed_at" in final["connections"]


def test_login_team_stakeholders_writes_config_and_prompts_resource_selection():
    """--team dbx-only-team is DBX-only: skips Athena, runs OAuth, prompts
    for cluster/warehouse."""
    preset = TEAM_PRESETS["dbx-only-team"]
    with (
        patch("pydatalake.auth.validate_credentials") as mock_validate,
        patch("pydatalake.cli.auth.login.replace_sections") as mock_replace,
        patch("pydatalake.cli.auth.login.set_team") as mock_set_team,
        patch("pydatalake.cli.auth.login.load_config", return_value={}),
        patch("pydatalake.cli.auth.login.save_config"),
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.cli.auth.login._select_cluster") as mock_cluster,
        patch("pydatalake.cli.auth.login._select_warehouse") as mock_warehouse,
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        _login_team("dbx-only-team")

    # Preset sections replaced wholesale (only databricks — DBX-only team), and
    # the team name set separately.
    cfg = preset.to_config()
    mock_replace.assert_called_once_with(cfg)
    mock_set_team.assert_called_once_with("dbx-only-team")
    assert "databricks" in cfg
    assert "athena" not in cfg
    assert "databricks_sql" not in cfg

    # Should prompt for cluster and warehouse since http_path is not preset
    mock_cluster.assert_called_once_with(
        preset.host, preset.profile, team="dbx-only-team", access_help=preset.access_help
    )
    mock_warehouse.assert_called_once_with(
        preset.host, preset.profile, team="dbx-only-team", access_help=preset.access_help
    )

    # Should NOT call validate_credentials (no AWS for this team)
    mock_validate.assert_not_called()


def test_login_team_warehouse_preset_without_cluster_id_selects_cluster():
    """A warehouse preset that omits cluster_id still persists one after OAuth.

    full-team sets http_path but no cluster_id, so _select_cluster must run
    (auto-selecting) to keep sparkremote / RemoteSession working.
    """
    preset = TEAM_PRESETS["full-team"]
    assert preset.http_path and preset.cluster_id is None  # guards the fixture
    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.auth.validate_credentials"),
        patch("pydatalake.cli.auth.login.replace_sections"),
        patch("pydatalake.cli.auth.login.set_team"),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._validate_warehouse_access"),
        patch("pydatalake.cli.auth.login._select_cluster") as mock_cluster,
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        _login_team("full-team")

    mock_cluster.assert_called_once_with(
        preset.host, preset.profile, team="full-team", access_help=preset.access_help
    )


def test_login_team_warehouse_preset_with_cluster_id_skips_selection():
    """A warehouse preset that already sets cluster_id does not re-select it.

    to_config() persists the pinned cluster_id, so _select_cluster is skipped
    (no needless SDK call). No shipped preset pins a cluster today, so the
    preset is synthesized to keep the branch covered.
    """
    preset = TeamPreset(
        host=ALT_HOST,
        profile=ALT_PROFILE,
        cluster_id="0218-054518-pks55kaq",
        http_path="/sql/1.0/warehouses/4bced85bac972c5b",
    )
    with (
        patch.dict(TEAM_PRESETS, {"pinned-cluster": preset}),
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.auth.validate_credentials"),
        patch("pydatalake.cli.auth.login.replace_sections"),
        patch("pydatalake.cli.auth.login.set_team"),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._validate_warehouse_access"),
        patch("pydatalake.cli.auth.login._select_cluster") as mock_cluster,
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        _login_team("pinned-cluster")

    mock_cluster.assert_not_called()


def test_login_team_invalid_name_exits(capsys):
    """Unknown team name prints available teams and exits."""
    with pytest.raises(typer.Exit) as exc:
        login(host=None, profile=None, team="nonexistent")
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "Unknown preset" in captured.err
    assert "full-team" in captured.err
    assert "dbx-only-team" in captured.err


def test_login_team_skips_prompts():
    """--team never calls _prompt."""
    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.auth.validate_credentials"),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._validate_warehouse_access"),
        patch("pydatalake.cli.auth.login._print_config"),
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
    ):
        login(host=None, profile=None, team="full-team")

    mock_prompt.assert_not_called()


def test_login_team_no_databricks_cli_exits(capsys):
    """--team exits when databricks CLI is not installed."""
    with (
        patch("shutil.which", return_value=None),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.auth.validate_credentials"),
    ):
        with pytest.raises(typer.Exit) as exc:
            login(host=None, profile=None, team="full-team")
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "Databricks CLI not found" in captured.err


def test_login_team_databricks_auth_failure_exits():
    """--team exits when databricks auth login fails."""
    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 1),
        ),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.auth.validate_credentials"),
    ):
        with pytest.raises(typer.Exit) as exc:
            login(host=None, profile=None, team="full-team")
    assert exc.value.exit_code == 1


def test_login_team_overrides_host_profile_flags():
    """--team ignores --host and --profile flags, uses preset values."""
    preset = TEAM_PRESETS["full-team"]
    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ) as mock_call,
        patch("pydatalake.auth.validate_credentials"),
        patch("pydatalake.cli.auth.login.replace_sections") as mock_replace,
        patch("pydatalake.cli.auth.login.set_team"),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._validate_warehouse_access"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        login(host="https://other.com", profile="OTHER", team="full-team")

    # Config should use preset values, not the passed flags
    full_cfg = preset.to_config()
    full_cfg.pop("databricks_sql")  # written separately after validation
    mock_replace.assert_called_once_with(full_cfg)
    cmd_args = mock_call.call_args[0][0]
    assert preset.host in cmd_args
    assert "https://other.com" not in cmd_args


# ---------------------------------------------------------------------------
# _validate_warehouse_access: team preset warehouse validation
# ---------------------------------------------------------------------------


def test_validate_warehouse_access_ok():
    """Preset warehouse is in the accessible list — no error."""
    from pydatalake._constants import TeamPreset
    from pydatalake.dbx._warehouse import WarehouseInfo

    preset = TeamPreset(
        host="https://myorg.databricks.com",
        profile="pydatalake",
        server_hostname="myorg.databricks.com",
        http_path="/sql/1.0/warehouses/abc123",
    )
    warehouses = [WarehouseInfo(id="abc123", name="main-wh", state="RUNNING")]

    with patch("pydatalake.cli.auth.login._fetch_warehouses", return_value=warehouses):
        _validate_warehouse_access(preset, "test-team")  # should not raise


def test_validate_warehouse_access_denied(capsys):
    """Preset warehouse is NOT accessible — exits with error and sets status to failed."""
    from pydatalake._constants import TeamPreset
    from pydatalake.dbx._warehouse import WarehouseInfo

    preset = TeamPreset(
        host="https://myorg.databricks.com",
        profile="pydatalake",
        server_hostname="myorg.databricks.com",
        http_path="/sql/1.0/warehouses/abc123",
    )
    warehouses = [WarehouseInfo(id="other-wh", name="other", state="RUNNING")]

    with (
        patch("pydatalake.cli.auth.login._fetch_warehouses", return_value=warehouses),
        patch("pydatalake.cli.auth.login.save_status") as mock_save,
    ):
        with pytest.raises(typer.Exit) as exc:
            _validate_warehouse_access(preset, "test-team")

    assert exc.value.exit_code == 1
    mock_save.assert_called_once_with(DATABRICKS, ConnectionStatus.failed)
    captured = capsys.readouterr()
    assert "don't have access" in captured.err
    assert "test-team" in captured.err
    assert "pydatalake presets" in captured.err
    assert "pydatalake login" in captured.err


def test_validate_warehouse_skips_when_sdk_unavailable():
    """Empty warehouse list (SDK unavailable) — skip validation gracefully."""
    from pydatalake._constants import TeamPreset

    preset = TeamPreset(
        host="https://myorg.databricks.com",
        profile="pydatalake",
        server_hostname="myorg.databricks.com",
        http_path="/sql/1.0/warehouses/abc123",
    )

    with patch("pydatalake.cli.auth.login._fetch_warehouses", return_value=[]):
        _validate_warehouse_access(preset, "test-team")  # should not raise


# ---------------------------------------------------------------------------
# login --only: single-backend login
# ---------------------------------------------------------------------------


def test_login_only_databricks():
    """--only databricks configures Databricks, skips Athena."""
    prompt_returns = iter(["https://myorg.databricks.com", "pydatalake"])
    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._select_warehouse"),
        patch("pydatalake.cli.auth.login._print_config"),
        patch(
            "pydatalake.cli.auth.login._prompt",
            side_effect=lambda msg, **kw: next(prompt_returns),
        ),
        patch("pydatalake.cli.auth.login._login_athena") as mock_athena,
    ):
        login(host=None, profile=None, only="databricks")

    mock_athena.assert_not_called()


def test_login_only_athena():
    """--only athena configures Athena, skips Databricks."""
    prompt_values = iter(["000000000000", "my_analyst_role", "default", "primary"])
    with (
        patch(
            "pydatalake.cli.auth.login._prompt",
            side_effect=lambda msg, **kw: next(prompt_values),
        ),
        patch("pydatalake.cli.auth.login.get_config_section", side_effect=lambda _s: {}),
        patch("pydatalake.auth.validate_credentials") as mock_validate,
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._print_config"),
        patch("pydatalake.cli.auth.login._login_databricks") as mock_dbx,
    ):
        login(host=None, profile=None, only="athena")

    mock_dbx.assert_not_called()
    mock_validate.assert_called_once()


def test_login_only_invalid_exits(capsys):
    """--only with invalid connection exits 1."""
    with pytest.raises(typer.Exit) as exc:
        login(host=None, profile=None, only="sparkremote")
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "Unknown connection" in captured.err


def test_login_host_flag_only_databricks_no_athena():
    """--host goes to Databricks only, does not run Athena."""
    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._select_warehouse"),
        patch("pydatalake.cli.auth.login._print_config"),
        patch("pydatalake.cli.auth.login._prompt", return_value="pydatalake"),
        patch("pydatalake.cli.auth.login._login_athena") as mock_athena,
    ):
        login(host="https://myorg.cloud.databricks.com", profile=None)

    mock_athena.assert_not_called()


# ---------------------------------------------------------------------------
# Non-interactive shell behaviour
# ---------------------------------------------------------------------------


def test_login_team_non_interactive_skips_databricks(capsys):
    """--team in a non-interactive shell skips Databricks but completes Athena."""
    with (
        patch("pydatalake.cli.auth.login._is_interactive", return_value=False),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.auth.validate_credentials") as mock_validate,
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        login(host=None, profile=None, team="full-team")

    mock_validate.assert_called_once()
    captured = capsys.readouterr()
    assert "Non-interactive shell detected" in captured.err
    assert "pydatalake login --preset full-team" in captured.err


def test_login_databricks_non_interactive_exits(capsys):
    """_login_databricks exits with code 1 in a non-interactive shell."""
    from pydatalake.cli.auth.login import _login_databricks

    with patch("pydatalake.cli.auth.login._is_interactive", return_value=False):
        with pytest.raises(typer.Exit) as exc:
            _login_databricks()
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "Non-interactive shell detected" in captured.err


# ---------------------------------------------------------------------------
# Saved config as prompt defaults
# ---------------------------------------------------------------------------


def test_login_athena_uses_saved_config_as_defaults():
    """_login_athena() uses previously saved [athena] values as prompt defaults."""
    prompt_calls: list[tuple[str, str | None]] = []

    def _capture_prompt(msg: str, **kw: str) -> str:
        prompt_calls.append((msg, kw.get("default")))
        return kw.get("default", "")

    with (
        patch("pydatalake.cli.auth.login._prompt", side_effect=_capture_prompt),
        patch(
            "pydatalake.cli.auth.login.get_config_section",
            return_value={
                "aws_account_id": "111111111111",
                "aws_role": "saved_role",
                "aws_profile": "saved-profile",
                "workgroup": "saved-workgroup",
            },
        ),
        patch("pydatalake.auth.validate_credentials"),
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
    ):
        _login_athena()

    assert prompt_calls[0] == ("AWS account ID", "111111111111")
    assert prompt_calls[1] == ("AWS role", "saved_role")
    assert prompt_calls[2] == ("Athena workgroup", "saved-workgroup")
    assert len(prompt_calls) == 3  # profile is no longer prompted

    mock_update.assert_called_once_with(
        {
            "athena": {
                "aws_account_id": "111111111111",
                "aws_role": "saved_role",
                "aws_profile": "saved-profile",
                "workgroup": "saved-workgroup",
            }
        }
    )


def test_login_athena_falls_back_to_hardcoded_defaults():
    """_login_athena() uses hardcoded defaults when no [athena] config exists."""
    from pydatalake._constants import (
        DEFAULT_AWS_ACCOUNT_ID,
        DEFAULT_AWS_ROLE,
        DEFAULT_WORKGROUP,
    )

    prompt_calls: list[tuple[str, str | None]] = []

    def _capture_prompt(msg: str, **kw: str) -> str:
        prompt_calls.append((msg, kw.get("default")))
        return kw.get("default", "")

    with (
        patch("pydatalake.cli.auth.login._prompt", side_effect=_capture_prompt),
        patch("pydatalake.cli.auth.login.get_config_section", side_effect=lambda _s: {}),
        patch("pydatalake.auth.validate_credentials"),
        patch("pydatalake.cli.auth.login.update_config"),
    ):
        _login_athena()

    assert prompt_calls[0][1] == DEFAULT_AWS_ACCOUNT_ID
    assert prompt_calls[1][1] == DEFAULT_AWS_ROLE
    assert prompt_calls[2][1] == DEFAULT_WORKGROUP
    assert len(prompt_calls) == 3  # profile is no longer prompted


# ---------------------------------------------------------------------------
# login: saves connection status on success
# ---------------------------------------------------------------------------


class TestLoginSavesConnectionStatus:
    def test_login_databricks_saves_connected(self):
        with (
            patch("shutil.which", return_value="/usr/local/bin/databricks"),
            patch(
                "pydatalake.cli.auth.login.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0),
            ),
            patch("pydatalake.cli.auth.login.update_config"),
            patch("pydatalake.cli.auth.login._select_cluster"),
            patch("pydatalake.cli.auth.login._select_warehouse"),
            patch("pydatalake.cli.auth.login._print_config"),
            patch("pydatalake.cli.auth.login.mark_authenticated") as mock_mark,
        ):
            login(host="https://myorg.databricks.com", profile="MYPROFILE")

        mock_mark.assert_called_once_with(DATABRICKS)

    def test_login_athena_saves_connected(self):
        prompt_values = iter(["999999999999", "my_role", "my-workgroup"])
        with (
            patch(
                "pydatalake.cli.auth.login._prompt",
                side_effect=lambda msg, **kw: next(prompt_values),
            ),
            patch("pydatalake.cli.auth.login.get_config_section", side_effect=lambda _s: {}),
            patch("pydatalake.auth.validate_credentials"),
            patch("pydatalake.cli.auth.login.update_config"),
            patch("pydatalake.cli.auth.login.mark_authenticated") as mock_mark,
        ):
            _login_athena()

        mock_mark.assert_called_once_with(ATHENA)

    def test_login_team_saves_both_connected(self):
        with (
            patch("shutil.which", return_value="/usr/local/bin/databricks"),
            patch(
                "pydatalake.cli.auth.login.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0),
            ),
            patch("pydatalake.auth.validate_credentials"),
            patch("pydatalake.cli.auth.login.update_config"),
            patch("pydatalake.cli.auth.login._select_cluster"),
            patch("pydatalake.cli.auth.login._validate_warehouse_access"),
            patch("pydatalake.cli.auth.login._print_config"),
            patch("pydatalake.cli.auth.login.mark_authenticated") as mock_mark,
        ):
            _login_team("full-team")

        marked = [c.args[0] for c in mock_mark.call_args_list]
        assert ATHENA in marked
        assert DATABRICKS in marked


# ---------------------------------------------------------------------------
# login: Athena failure does not abort Databricks login
# ---------------------------------------------------------------------------


def test_login_default_athena_failure_continues_to_databricks(capsys):
    """Athena auth failure in default flow still runs Databricks login."""
    with (
        patch(
            "pydatalake.cli.auth.login._check_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch("pydatalake.cli.auth.login._check_aws_credentials", return_value=True),
        patch(
            "pydatalake.cli.auth.login._login_athena",
            side_effect=subprocess.CalledProcessError(1, "AWS credential validation"),
        ),
        patch("pydatalake.cli.auth.login._login_databricks") as mock_dbx,
        patch("pydatalake.cli.auth.login._print_config"),
        patch("pydatalake.cli.auth.login.save_status") as mock_save,
    ):
        login(host=None, profile=None)

    mock_dbx.assert_called_once()
    captured = capsys.readouterr()
    assert "AWS authentication failed" in captured.err
    assert "AWS credential validation" in captured.err
    mock_save.assert_called_once_with(ATHENA, ConnectionStatus.failed)


def test_login_team_athena_failure_continues_to_databricks(capsys):
    """AWS auth failure in --team flow still runs Databricks OAuth."""
    with (
        patch("shutil.which", return_value="/usr/local/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ),
        patch(
            "pydatalake.auth.validate_credentials",
            side_effect=subprocess.CalledProcessError(1, "AWS credential validation"),
        ),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._validate_warehouse_access"),
        patch("pydatalake.cli.auth.login._print_config"),
        patch("pydatalake.cli.auth.login.save_status") as mock_save,
        patch("pydatalake.cli.auth.login.mark_authenticated") as mock_mark,
    ):
        _login_team("full-team")

    captured = capsys.readouterr()
    assert "AWS authentication failed" in captured.err
    assert "AWS credential validation" in captured.err
    save_calls = [c.args for c in mock_save.call_args_list]
    assert (ATHENA, ConnectionStatus.failed) in save_calls
    assert DATABRICKS in [c.args[0] for c in mock_mark.call_args_list]


def test_login_athena_fails_and_no_databricks_cli_exits(capsys):
    """Athena auth failure + missing Databricks CLI exits with code 1."""
    with (
        patch("pydatalake.cli.auth.login._check_databricks_cli", return_value=None),
        patch("pydatalake.cli.auth.login._check_aws_credentials", return_value=True),
        patch(
            "pydatalake.cli.auth.login._login_athena",
            side_effect=subprocess.CalledProcessError(1, "AWS credential validation"),
        ),
        patch("pydatalake.cli.auth.login.save_status"),
    ):
        with pytest.raises(typer.Exit) as exc:
            login(host=None, profile=None)
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "No connection was configured" in captured.err


# ---------------------------------------------------------------------------
# load_statuses: stale status vs actual config
# ---------------------------------------------------------------------------


def test_load_statuses_ignores_stale_connected_when_not_configured():
    """Stale connections.athena='connected' is overridden when [athena] is missing."""
    from pydatalake.cli._internal.connection_status import load_statuses

    fake_config = {
        "connections": {"athena": "connected", "databricks": "connected"},
        "databricks": {"host": "https://example.databricks.com"},
    }
    with patch("pydatalake._internal.connection_status.load_config", return_value=fake_config):
        statuses = load_statuses()

    assert statuses[ATHENA] == ConnectionStatus.not_configured
    assert statuses[DATABRICKS] == ConnectionStatus.connected


def test_load_statuses_respects_connected_when_configured():
    """connections.athena='connected' is trusted when [athena] config exists."""
    from pydatalake.cli._internal.connection_status import load_statuses

    fake_config = {
        "connections": {"athena": "connected", "databricks": "connected"},
        "databricks": {"host": "https://example.databricks.com"},
        "athena": {"aws_account_id": "123456789012", "aws_role": "my_role"},
    }
    with patch("pydatalake._internal.connection_status.load_config", return_value=fake_config):
        statuses = load_statuses()

    assert statuses[ATHENA] == ConnectionStatus.connected
    assert statuses[DATABRICKS] == ConnectionStatus.connected


# ---------------------------------------------------------------------------
# ping command
# ---------------------------------------------------------------------------


class TestPingCommand:
    """
    State matrix for ping status/exit logic:

    | sqlwarehouse | athena       | status           | exit |
    |--------------|--------------|------------------|------|
    | ok           | ok           | ok               | 0    |
    | ok           | not_config   | ok               | 0    |
    | not_config   | not_config   | not_configured   | 0    |
    | not_config   | ok           | ok               | 0    |
    | ok           | failed       | partial          | 1    |
    | failed       | ok           | partial          | 1    |
    | failed       | not_config   | failed           | 2    |
    | not_config   | failed       | failed           | 2    |
    | failed       | failed       | failed           | 2    |
    """

    def _make_fetcher_mock(self):
        mock_fetcher = MagicMock()
        mock_fetcher.sql.return_value = MagicMock()
        return mock_fetcher

    def _ping_json(self, validate_side_effects, sql_side_effects=None, verbose=False):
        """Helper: run ping --format json and return parsed payload.

        validate_side_effects: list of None (pass) or SystemExit (fail config)
        sql_side_effects: list of None (pass) or Exception (connection
            failed), or None to use default mock
        verbose: pass --verbose flag
        """
        import io
        import json as json_mod

        from pydatalake.cli.query.ping import ping

        validate_iter = iter(validate_side_effects)

        def _validate(backend):
            effect = next(validate_iter)
            if effect is not None:
                raise effect

        mock_fetcher = MagicMock()
        if sql_side_effects is not None:
            sql_iter = iter(sql_side_effects)

            def _sql(*args, **kwargs):
                effect = next(sql_iter)
                if effect is not None:
                    raise effect
                return MagicMock()

            mock_fetcher.sql.side_effect = _sql
        else:
            mock_fetcher.sql.return_value = MagicMock()

        with (
            patch("pydatalake.cli.query.ping.DataFetcher", return_value=mock_fetcher),
            patch("pydatalake.cli.query.ping.validate_backend_config", side_effect=_validate),
            patch("pydatalake.cli.query.ping._check_sqlwarehouse_state", return_value=None),
            patch("pydatalake.cli.query.ping.save_status"),
            patch("sys.stdout", new_callable=io.StringIO) as mock_stdout,
        ):
            try:
                ping(backend=None, output_format="json", verbose=verbose)
                exit_code = 0
            except typer.Exit as e:
                exit_code = e.exit_code

        return json_mod.loads(mock_stdout.getvalue()), exit_code

    # --- is_auth_failure classifier ---

    def test_is_auth_failure_authentication_error(self):
        from pydatalake.cli._internal.helpers import is_auth_failure
        from pydatalake.exceptions import AuthenticationError

        assert is_auth_failure(AuthenticationError("token expired")) is True

    def test_is_auth_failure_access_denied(self):
        from pydatalake.cli._internal.helpers import is_auth_failure

        assert is_auth_failure(RuntimeError("User: ... is not authorized to perform")) is True

    def test_is_auth_failure_expired_token(self):
        from pydatalake.cli._internal.helpers import is_auth_failure

        assert is_auth_failure(RuntimeError("ExpiredToken: The security token expired")) is True

    def test_is_auth_failure_non_auth_returns_false(self):
        from pydatalake.cli._internal.helpers import is_auth_failure

        assert is_auth_failure(RuntimeError("connection refused")) is False
        assert is_auth_failure(TimeoutError("warehouse cold start")) is False
        assert is_auth_failure(ValueError("syntax error near 'SELCT'")) is False

    # --- _ping_one unit tests ---

    def test_ping_one_not_configured(self):
        """_ping_one returns not_configured when validate_backend_config raises SystemExit."""
        from pydatalake.cli.query.ping import _ping_one

        with patch("pydatalake.cli.query.ping.validate_backend_config", side_effect=typer.Exit(1)):
            state, elapsed, error = _ping_one("sqlwarehouse")

        assert state == "not_configured"
        assert elapsed == 0.0
        assert error is None

    def test_ping_one_ok(self):
        """_ping_one returns ok when query succeeds."""
        from pydatalake.cli.query.ping import _ping_one

        mock_fetcher = self._make_fetcher_mock()
        with (
            patch("pydatalake.cli.query.ping.validate_backend_config"),
            patch("pydatalake.cli.query.ping.DataFetcher", return_value=mock_fetcher),
            patch("pydatalake.cli.query.ping.save_status") as mock_save,
        ):
            state, elapsed, error = _ping_one("sqlwarehouse")

        assert state == "ok"
        assert elapsed >= 0.0
        assert error is None
        # ping is the query path — it records health but must NOT stamp authed_at
        # (that is reserved for real auth events: login / auth).
        mock_save.assert_called_once_with(DATABRICKS, ConnectionStatus.connected)

    def test_ping_one_failed(self):
        """_ping_one returns failed with error message when query raises.

        A non-auth error must NOT persist 'failed' (it would clobber the status
        that ``pdl status`` reads for a connection whose credentials are fine).
        """
        from pydatalake.cli.query.ping import _ping_one

        mock_fetcher = MagicMock()
        mock_fetcher.sql.side_effect = RuntimeError("connection refused")
        with (
            patch("pydatalake.cli.query.ping.validate_backend_config"),
            patch("pydatalake.cli.query.ping.DataFetcher", return_value=mock_fetcher),
            patch("pydatalake.cli.query.ping.save_status") as mock_save,
        ):
            state, elapsed, error = _ping_one("sqlwarehouse")

        assert state == "failed"
        assert error is not None
        assert "connection refused" in error
        mock_save.assert_not_called()

    def test_ping_one_auth_failure_persists_failed(self):
        """A genuine auth failure persists 'failed' so pdl status reflects it."""
        from pydatalake.cli.query.ping import _ping_one
        from pydatalake.exceptions import AuthenticationError

        mock_fetcher = MagicMock()
        mock_fetcher.sql.side_effect = AuthenticationError("token expired")
        with (
            patch("pydatalake.cli.query.ping.validate_backend_config"),
            patch("pydatalake.cli.query.ping.DataFetcher", return_value=mock_fetcher),
            patch("pydatalake.cli.query.ping.save_status") as mock_save,
        ):
            state, elapsed, error = _ping_one("sqlwarehouse")

        assert state == "failed"
        mock_save.assert_called_once_with(DATABRICKS, ConnectionStatus.failed)

    def test_ping_one_non_auth_failure_does_not_persist(self):
        """A transient/non-auth failure reports 'failed' but leaves status untouched."""
        from pydatalake.cli.query.ping import _ping_one

        mock_fetcher = MagicMock()
        mock_fetcher.sql.side_effect = RuntimeError("warehouse cold start")
        with (
            patch("pydatalake.cli.query.ping.validate_backend_config"),
            patch("pydatalake.cli.query.ping.DataFetcher", return_value=mock_fetcher),
            patch("pydatalake.cli.query.ping.save_status") as mock_save,
        ):
            state, elapsed, error = _ping_one("athena")

        assert state == "failed"
        assert "warehouse cold start" in error
        mock_save.assert_not_called()

    def test_ping_timeout_does_not_persist_failed(self):
        """A ping timeout reports 'failed' but never persists it (handled outside _ping_one)."""
        import time as _time

        from pydatalake.cli.query.ping import ping

        def _slow_ping(_backend):
            _time.sleep(0.5)
            return "ok", 0.5, None

        with (
            patch("pydatalake.cli.query.ping._ping_one", side_effect=_slow_ping),
            patch("pydatalake.cli.query.ping.save_status") as mock_save,
        ):
            with pytest.raises(typer.Exit):
                ping(backend="athena", output_format="table", verbose=False, timeout=0)

        mock_save.assert_not_called()

    # --- status/exit matrix ---

    def test_both_ok(self):
        payload, exit_code = self._ping_json([None, None])
        assert payload["status"] == "ok"
        assert exit_code == 0

    def test_one_ok_one_not_configured(self):
        """sqlwarehouse ok, athena not_configured → status ok, exit 0."""
        payload, exit_code = self._ping_json([None, typer.Exit(1)])
        assert payload["status"] == "ok"
        assert exit_code == 0
        assert payload["backends"]["sqlwarehouse"]["state"] == "ok"
        assert payload["backends"]["athena"]["state"] == "not_configured"

    def test_both_not_configured(self):
        """Both not_configured → status not_configured, exit 0."""
        payload, exit_code = self._ping_json([typer.Exit(1), typer.Exit(1)])
        assert payload["status"] == "not_configured"
        assert exit_code == 0

    def test_not_configured_then_ok(self):
        """sqlwarehouse not_configured, athena ok → status ok, exit 0."""
        payload, exit_code = self._ping_json([typer.Exit(1), None])
        assert payload["status"] == "ok"
        assert exit_code == 0

    def test_one_ok_one_failed(self):
        """sqlwarehouse ok, athena failed → status partial, exit 1."""
        payload, exit_code = self._ping_json(
            [None, None], sql_side_effects=[None, RuntimeError("timeout")]
        )
        assert payload["status"] == "partial"
        assert exit_code == 1

    def test_one_failed_one_ok(self):
        """sqlwarehouse failed, athena ok → status partial, exit 1."""
        payload, exit_code = self._ping_json(
            [None, None], sql_side_effects=[RuntimeError("timeout"), None]
        )
        assert payload["status"] == "partial"
        assert exit_code == 1

    def test_one_failed_one_not_configured(self):
        """sqlwarehouse failed, athena not_configured → status failed, exit 2."""
        payload, exit_code = self._ping_json(
            [None, typer.Exit(1)],
            sql_side_effects=[RuntimeError("timeout"), None],
        )
        assert payload["status"] == "failed"
        assert exit_code == 2

    def test_both_failed(self):
        """Both failed → status failed, exit 2."""
        payload, exit_code = self._ping_json(
            [None, None],
            sql_side_effects=[RuntimeError("timeout"), RuntimeError("timeout")],
        )
        assert payload["status"] == "failed"
        assert exit_code == 2

    # --- misc ---

    def test_backend_flag_tests_only_one(self):
        """ping --backend sqlwarehouse only tests sqlwarehouse."""
        from pydatalake.cli.query.ping import ping

        mock_fetcher = self._make_fetcher_mock()
        with (
            patch("pydatalake.cli.query.ping.DataFetcher", return_value=mock_fetcher),
            patch("pydatalake.cli.query.ping.validate_backend_config"),
            patch("pydatalake.cli.query.ping.save_status"),
        ):
            ping(backend="sqlwarehouse")

        assert mock_fetcher.sql.call_count == 1

    def test_single_not_configured_exits_zero(self):
        """Single backend not_configured (--backend flag) → exit 0."""
        from pydatalake.cli.query.ping import ping

        with (
            patch("pydatalake.cli.query.ping.validate_backend_config", side_effect=typer.Exit(1)),
            patch("pydatalake.cli.query.ping.save_status"),
        ):
            ping(backend="sqlwarehouse", output_format="table")  # must not raise

    # --- verbose flag ---

    def test_verbose_json_includes_error_on_failure(self):
        """--verbose adds error field to failed backends in JSON output."""
        payload, _ = self._ping_json(
            [None, None],
            sql_side_effects=[None, RuntimeError("token expired: auth failed")],
            verbose=True,
        )
        assert payload["backends"]["sqlwarehouse"].get("error") is None
        assert "token expired" in payload["backends"]["athena"]["error"]

    def test_verbose_json_no_error_on_ok(self):
        """--verbose does not add error field to ok backends."""
        payload, _ = self._ping_json([None, None], verbose=True)
        for info in payload["backends"].values():
            assert "error" not in info

    def test_no_verbose_json_no_error_field(self):
        """Without --verbose, error field is never included even on failure."""
        payload, _ = self._ping_json(
            [None, None],
            sql_side_effects=[RuntimeError("token expired"), None],
        )
        for info in payload["backends"].values():
            assert "error" not in info


# ---------------------------------------------------------------------------
# login --auto: agent-friendly Databricks flow
# ---------------------------------------------------------------------------


def test_login_databricks_auto_headless_uses_incontext_oauth():
    """_login_databricks(auto=True) in a headless shell uses initiate_browser_auth."""
    from pydatalake._constants import DEFAULT_DBX_PROFILE

    with (
        patch("pydatalake.cli.auth.login._is_interactive", return_value=False),
        patch("pydatalake.cli.auth.login.initiate_browser_auth") as mock_oauth,
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login.mark_authenticated") as mock_mark,
        patch("pydatalake.cli.auth.login._select_cluster") as mock_cluster,
        patch("pydatalake.cli.auth.login._select_warehouse") as mock_warehouse,
    ):
        _login_databricks(host=TEST_HOST, auto=True)

    mock_oauth.assert_called_once_with(host=TEST_HOST)
    mock_mark.assert_any_call(DATABRICKS)
    mock_cluster.assert_called_once_with(TEST_HOST, DEFAULT_DBX_PROFILE, auto=True)
    mock_warehouse.assert_called_once_with(TEST_HOST, DEFAULT_DBX_PROFILE, auto=True)


def test_login_databricks_auto_headless_oauth_failure_exits(capsys):
    """_login_databricks(auto=True) exits 1 and marks failed when in-context OAuth raises."""
    with (
        patch("pydatalake.cli.auth.login._is_interactive", return_value=False),
        patch(
            "pydatalake.cli.auth.login.initiate_browser_auth",
            side_effect=Exception("token exchange failed"),
        ),
        patch("pydatalake.cli.auth.login.save_status") as mock_save,
    ):
        with pytest.raises(typer.Exit) as exc:
            _login_databricks(auto=True)

    assert exc.value.exit_code == 1
    mock_save.assert_called_with(DATABRICKS, ConnectionStatus.failed)
    captured = capsys.readouterr()
    assert "In-context OAuth failed" in captured.err


def test_login_databricks_auto_interactive_uses_subprocess():
    """_login_databricks(auto=True) on a TTY still uses the subprocess OAuth flow."""
    with (
        patch("pydatalake.cli.auth.login._is_interactive", return_value=True),
        patch(
            "pydatalake.cli.auth.login.require_databricks_cli",
            return_value="/usr/local/bin/databricks",
        ),
        patch("pydatalake.cli.auth.login._run_oauth_login", return_value=0) as mock_oauth,
        patch("pydatalake.cli.auth.login.initiate_browser_auth") as mock_incontext,
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login.save_status"),
        patch("pydatalake.cli.auth.login._select_cluster") as mock_cluster,
        patch("pydatalake.cli.auth.login._select_warehouse") as mock_warehouse,
    ):
        _login_databricks(auto=True)

    mock_oauth.assert_called_once()
    mock_incontext.assert_not_called()
    assert mock_cluster.call_args.kwargs.get("auto") is True
    assert mock_warehouse.call_args.kwargs.get("auto") is True


@pytest.mark.parametrize(
    ("auto", "interactive"),
    [(True, True), (True, False), (False, False)],
    ids=["auto-tty", "auto-headless", "headless"],
)
def test_login_databricks_without_host_never_prompts_when_auto_or_headless(
    auto, interactive, capsys
):
    """No --host, default or saved host: --auto or a non-TTY stdin exits instead of prompting."""
    with (
        patch("pydatalake.cli.auth.login.get_config_section", return_value={}),
        patch("pydatalake.cli.auth.login._is_interactive", return_value=interactive),
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
    ):
        with pytest.raises(typer.Exit) as exc:
            _login_databricks(auto=auto)

    assert exc.value.exit_code == 1
    mock_prompt.assert_not_called()
    assert "--host" in capsys.readouterr().err


def test_login_databricks_without_host_prompts_on_a_tty():
    """Plain interactive login still asks for the workspace URL when none is known."""
    with (
        patch("pydatalake.cli.auth.login.get_config_section", return_value={}),
        patch("pydatalake.cli.auth.login._is_interactive", return_value=True),
        patch("pydatalake.cli.auth.login._prompt", return_value="") as mock_prompt,
    ):
        with pytest.raises(typer.Exit):
            _login_databricks()

    mock_prompt.assert_called_once()


def test_select_warehouse_auto_picks_without_prompt():
    """_select_warehouse(auto=True) picks running-or-first without prompting (>1 warehouse)."""
    running_wh = MagicMock()
    running_wh.name = "running-wh"
    running_wh.id = "run-wh-1"
    running_wh.state.value = "RUNNING"

    stopped_wh = MagicMock()
    stopped_wh.name = "stopped-wh"
    stopped_wh.id = "stop-wh-2"
    stopped_wh.state.value = "STOPPED"

    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.warehouses.list.return_value = [
        stopped_wh,
        running_wh,
    ]

    with (
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_warehouse("https://myorg.databricks.com", "DEFAULT", auto=True)

    mock_update.assert_called_once_with(
        {
            "databricks_sql": {
                "server_hostname": "myorg.databricks.com",
                "http_path": "/sql/1.0/warehouses/run-wh-1",
            }
        }
    )
    mock_prompt.assert_not_called()


def test_select_cluster_auto_picks_without_prompt():
    """_select_cluster(auto=True) picks running-or-first without prompting (>1 cluster)."""
    running = MagicMock()
    running.cluster_name = "running"
    running.cluster_id = "run-1"
    running.state.value = "RUNNING"
    running.cluster_source.value = "UI"

    terminated = MagicMock()
    terminated.cluster_name = "stopped"
    terminated.cluster_id = "term-2"
    terminated.state.value = "TERMINATED"
    terminated.cluster_source.value = "UI"

    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.clusters.list.return_value = [
        terminated,
        running,
    ]

    with (
        patch("pydatalake.cli.auth.login.update_config") as mock_update,
        patch("pydatalake.cli.auth.login._prompt") as mock_prompt,
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        _select_cluster("https://myorg.databricks.com", "DEFAULT", auto=True)

    mock_update.assert_called_once_with({"databricks": {"cluster_id": "run-1"}})
    mock_prompt.assert_not_called()


def test_select_warehouse_auto_no_warehouses_exits(capsys):
    """_select_warehouse(auto=True) hard-fails (exit 1) when no warehouses are accessible."""
    mock_sdk = MagicMock()
    mock_sdk.WorkspaceClient.return_value.warehouses.list.return_value = []

    with (
        patch("pydatalake.cli.auth.login.save_status") as mock_save,
        patch.dict("sys.modules", {"databricks": MagicMock(), "databricks.sdk": mock_sdk}),
    ):
        with pytest.raises(typer.Exit) as exc:
            _select_warehouse("https://myorg.databricks.com", "DEFAULT", auto=True)

    assert exc.value.exit_code == 1
    mock_save.assert_any_call(DATABRICKS, ConnectionStatus.failed)


def test_login_connection_databricks_auto_passes_through():
    """login(connection='databricks', auto=True) forwards auto to _login_databricks."""
    with (
        patch("pydatalake.cli.auth.login._login_databricks") as mock_dbx,
        patch("pydatalake.cli.auth.login.set_team"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        login(host=None, profile=None, connection="databricks", auto=True)

    mock_dbx.assert_called_once_with(None, None, auto=True, reset_profile=False)


def test_login_auto_without_connection_defaults_to_databricks():
    """login(auto=True) with no connection implies the Databricks flow."""
    with (
        patch("pydatalake.cli.auth.login._login_databricks") as mock_dbx,
        patch("pydatalake.cli.auth.login.set_team"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        login(host=None, profile=None, auto=True)

    mock_dbx.assert_called_once_with(None, None, auto=True, reset_profile=False)


def test_login_auto_with_host_passes_through():
    """login(host=..., auto=True) treats --host as the implicit Databricks flow."""
    with (
        patch("pydatalake.cli.auth.login._login_databricks") as mock_dbx,
        patch("pydatalake.cli.auth.login.set_team"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        login(host="https://x.databricks.com", profile=None, auto=True)

    mock_dbx.assert_called_once_with(
        "https://x.databricks.com", None, auto=True, reset_profile=False
    )


def test_login_auto_with_aws_exits(capsys):
    """login(connection='aws', auto=True) errors (auto is databricks-only)."""
    with pytest.raises(typer.Exit) as exc:
        login(host=None, profile=None, connection="aws", auto=True)
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "--auto is not supported with" in captured.err


def test_login_auto_with_team_exits(capsys):
    """login(team=..., auto=True) errors (auto cannot combine with --team)."""
    with pytest.raises(typer.Exit) as exc:
        login(host=None, profile=None, team="full-team", auto=True)
    assert exc.value.exit_code == 1
    captured = capsys.readouterr()
    assert "--auto cannot be combined with --preset" in captured.err


# ---------------------------------------------------------------------------
# login/auth: stale ~/.databrickscfg profile host detection
# ---------------------------------------------------------------------------

_STALE_HOST = "https://stale.cloud.databricks.com"

_LOGIN = "pydatalake.cli.auth.login"


def _oauth_stack(stack, **overrides):
    """Enter the common interactive-OAuth patch set, returning the applied mocks.

    Parameters
    ----------
    stack : contextlib.ExitStack
        Stack that owns the patches for the test's duration.
    **overrides
        Extra ``name=patch(...)`` entries to enter alongside the defaults.

    Returns
    -------
    dict
        Mapping of short name to the entered mock.
    """
    patches = {
        "interactive": patch(f"{_LOGIN}._is_interactive", return_value=True),
        "cli": patch(f"{_LOGIN}.require_databricks_cli", return_value="/bin/databricks"),
        "update": patch(f"{_LOGIN}.update_config"),
        "cluster": patch(f"{_LOGIN}._select_cluster"),
        "warehouse": patch(f"{_LOGIN}._select_warehouse"),
        "marked": patch(f"{_LOGIN}.mark_authenticated"),
        "status": patch(f"{_LOGIN}.save_status"),
        **overrides,
    }
    return {name: stack.enter_context(p) for name, p in patches.items()}


def test_login_stale_profile_host_aborts_before_oauth(capsys):
    """A profile pinned to a different host aborts with guidance, not an OAuth attempt."""
    with ExitStack() as stack:
        mocks = _oauth_stack(
            stack,
            read=patch(f"{_LOGIN}.profile_host", return_value=_STALE_HOST),
            oauth=patch(f"{_LOGIN}._run_oauth_login"),
        )
        with pytest.raises(typer.Exit) as exc:
            _login_databricks(host=ALT_HOST, profile=ALT_PROFILE)

    assert exc.value.exit_code == 1
    mocks["oauth"].assert_not_called()
    mocks["status"].assert_called_with(DATABRICKS, ConnectionStatus.failed)
    out = capsys.readouterr().err
    assert "--reset-profile" in out
    assert "different workspace" in out


def test_login_matching_profile_host_proceeds():
    """A profile whose host matches --host runs OAuth exactly as before."""
    with ExitStack() as stack:
        mocks = _oauth_stack(
            stack,
            read=patch(f"{_LOGIN}.profile_host", return_value=ALT_HOST),
            oauth=patch(f"{_LOGIN}._run_oauth_login", return_value=0),
        )
        _login_databricks(host=ALT_HOST, profile=ALT_PROFILE)

    mocks["oauth"].assert_called_once()


def test_login_unknown_profile_host_fails_open():
    """No ~/.databrickscfg (or unknown profile) must not block login."""
    with ExitStack() as stack:
        mocks = _oauth_stack(
            stack,
            read=patch(f"{_LOGIN}.profile_host", return_value=None),
            oauth=patch(f"{_LOGIN}._run_oauth_login", return_value=0),
        )
        _login_databricks(host=ALT_HOST, profile=ALT_PROFILE)

    mocks["oauth"].assert_called_once()


def test_login_reset_profile_rewrites_then_authenticates():
    """--reset-profile repoints the profile and continues into OAuth."""
    with ExitStack() as stack:
        mocks = _oauth_stack(
            stack,
            rewrite=patch(f"{_LOGIN}.rewrite_profile_host"),
            read=patch(f"{_LOGIN}.profile_host"),
            oauth=patch(f"{_LOGIN}._run_oauth_login", return_value=0),
        )
        _login_databricks(
            host=ALT_HOST,
            profile=ALT_PROFILE,
            reset_profile=True,
        )

    mocks["rewrite"].assert_called_once_with(ALT_PROFILE, ALT_HOST)
    mocks["read"].assert_not_called()
    mocks["oauth"].assert_called_once()


def test_login_team_stale_profile_host_aborts(capsys):
    """--team hits the same guard (the E2E rename breaks alt-team too)."""
    with ExitStack() as stack:
        mocks = _oauth_stack(
            stack,
            read=patch(f"{_LOGIN}.profile_host", return_value=_STALE_HOST),
            oauth=patch(f"{_LOGIN}._run_oauth_login"),
            replace=patch(f"{_LOGIN}.replace_sections"),
            team=patch(f"{_LOGIN}.set_team"),
            creds=patch(f"{_LOGIN}.validate_credentials"),
        )
        with pytest.raises(typer.Exit) as exc:
            _login_team("alt-team")

    assert exc.value.exit_code == 1
    mocks["oauth"].assert_not_called()
    assert "--reset-profile" in capsys.readouterr().err


def test_auth_stale_profile_host_returns_false_without_raising(capsys):
    """auth reports failure via its bool contract, never raises (it batches connections)."""
    from pydatalake.cli.auth.auth import _auth_databricks

    auth_mod = "pydatalake.cli.auth.auth"
    with (
        patch(f"{auth_mod}.refresh_databricks_silently", return_value=False),
        patch(f"{auth_mod}.require_databricks_cli", return_value="/bin/databricks"),
        patch(f"{auth_mod}._is_interactive", return_value=True),
        patch(f"{_LOGIN}.profile_host", return_value=_STALE_HOST),
        patch(f"{auth_mod}._run_oauth_login") as mock_oauth,
        patch(f"{auth_mod}.save_status") as mock_save,
    ):
        ok = _auth_databricks({"host": ALT_HOST, "profile": ALT_PROFILE})

    assert ok is False
    mock_oauth.assert_not_called()
    mock_save.assert_called_with(DATABRICKS, ConnectionStatus.failed)
    assert "--reset-profile" in capsys.readouterr().err


def test_auth_reset_profile_applies_before_silent_refresh():
    """--reset-profile must fire even when the cached token is still valid.

    Regression: the reset used to sit after the silent-refresh early return, so
    `auth --reset-profile` reported success while leaving the stale profile.
    """
    from pydatalake.cli.auth.auth import _auth_databricks

    auth_mod = "pydatalake.cli.auth.auth"
    with (
        patch(f"{auth_mod}.refresh_databricks_silently", return_value=True),
        patch(f"{_LOGIN}.rewrite_profile_host") as mock_rewrite,
        patch(f"{auth_mod}.mark_authenticated"),
        patch(f"{auth_mod}.save_status"),
    ):
        ok = _auth_databricks(
            {"host": ALT_HOST, "profile": ALT_PROFILE},
            reset_profile=True,
        )

    assert ok is True
    mock_rewrite.assert_called_once_with(ALT_PROFILE, ALT_HOST)


def test_login_reset_profile_applies_on_headless_path():
    """--reset-profile must fire on the in-context (headless) OAuth path too."""
    with ExitStack() as stack:
        mocks = _oauth_stack(
            stack,
            interactive=patch(f"{_LOGIN}._is_interactive", return_value=False),
            incontext=patch(f"{_LOGIN}.initiate_browser_auth"),
            rewrite=patch(f"{_LOGIN}.rewrite_profile_host"),
            oauth=patch(f"{_LOGIN}._run_oauth_login"),
        )
        _login_databricks(
            host=ALT_HOST,
            profile=ALT_PROFILE,
            auto=True,
            reset_profile=True,
        )

    mocks["rewrite"].assert_called_once_with(ALT_PROFILE, ALT_HOST)
    mocks["incontext"].assert_called_once()
    mocks["oauth"].assert_not_called()


# ---------------------------------------------------------------------------
# presets: --preset / presets, with --team / teams still accepted
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("flag", ["--preset", "--team"])
def test_login_accepts_preset_and_team(flag):
    with patch("pydatalake.cli.auth.login._login_team") as mock_login_team:
        result = CliRunner().invoke(app, ["login", flag, "full-team"])

    assert result.exit_code == 0
    mock_login_team.assert_called_once_with("full-team", reset_profile=False)


@pytest.mark.parametrize("command", ["presets", "teams"])
def test_presets_and_its_teams_alias_list_presets(command):
    result = CliRunner().invoke(app, [command])

    assert result.exit_code == 0
    assert "Available presets" in result.output
    assert "pydatalake login --preset" in result.output


def test_messages_use_the_site_name_for_presets(capsys, monkeypatch):
    monkeypatch.setattr(_constants, "PRESET_NAME", "team")
    with pytest.raises(typer.Exit):
        login(team="nope")
    shown = capsys.readouterr().err
    assert "Unknown team" in shown
    assert "Available teams" in shown

    preset = TeamPreset(
        host="https://h",
        profile="p",
        server_hostname="h",
        http_path="/sql/1.0/warehouses/wh",
    )
    with (
        patch("pydatalake.cli.auth.login.save_status"),
        patch(
            "pydatalake.cli.auth.login._fetch_warehouses",
            return_value=[WarehouseInfo(id="other", name="other", state="RUNNING")],
        ),
        pytest.raises(typer.Exit),
    ):
        _validate_warehouse_access(preset, "full-team")
    shown = capsys.readouterr().err
    assert "pydatalake teams" in shown
    assert "pydatalake login --team <name>" in shown
