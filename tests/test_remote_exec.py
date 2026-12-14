"""Tests for remote execution on Databricks."""

import os
import subprocess
import sys
import tomllib
from unittest.mock import MagicMock, patch

import pytest

from pydatalake import _site
from pydatalake.cli import main
from pydatalake.dbx._remote_exec import (
    RemoteExecutionResult,
    _build_workspace_client,
    run_on_databricks,
    run_with_fallback,
)
from pydatalake.exceptions import ClusterNotRunningError


def _mock_state(value):
    """Create a mock State enum value."""
    s = MagicMock()
    s.value = value
    return s


def _make_mock_sdk(
    cluster_state="RUNNING",
    cluster_name="test-cluster",
    result_type="text",
    data="hello",
    cause=None,
    exec_side_effect=None,
):
    """Build mock databricks.sdk module and WorkspaceClient."""
    mock_ws = MagicMock()

    # Cluster state
    mock_cluster = MagicMock()
    mock_cluster.state = _mock_state(cluster_state)
    mock_cluster.cluster_name = cluster_name
    mock_ws.clusters.get.return_value = mock_cluster

    # Create context
    mock_context = MagicMock()
    mock_context.id = "ctx-123"
    mock_ws.command_execution.create.return_value.result.return_value = mock_context

    # Execute result
    if exec_side_effect:
        mock_ws.command_execution.execute.return_value.result.side_effect = exec_side_effect
    else:
        mock_result = MagicMock()
        mock_result.status = _mock_state("Finished")
        mock_results = MagicMock()
        mock_results.result_type = _mock_state(result_type)
        mock_results.data = data
        mock_results.cause = cause
        mock_results.summary = cause
        mock_result.results = mock_results
        mock_ws.command_execution.execute.return_value.result.return_value = mock_result

    # Build mock SDK module
    mock_sdk_module = MagicMock()
    mock_sdk_module.WorkspaceClient.return_value = mock_ws

    # State.RUNNING mock
    mock_sdk_module.service.compute.State.RUNNING = _mock_state("RUNNING")
    mock_sdk_module.service.compute.ClusterDetails = MagicMock

    modules = {
        "databricks": MagicMock(),
        "databricks.sdk": mock_sdk_module,
        "databricks.sdk.service": MagicMock(),
        "databricks.sdk.service.compute": mock_sdk_module.service.compute,
    }

    return mock_ws, mock_sdk_module, modules


def test_successful_execution():
    mock_ws, _, modules = _make_mock_sdk(data="output line")
    with patch.dict("sys.modules", modules):
        result = run_on_databricks("print('hi')", "cluster-abc")

    assert isinstance(result, RemoteExecutionResult)
    assert result.exit_code == 0
    assert result.stdout == "output line"
    assert result.error_message is None


def test_cluster_not_running():
    mock_ws, _, modules = _make_mock_sdk(cluster_state="TERMINATED")
    with patch.dict("sys.modules", modules):
        with pytest.raises(ClusterNotRunningError, match="TERMINATED"):
            run_on_databricks("print('hi')", "cluster-abc")


def test_execution_error():
    mock_ws, _, modules = _make_mock_sdk(result_type="error", data=None, cause="NameError: x")
    with patch.dict("sys.modules", modules):
        result = run_on_databricks("x", "cluster-abc")

    assert result.exit_code == 1
    assert result.error_message == "NameError: x"
    assert result.stderr == "NameError: x"


def test_context_cleanup_on_failure():
    mock_ws, _, modules = _make_mock_sdk(exec_side_effect=RuntimeError("boom"))
    with patch.dict("sys.modules", modules):
        with pytest.raises(RuntimeError, match="boom"):
            run_on_databricks("print('hi')", "cluster-abc")

    mock_ws.command_execution.destroy.assert_called_once_with(
        cluster_id="cluster-abc", context_id="ctx-123"
    )


def test_missing_sdk_import():
    with patch.dict("sys.modules", {"databricks": None, "databricks.sdk": None}):
        with pytest.raises(ImportError, match="databricks-sdk is required"):
            run_on_databricks("print('hi')", "cluster-abc")


