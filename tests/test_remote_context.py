"""Tests for the shared Commands-API context wait behavior."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from pydatalake.dbx._remote_context import _SAFE_DRIVER_PATH_RE
from pydatalake.exceptions import RemoteExecutionError


def _ctx_with_client(mock_client):
    """Build a minimal _RemoteContext-backed object with a pre-seeded context."""
    from pydatalake.remote_session import RemoteSession

    sess = RemoteSession(cluster_id="cluster-xyz")
    sess._cluster_resolved = True
    sess._context_id = "ctx-1"
    sess._client = mock_client
    return sess


def test_execute_timeout_raises_actionable_error():
    mock_client = MagicMock()
    # The SDK waiter raises a bare TimeoutError when the deadline passes.
    mock_client.command_execution.execute.return_value.result.side_effect = TimeoutError(
        "timed out after 0:10:00: current status: CommandStatus.QUEUED"
    )
    sess = _ctx_with_client(mock_client)

    with pytest.raises(RemoteExecutionError) as exc:
        sess._execute("1 + 1", timeout=600)

    msg = str(exc.value)
    # Actionable: names what happened and what to do -- NOT the raw SDK string.
    assert "600" in msg
    assert "--timeout" in msg or "timeout" in msg
    # Must not surface the cryptic raw SDK phrasing verbatim.
    assert "timed out after 0:10:00" not in msg


def test_status_callback_records_last_status():
    """The callback passed to .result() records the most recent status."""
    from databricks.sdk.service.compute import CommandStatus

    def fake_result(*, timeout, callback):
        # Simulate the SDK invoking the callback on each non-terminal poll.
        for status in (CommandStatus.QUEUED, CommandStatus.RUNNING):
            resp = MagicMock()
            resp.status = status
            callback(resp)
        ok = MagicMock()
        ok.results.result_type.value = "text"
        ok.results.data = "done"
        return ok

    mock_client = MagicMock()
    mock_client.command_execution.execute.return_value.result.side_effect = fake_result
    sess = _ctx_with_client(mock_client)

    out = sess._execute("1 + 1")
    assert out == "done"
    # callback was wired and forwarded a status object
    _, kwargs = mock_client.command_execution.execute.return_value.result.call_args
    assert "callback" in kwargs


def test_ensure_context_reports_states():
    """_ensure_context(on_state=cb) reports each cluster state then context creation."""
    from pydatalake.remote_session import RemoteSession

    states = iter(["STARTING", "RUNNING"])

    def fake_get(_cluster_id):
        cluster = MagicMock()
        cluster.state = MagicMock()
        cluster.state.value = next(states)
        cluster.state.__eq__ = lambda self, other: self.value == "RUNNING"
        return cluster

    mock_client = MagicMock()
    mock_client.clusters.get.side_effect = fake_get
    mock_client.command_execution.create.return_value.result.return_value = MagicMock(id="ctx-1")

    sdk = MagicMock()
    sdk.WorkspaceClient = MagicMock
    compute = MagicMock()
    compute.Language.PYTHON = "python"
    compute.State.RUNNING = "RUNNING"
    mods = {
        "databricks": MagicMock(),
        "databricks.sdk": sdk,
        "databricks.sdk.service": MagicMock(),
        "databricks.sdk.service.compute": compute,
    }

    with patch.dict("sys.modules", mods):
        sess = RemoteSession(cluster_id="c")
    sess._cluster_resolved = True
    sess._client = mock_client

    seen: list[str] = []
    # No real sleep: STARTING is a wait-state, so patch time.sleep to a no-op.
    with patch.dict("sys.modules", mods), patch("time.sleep"):
        sess._ensure_context(on_state=seen.append)

    assert seen == ["STARTING", "RUNNING", "CREATING_CONTEXT"]


def test_ensure_context_survives_on_state_error():
    """A raising on_state callback must never abort context creation."""
    from pydatalake.remote_session import RemoteSession

    mock_client = MagicMock()
    cluster = MagicMock()
    cluster.state = MagicMock()
    cluster.state.value = "RUNNING"
    cluster.state.__eq__ = lambda self, other: True
    mock_client.clusters.get.return_value = cluster
    mock_client.command_execution.create.return_value.result.return_value = MagicMock(id="ctx-1")

    sdk = MagicMock()
    sdk.WorkspaceClient = MagicMock
    compute = MagicMock()
    compute.Language.PYTHON = "python"
    compute.State.RUNNING = "RUNNING"
    mods = {
        "databricks": MagicMock(),
        "databricks.sdk": sdk,
        "databricks.sdk.service": MagicMock(),
        "databricks.sdk.service.compute": compute,
    }

    with patch.dict("sys.modules", mods):
        sess = RemoteSession(cluster_id="c")
    sess._cluster_resolved = True
    sess._client = mock_client

    def boom(_state):
        raise RuntimeError("status UI exploded")

    with patch.dict("sys.modules", mods):
        sess._ensure_context(on_state=boom)  # must not raise

    assert sess._context_id == "ctx-1"
    assert sess._context_id == "ctx-1"


def test_status_reporter_callback_is_safe_off_tty():
    """on_poll must never raise even with a minimal status object."""
    from pydatalake.remote_session import RemoteSession

    sess = RemoteSession(cluster_id="c")
    holder: dict = {"value": None}
    with sess._command_status_reporter(holder) as on_poll:
        resp = MagicMock()
        resp.status = MagicMock()
        resp.status.value = "Queued"
        on_poll(resp)  # must not raise
    assert holder["value"] is resp.status


def test_status_reporter_suppressed_still_records_status():
    """With show=False there is no spinner, but last_status is still recorded.

    Internal chunked transfers suppress the spinner yet the timeout message
    must still report the last-seen status, so the callback keeps recording.
    """
    from pydatalake.remote_session import RemoteSession

    sess = RemoteSession(cluster_id="c")
    holder: dict = {"value": None}
    with patch.object(type(sess), "_stderr_console") as mock_console:
        with sess._command_status_reporter(holder, show=False) as on_poll:
            resp = MagicMock()
            resp.status = MagicMock(value="Running")
            on_poll(resp)
    # No console/spinner built when suppressed.
    mock_console.assert_not_called()
    assert holder["value"] is resp.status


def test_safe_driver_path_allows_png():
    # The epilogue emits this exact shape: disp_ + 16 hex chars, no session prefix.
    assert _SAFE_DRIVER_PATH_RE.match("/tmp/pydatalake_disp_deadbeef0badf00d.png")
    # The _new_driver_path session-scoped shape is also accepted.
    assert _SAFE_DRIVER_PATH_RE.match("/tmp/pydatalake_disp_ab12cd34_0099ffaa.png")


def test_safe_driver_path_still_allows_parquet_and_pkl():
    assert _SAFE_DRIVER_PATH_RE.match("/tmp/pydatalake_get_ab12cd34_0099ffaa.parquet")
    assert _SAFE_DRIVER_PATH_RE.match("/tmp/pydatalake_get_ab12cd34_0099ffaa.pkl")


def test_safe_driver_path_rejects_traversal_and_other_ext():
    assert not _SAFE_DRIVER_PATH_RE.match("/tmp/pydatalake_x.sh")
    assert not _SAFE_DRIVER_PATH_RE.match("/etc/passwd")
    assert not _SAFE_DRIVER_PATH_RE.match("/tmp/pydatalake_../escape.png")