def test_explicit_host_token_passthrough():
    mock_ws, mock_sdk, modules = _make_mock_sdk()
    with patch.dict("sys.modules", modules):
        run_on_databricks(
            "print('hi')",
            "cluster-abc",
            host="https://my.databricks.com",
            token="dapi-xxx",
        )

    mock_sdk.WorkspaceClient.assert_called_once_with(
        host="https://my.databricks.com", token="dapi-xxx"
    )


def test_explicit_profile_passthrough():
    mock_ws, mock_sdk, modules = _make_mock_sdk()
    with patch.dict("sys.modules", modules):
        run_on_databricks("print('hi')", "cluster-abc", profile="my-profile")

    mock_sdk.WorkspaceClient.assert_called_once_with(profile="my-profile")


def test_cli_run_subcommand(tmp_path):
    script = tmp_path / "test_script.py"
    script.write_text("print('hello')")

    mock_result = RemoteExecutionResult(
        status="Finished", stdout="hello", stderr="", error_message=None, exit_code=0
    )

    with patch(
        "pydatalake.cli.integrations.run.run_with_fallback", return_value=mock_result
    ) as mock_run:
        test_args = ["pydatalake", "run", str(script), "-c", "cluster-xyz"]
        with (
            patch.object(sys, "argv", test_args),
            patch("pydatalake.cli.integrations.run.load_config", return_value={}),
        ):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 0

        call_args = mock_run.call_args
        assert call_args[0][0] == "print('hello')"
        assert call_args[0][1] == "cluster-xyz"
        assert call_args[1]["host"] is None
        assert call_args[1]["token"] is None
        assert call_args[1]["profile"] is None
        assert call_args[1]["timeout"] == 600
        assert "on_cluster_resolved" in call_args[1]
        assert "on_fallback" in call_args[1]


def test_cli_run_missing_cluster_id(tmp_path):
    script = tmp_path / "test_script.py"
    script.write_text("print('hello')")

    test_args = ["pydatalake", "run", str(script)]
    env = os.environ.copy()
    env.pop("DATABRICKS_CLUSTER_ID", None)
    with (
        patch.object(sys, "argv", test_args),
        patch.dict(os.environ, env, clear=True),
        patch("pydatalake.cli.integrations.run.load_config", return_value={}),
    ):
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 1


def test_cli_run_file_not_found():
    test_args = ["pydatalake", "run", "/nonexistent/file.py", "-c", "cluster-xyz"]
    with patch.object(sys, "argv", test_args):
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 1


def test_cli_run_with_convert(tmp_path):
    script = tmp_path / "test_script.py"
    script.write_text("# %% Cell 1\nprint('hello')")

    mock_result = RemoteExecutionResult(
        status="Finished", stdout="hello", stderr="", error_message=None, exit_code=0
    )

    with patch(
        "pydatalake.cli.integrations.run.run_with_fallback", return_value=mock_result
    ) as mock_run:
        test_args = ["pydatalake", "run", str(script), "-c", "cluster-xyz", "--convert"]
        with (
            patch.object(sys, "argv", test_args),
            patch("pydatalake.cli.integrations.run.load_config", return_value={}),
        ):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 0

        sent_code = mock_run.call_args[0][0]
        assert "Databricks notebook source" in sent_code


def test_cli_run_reads_cluster_from_config(tmp_path):
    """Test that run reads cluster_id and profile from ~/.pydatalake.toml."""
    script = tmp_path / "test_script.py"
    script.write_text("print('hello')")

    mock_result = RemoteExecutionResult(
        status="Finished", stdout="hello", stderr="", error_message=None, exit_code=0
    )

    config_values = {"databricks": {"cluster_id": "cfg-cluster-123", "profile": "cfg-profile"}}

    with patch(
        "pydatalake.cli.integrations.run.run_with_fallback", return_value=mock_result
    ) as mock_run:
        test_args = ["pydatalake", "run", str(script)]
        env = os.environ.copy()
        env.pop("DATABRICKS_CLUSTER_ID", None)
        with (
            patch.object(sys, "argv", test_args),
            patch.dict(os.environ, env, clear=True),
            patch("pydatalake.cli.integrations.run.load_config", return_value=config_values),
        ):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 0

        call_args = mock_run.call_args
        assert call_args[0][1] == "cfg-cluster-123"
        assert call_args[1]["profile"] == "cfg-profile"


def test_cli_config_set_and_show(tmp_path):
    """Test config subcommand saves and shows values."""
    config_file = tmp_path / ".pydatalake.toml"

    with (
        patch("pydatalake.dbx._config.CONFIG_PATH", config_file),
        patch("pydatalake.cli.auth.config.update_config") as mock_update,
        patch("pydatalake.cli.auth.config.load_config"),
    ):
        mock_update.return_value = {
            "databricks": {"cluster_id": "my-cluster", "profile": "my-profile"}
        }
        test_args = ["pydatalake", "config", "-c", "my-cluster", "--profile", "my-profile"]
        with patch.object(sys, "argv", test_args):
            try:
                main()
            except SystemExit as e:
                if e.code != 0:
                    raise

        mock_update.assert_called_once_with(
            {"databricks": {"cluster_id": "my-cluster", "profile": "my-profile"}}
        )


def test_cli_config_reset_update_check(tmp_path):
    """Test --reset-update-check removes the cached timestamp and update flag."""
    config_file = tmp_path / ".pydatalake.toml"
    config_file.write_text(
        '[cli]\nlast_update_check = "2026-01-01T00:00:00+00:00"\n'
        'is_update_available = true\nlatest_version = "0.9.0"\n'
        '[databricks]\nprofile = "default"\n'
    )

    with patch("pydatalake.dbx._config.CONFIG_PATH", config_file):
        test_args = ["pydatalake", "config", "--reset-update-check"]
        with patch.object(sys, "argv", test_args):
            try:
                main()
            except SystemExit as e:
                if e.code != 0:
                    raise

    saved = tomllib.loads(config_file.read_text())
    assert "last_update_check" not in saved.get("cli", {})
    assert "is_update_available" not in saved.get("cli", {})
    assert "latest_version" not in saved.get("cli", {})
    assert saved["databricks"]["profile"] == "default"


def test_cli_config_reset_update_check_no_cli_section(tmp_path):
    """Test --reset-update-check is a no-op when there is no cli section."""
    config_file = tmp_path / ".pydatalake.toml"
    config_file.write_text('[databricks]\nprofile = "default"\n')

    with patch("pydatalake.dbx._config.CONFIG_PATH", config_file):
        test_args = ["pydatalake", "config", "--reset-update-check"]
        with patch.object(sys, "argv", test_args):
            try:
                main()
            except SystemExit as e:
                if e.code != 0:
                    raise

    saved = tomllib.loads(config_file.read_text())
    assert "cli" not in saved
    assert saved["databricks"]["profile"] == "default"


def test_cli_login_no_databricks_binary():
    test_args = ["pydatalake", "login", "--host", "https://example.cloud.databricks.com"]
    with (
        patch.object(sys, "argv", test_args),
        patch("pydatalake.cli._internal.helpers.shutil.which", return_value=None),
    ):
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 1


def test_cli_login_with_host_and_profile():
    test_args = [
        "pydatalake",
        "login",
        "--host",
        "https://example.cloud.databricks.com",
        "--profile",
        "my-profile",
    ]
    with (
        patch.object(sys, "argv", test_args),
        patch("pydatalake.cli._internal.helpers.shutil.which", return_value="/usr/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ) as mock_call,
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._select_warehouse"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        try:
            main()
        except SystemExit as e:
            if e.code != 0:
                raise

    mock_call.assert_called_once_with(
        [
            "/usr/bin/databricks",
            "auth",
            "login",
            "--host",
            "https://example.cloud.databricks.com",
            "--profile",
            "my-profile",
        ],
        timeout=60,
    )


def test_cli_login_prompts_for_host_when_no_config():
    """With no saved host and no packaged default, `login` asks for the workspace URL."""
    prompted_host = "https://prompted.cloud.databricks.com"
    test_args = ["pydatalake", "login"]
    with (
        patch.object(sys, "argv", test_args),
        patch(
            "pydatalake.cli.auth.login._check_databricks_cli", return_value="/usr/bin/databricks"
        ),
        patch("pydatalake.cli.auth.login._login_athena", return_value=False),
        patch("pydatalake.cli.auth.login.save_status"),
        patch("pydatalake.cli._internal.helpers.shutil.which", return_value="/usr/bin/databricks"),
        patch(
            "pydatalake.cli.auth.login.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0),
        ) as mock_call,
        patch("pydatalake.cli.auth.login.get_config_section", side_effect=lambda _s: {}),
        patch("pydatalake.cli.auth.login._prompt", return_value=prompted_host),
        patch("pydatalake.cli.auth.login.update_config"),
        patch("pydatalake.cli.auth.login._select_cluster"),
        patch("pydatalake.cli.auth.login._select_warehouse"),
        patch("pydatalake.cli.auth.login._print_config"),
    ):
        try:
            main()
        except SystemExit as e:
            if e.code != 0:
                raise

    assert prompted_host in mock_call.call_args[0][0]


def test_build_workspace_client_with_host_token():
    mock_ws, mock_sdk, modules = _make_mock_sdk()
    with patch.dict("sys.modules", modules):
        w = _build_workspace_client(
            host="https://my.databricks.com", token="dapi-xxx", profile=None
        )
    mock_sdk.WorkspaceClient.assert_called_once_with(
        host="https://my.databricks.com", token="dapi-xxx"
    )
    assert w is mock_sdk.WorkspaceClient.return_value


def test_build_workspace_client_with_profile():
    mock_ws, mock_sdk, modules = _make_mock_sdk()
    with patch.dict("sys.modules", modules):
        _build_workspace_client(host=None, token=None, profile="my-profile")
    mock_sdk.WorkspaceClient.assert_called_once_with(profile="my-profile")


def test_build_workspace_client_no_args():
    mock_ws, mock_sdk, modules = _make_mock_sdk()
    with patch.dict("sys.modules", modules):
        _build_workspace_client(host=None, token=None, profile=None)
    mock_sdk.WorkspaceClient.assert_called_once_with()


def test_on_cluster_resolved_called_with_name_and_state():
    mock_ws, _, modules = _make_mock_sdk(data="output", cluster_name="my-cluster")

    calls = []
    with patch.dict("sys.modules", modules):
        run_on_databricks(
            "print('hi')",
            "cluster-abc",
            on_cluster_resolved=lambda name, state: calls.append((name, state)),
        )

    assert calls == [("my-cluster", "RUNNING")]


def test_on_cluster_resolved_uses_cluster_id_when_name_is_none():
    mock_ws, _, modules = _make_mock_sdk(data="output", cluster_name=None)

    calls = []
    with patch.dict("sys.modules", modules):
        run_on_databricks(
            "print('hi')",
            "cluster-abc",
            on_cluster_resolved=lambda name, state: calls.append((name, state)),
        )

    assert calls == [("cluster-abc", "RUNNING")]


def test_on_cluster_resolved_not_called_when_cluster_not_running():
    mock_ws, _, modules = _make_mock_sdk(cluster_state="TERMINATED")

    calls = []
    with patch.dict("sys.modules", modules):
        with pytest.raises(ClusterNotRunningError):
            run_on_databricks(
                "print('hi')",
                "cluster-abc",
                on_cluster_resolved=lambda name, state: calls.append((name, state)),
            )

    assert calls == []


def _make_running_cluster_mock(cluster_id, cluster_name, source="UI"):
    """Helper: a minimal mock cluster object with RUNNING state."""
    c = MagicMock()
    c.cluster_id = cluster_id
    c.cluster_name = cluster_name
    c.state = _mock_state("RUNNING")
    c.cluster_source = _mock_state(source)
    return c


def test_run_with_fallback_succeeds_on_primary():
    """Happy path: primary cluster is running, no fallback needed."""
    mock_ws, _, modules = _make_mock_sdk(data="result")

    with patch.dict("sys.modules", modules):
        result = run_with_fallback("print('hi')", "cluster-primary")

    assert result.exit_code == 0
    assert result.stdout == "result"
    # clusters.list should NOT have been called
    mock_ws.clusters.list.assert_not_called()


def test_run_with_fallback_retries_on_running_cluster():
    """Primary not running → discovers fallback → retries successfully."""
    mock_ws, mock_sdk, modules = _make_mock_sdk(cluster_state="TERMINATED")

    fallback_cluster = _make_running_cluster_mock("cluster-fallback", "fallback-cluster")

    # After the first clusters.get (TERMINATED) triggers ClusterNotRunningError,
    # clusters.list returns one running cluster.
    # The second clusters.get (for the fallback) must return RUNNING.
    fallback_mock_cluster = MagicMock()
    fallback_mock_cluster.state = _mock_state("RUNNING")
    fallback_mock_cluster.cluster_name = "fallback-cluster"

    mock_ws.clusters.list.return_value = [fallback_cluster]
    mock_ws.clusters.get.side_effect = [
        mock_ws.clusters.get.return_value,  # first call: TERMINATED (already set up)
        mock_ws.clusters.get.return_value,  # primary looked up again for ranking
        fallback_mock_cluster,  # second call: RUNNING fallback
    ]

    # Make the command execution succeed on second attempt
    mock_result = MagicMock()
    mock_result.status = _mock_state("Finished")
    mock_results = MagicMock()
    mock_results.result_type = _mock_state("text")
    mock_results.data = "fallback output"
    mock_results.cause = None
    mock_results.summary = None
    mock_result.results = mock_results
    mock_ws.command_execution.execute.return_value.result.return_value = mock_result

    with patch.dict("sys.modules", modules):
        result = run_with_fallback("print('hi')", "cluster-primary")

    assert result.exit_code == 0
    assert result.stdout == "fallback output"


def test_run_with_fallback_no_running_clusters_raises():
    """Primary not running and no running clusters → re-raise ClusterNotRunningError."""
    mock_ws, _, modules = _make_mock_sdk(cluster_state="TERMINATED")
    mock_ws.clusters.list.return_value = []

    with patch.dict("sys.modules", modules):
        with pytest.raises(ClusterNotRunningError, match="no other suitable running cluster"):
            run_with_fallback("print('hi')", "cluster-primary")


def test_run_with_fallback_refuses_a_worse_ranked_cluster(monkeypatch):
    """With a site rank, the primary is never swapped for a worse-ranked cluster."""
    mock_ws, _, modules = _make_mock_sdk(cluster_state="TERMINATED")
    mock_ws.clusters.get.return_value.data_security_mode = _mock_state("USER_ISOLATION")
    legacy = _make_running_cluster_mock("legacy-1", "legacy")
    legacy.data_security_mode = _mock_state("LEGACY_SINGLE_USER")
    mock_ws.clusters.list.return_value = [legacy]
    monkeypatch.setattr(
        _site, "cluster_rank", lambda c: 0 if c.data_security_mode == "USER_ISOLATION" else 1
    )

    with patch.dict("sys.modules", modules), pytest.raises(ClusterNotRunningError):
        run_with_fallback("print('hi')", "cluster-primary")


def test_run_with_fallback_ignores_job_clusters():
    """A running job cluster is not a fallback."""
    mock_ws, _, modules = _make_mock_sdk(cluster_state="TERMINATED")
    mock_ws.clusters.list.return_value = [_make_running_cluster_mock("job-1", "job", "JOB")]

    with patch.dict("sys.modules", modules), pytest.raises(ClusterNotRunningError):
        run_with_fallback("print('hi')", "cluster-primary")


def test_run_with_fallback_on_fallback_callback():
    """on_fallback is called with (original_id, fallback_id, fallback_name)."""
    mock_ws, _, modules = _make_mock_sdk(cluster_state="TERMINATED")

    fallback_cluster = _make_running_cluster_mock("cluster-fallback", "fallback-cluster")

    fallback_mock_cluster = MagicMock()
    fallback_mock_cluster.state = _mock_state("RUNNING")
    fallback_mock_cluster.cluster_name = "fallback-cluster"

    mock_ws.clusters.list.return_value = [fallback_cluster]
    mock_ws.clusters.get.side_effect = [
        mock_ws.clusters.get.return_value,
        mock_ws.clusters.get.return_value,  # primary looked up again for ranking
        fallback_mock_cluster,
    ]

    mock_result = MagicMock()
    mock_result.status = _mock_state("Finished")
    mock_results = MagicMock()
    mock_results.result_type = _mock_state("text")
    mock_results.data = "ok"
    mock_results.cause = None
    mock_results.summary = None
    mock_result.results = mock_results
    mock_ws.command_execution.execute.return_value.result.return_value = mock_result

    calls = []
    with patch.dict("sys.modules", modules):
        run_with_fallback(
            "print('hi')",
            "cluster-primary",
            on_fallback=lambda orig, fb_id, fb_name: calls.append((orig, fb_id, fb_name)),
        )

    assert calls == [("cluster-primary", "cluster-fallback", "fallback-cluster")]


def test_run_with_fallback_on_cluster_resolved_fires_for_fallback():
    """on_cluster_resolved is also called for the fallback cluster."""
    mock_ws, _, modules = _make_mock_sdk(cluster_state="TERMINATED")

    fallback_cluster = _make_running_cluster_mock("cluster-fallback", "fallback-cluster")

    fallback_mock_cluster = MagicMock()
    fallback_mock_cluster.state = _mock_state("RUNNING")
    fallback_mock_cluster.cluster_name = "fallback-cluster"

    mock_ws.clusters.list.return_value = [fallback_cluster]
    mock_ws.clusters.get.side_effect = [
        mock_ws.clusters.get.return_value,
        mock_ws.clusters.get.return_value,  # primary looked up again for ranking
        fallback_mock_cluster,
    ]

    mock_result = MagicMock()
    mock_result.status = _mock_state("Finished")
    mock_results = MagicMock()
    mock_results.result_type = _mock_state("text")
    mock_results.data = "ok"
    mock_results.cause = None
    mock_results.summary = None
    mock_result.results = mock_results
    mock_ws.command_execution.execute.return_value.result.return_value = mock_result

    resolved = []
    with patch.dict("sys.modules", modules):
        run_with_fallback(
            "print('hi')",
            "cluster-primary",
            on_cluster_resolved=lambda name, state: resolved.append((name, state)),
        )

    assert resolved == [("fallback-cluster", "RUNNING")]


def test_cli_run_spinner_uses_cluster_name(tmp_path):
    """on_cluster_resolved callback updates the spinner text."""
    script = tmp_path / "test_script.py"
    script.write_text("print('hello')")

    captured_callback = {}

    def fake_run_with_fallback(code, cluster_id, **kwargs):
        cb = kwargs.get("on_cluster_resolved")
        if cb:
            cb("my-cluster", "RUNNING")
        captured_callback["fired"] = True
        return RemoteExecutionResult(
            status="Finished", stdout="hello", stderr="", error_message=None, exit_code=0
        )

    with patch(
        "pydatalake.cli.integrations.run.run_with_fallback", side_effect=fake_run_with_fallback
    ):
        test_args = ["pydatalake", "run", str(script), "-c", "cluster-xyz"]
        with (
            patch.object(sys, "argv", test_args),
            patch("pydatalake.cli.integrations.run.load_config", return_value={}),
        ):
            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 0

    assert captured_callback.get("fired") is True


def test_cli_run_fallback_warning_printed(tmp_path):
    """on_fallback callback triggers a visible warning message."""
    script = tmp_path / "test_script.py"
    script.write_text("print('hello')")

    def fake_run_with_fallback(code, cluster_id, **kwargs):
        cb = kwargs.get("on_fallback")
        if cb:
            cb("cluster-primary", "cluster-fallback", "fallback-name")
        return RemoteExecutionResult(
            status="Finished", stdout="hello", stderr="", error_message=None, exit_code=0
        )

    with patch(
        "pydatalake.cli.integrations.run.run_with_fallback", side_effect=fake_run_with_fallback
    ):
        test_args = ["pydatalake", "run", str(script), "-c", "cluster-primary"]
        with (
            patch.object(sys, "argv", test_args),
            patch("pydatalake.cli.integrations.run.load_config", return_value={}),
            patch("pydatalake.cli.integrations.run.console") as mock_console,
        ):
            with pytest.raises(SystemExit):
                main()

    printed_args = [str(call) for call in mock_console.print.call_args_list]
    assert any("fallback-name" in s or "cluster-fallback" in s for s in printed_args)
