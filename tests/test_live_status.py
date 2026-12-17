"""Tests for ``pydatalake status --live`` probes and rendering."""

from __future__ import annotations

import json
import threading
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest
import requests
from databricks.sdk.errors import PermissionDenied, Unauthenticated
from google.auth.exceptions import RefreshError
from rich.console import Console
from typer.testing import CliRunner

from pydatalake.cli import app
from pydatalake.cli._internal import connection_status as cli_cs
from pydatalake.cli._internal import live_status
from pydatalake.cli._internal.live_status import ProbeResult, probe_connections
from pydatalake.cli.maintenance import status as status_mod
from pydatalake.exceptions import AuthenticationError

_DBX_CONFIG = {"databricks": {"host": "https://example.databricks.com", "profile": "p"}}
_AWS_CONFIG = {"athena": {"aws_account_id": "1", "aws_role": "r", "aws_profile": "ap"}}
_BQ_CONFIG = {"bigquery": {"project": "proj"}}


# ── Databricks probe ─────────────────────────────────────────────────────────


def _probe_dbx_with(me_side_effect: object) -> tuple[str, str | None, MagicMock]:
    sdk = MagicMock()
    config_mod = MagicMock()
    sdk.WorkspaceClient.return_value.current_user.me.side_effect = me_side_effect
    with (
        patch.object(live_status, "dbx_sdk", sdk),
        patch.object(live_status, "dbx_config", config_mod),
    ):
        state, detail = live_status._probe_databricks(_DBX_CONFIG)
    sdk.WorkspaceClient.assert_called_once_with(config=config_mod.Config.return_value)
    return state, detail, config_mod


def test_databricks_connected_passes_timeouts_and_profile() -> None:
    state, detail, config_mod = _probe_dbx_with(None)
    assert (state, detail) == ("connected", None)
    kwargs = config_mod.Config.call_args.kwargs
    assert kwargs["profile"] == "p"
    assert kwargs["http_timeout_seconds"] == live_status._PROBE_TIMEOUT_SECONDS
    assert kwargs["retry_timeout_seconds"] == live_status._PROBE_TIMEOUT_SECONDS


@pytest.mark.parametrize(
    "exc",
    [
        Unauthenticated("token revoked"),
        PermissionDenied("no workspace access"),
        ValueError("default auth: cannot configure default credentials"),
        ValueError("default auth: ... use --profile to specify which profile"),
    ],
)
def test_databricks_auth_errors_are_failed(exc: Exception) -> None:
    state, detail, _ = _probe_dbx_with(exc)
    assert state == "failed"
    assert detail


def test_databricks_network_error_is_unreachable() -> None:
    state, detail, _ = _probe_dbx_with(requests.exceptions.ConnectionError("offline"))
    assert state == "unreachable"
    assert "offline" in detail


def test_databricks_offline_cli_refresh_is_unreachable_not_failed() -> None:
    exc = ValueError(
        "default auth: databricks-cli: cannot get access token: "
        "dial tcp: lookup example.databricks.com: no such host"
    )
    state, _, _ = _probe_dbx_with(exc)
    assert state == "unreachable"


def test_databricks_missing_sdk_is_failed_with_install_hint() -> None:
    config_mod = MagicMock()
    config_mod.Config.side_effect = ModuleNotFoundError("No module named 'databricks'")
    with patch.object(live_status, "dbx_config", config_mod):
        state, detail = live_status._probe_databricks(_DBX_CONFIG)
    assert state == "failed"
    assert "pydatalake[dbx]" in detail


def test_unexpected_probe_error_is_reported_not_timed_out() -> None:
    def boom() -> tuple[str, None]:
        raise RuntimeError("kaboom")

    state, detail = live_status._with_deadline(boom, 5)
    assert state == "unreachable"
    assert "kaboom" in detail


# ── AWS probe ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("aws_state", "expected"),
    [
        ("valid", "connected"),
        ("invalid", "failed"),
        ("unavailable", "failed"),
        ("unreachable", "unreachable"),
    ],
)
def test_aws_maps_credential_state(aws_state: str, expected: str) -> None:
    with patch.object(live_status, "aws_credential_state", return_value=aws_state) as probe:
        state, _ = live_status._probe_aws(_AWS_CONFIG)
    assert state == expected
    probe.assert_called_once_with("ap")


# ── BigQuery probe ───────────────────────────────────────────────────────────


def _probe_bq_with(cause: BaseException | None, *, is_auth_error: bool = False) -> str:
    backend_cls = MagicMock()
    backend = backend_cls.return_value
    backend._is_auth_error.return_value = is_auth_error
    if cause is not None:
        wrapped = AuthenticationError("BigQuery authentication failed.")
        wrapped.__cause__ = cause
        backend.authenticate.side_effect = wrapped
    with patch.object(live_status, "BigQueryBackend", backend_cls):
        state, _ = live_status._probe_bigquery(_BQ_CONFIG)
    if cause is None:
        backend.authenticate.assert_called_once_with(timeout=live_status._PROBE_TIMEOUT_SECONDS)
    return state


def test_bigquery_connected() -> None:
    assert _probe_bq_with(None) == "connected"


def test_bigquery_refresh_error_is_failed() -> None:
    assert _probe_bq_with(RefreshError("invalid_grant")) == "failed"


def test_bigquery_permission_error_is_failed() -> None:
    assert _probe_bq_with(Exception("403 denied"), is_auth_error=True) == "failed"


def test_bigquery_retryable_refresh_error_is_unreachable() -> None:
    assert _probe_bq_with(RefreshError("temporarily_unavailable", retryable=True)) == "unreachable"


def test_bigquery_network_error_is_unreachable() -> None:
    assert _probe_bq_with(requests.exceptions.ConnectionError("offline")) == "unreachable"


def test_bigquery_missing_extra_is_failed() -> None:
    backend_cls = MagicMock(side_effect=ImportError("google-cloud-bigquery is required"))
    with patch.object(live_status, "BigQueryBackend", backend_cls):
        state, detail = live_status._probe_bigquery(_BQ_CONFIG)
    assert (state, detail) == (
        "failed",
        'google-cloud-bigquery not installed — pip install "pydatalake[bigquery]"',
    )


# ── probe_connections ────────────────────────────────────────────────────────


def _run_probe_connections(probe_states: dict[str, str]) -> tuple[dict, MagicMock]:
    probes = {name: MagicMock(return_value=(state, None)) for name, state in probe_states.items()}
    with (
        patch.dict(live_status._PROBES, probes),
        patch.object(live_status, "save_status") as save,
    ):
        results = probe_connections({**_DBX_CONFIG, **_AWS_CONFIG})
    return results, save


def test_probe_connections_skips_unconfigured_and_keeps_order() -> None:
    results, _ = _run_probe_connections({"databricks": "connected", "athena": "connected"})
    assert list(results) == ["databricks", "athena", "bigquery"]
    assert results["bigquery"] == ProbeResult("not_configured")
    assert results["databricks"].elapsed_s >= 0


def test_probe_connections_persists_conclusive_results_only() -> None:
    _, save = _run_probe_connections({"databricks": "failed", "athena": "unreachable"})
    save.assert_called_once_with("databricks", cli_cs.ConnectionStatus.failed)


def _missing_dbx_sdk():
    config_mod = MagicMock()
    config_mod.Config.side_effect = ModuleNotFoundError("No module named 'databricks'")
    return patch.object(live_status, "dbx_config", config_mod)


@pytest.mark.parametrize(
    ("name", "extra", "missing", "config"),
    [
        ("databricks", "dbx", _missing_dbx_sdk, _DBX_CONFIG),
        (
            "athena",
            "athena",
            lambda: patch.object(live_status, "aws_credential_state", return_value="unavailable"),
            _AWS_CONFIG,
        ),
        (
            "bigquery",
            "bigquery",
            lambda: patch.object(
                live_status, "BigQueryBackend", MagicMock(side_effect=ImportError("no bq"))
            ),
            _BQ_CONFIG,
        ),
    ],
    ids=["databricks", "athena", "bigquery"],
)
def test_missing_client_package_is_failed_but_not_saved(
    name: str, extra: str, missing, config: dict
) -> None:
    with missing(), patch.object(live_status, "save_status") as save:
        results = probe_connections(config)
    result = results[name]
    assert result.state == "failed"
    assert f'pip install "pydatalake[{extra}]"' in result.detail
    assert type(result.detail) is str
    assert result.missing_extra == extra
    save.assert_not_called()


def test_missing_package_does_not_stop_other_results_being_saved() -> None:
    probes = {
        "databricks": MagicMock(return_value=live_status._missing("databricks-sdk", "dbx")),
        "athena": MagicMock(return_value=("failed", "credentials expired or invalid")),
    }
    with (
        patch.dict(live_status._PROBES, probes),
        patch.object(live_status, "save_status") as save,
    ):
        results = probe_connections({**_DBX_CONFIG, **_AWS_CONFIG})
    save.assert_called_once_with("athena", cli_cs.ConnectionStatus.failed)
    assert results["databricks"].missing_extra == "dbx"
    assert results["athena"].missing_extra is None


def test_missing_package_detail_reads_as_before() -> None:
    state, detail = live_status._missing("boto3", "athena")
    assert (state, detail) == ("failed", 'boto3 not installed — pip install "pydatalake[athena]"')


@pytest.mark.parametrize("name", ["databricks", "athena", "bigquery"])
def test_stalled_probe_gives_up_after_deadline_and_is_not_saved(name: str) -> None:
    release = threading.Event()

    def stalled(_config: dict) -> tuple[str, None]:
        release.wait(5)
        return "connected", None

    fast = MagicMock(return_value=("connected", None))
    probes = {key: fast for key in live_status._PROBES} | {name: stalled}
    with (
        patch.dict(live_status._PROBES, probes),
        patch.object(live_status, "_DEADLINE_SECONDS", 0.05),
        patch.object(live_status, "save_status") as save,
    ):
        results = probe_connections({**_DBX_CONFIG, **_AWS_CONFIG, **_BQ_CONFIG})
    release.set()
    assert (results[name].state, results[name].detail) == ("unreachable", "timed out after 0.05s")
    assert all(call.args[0] != name for call in save.call_args_list)


# ── Rendering ────────────────────────────────────────────────────────────────

_LIVE = {
    "databricks": ProbeResult("connected", None, 0.31),
    "athena": ProbeResult("unreachable", "AWS STS did not respond", 5.0),
    "bigquery": ProbeResult("not_configured"),
}
_LIVE_STATES = {name: result.state for name, result in _LIVE.items()}


@pytest.fixture
def _no_token_lookups():
    with (
        patch.object(cli_cs, "format_authed_ago", return_value=None),
        patch.object(cli_cs, "_expiry_for", return_value=None),
    ):
        yield


@pytest.mark.usefixtures("_no_token_lookups")
def test_payload_includes_live_fields() -> None:
    payload = cli_cs.status_payload(_LIVE_STATES, live=_LIVE)
    assert payload["live"] is True
    assert payload["status"] == "partial"
    assert payload["connections"]["databricks"] == {"state": "connected", "elapsed_s": 0.31}
    assert payload["connections"]["athena"]["state"] == "unreachable"
    assert payload["connections"]["athena"]["detail"] == "AWS STS did not respond"
    assert payload["connections"]["bigquery"] == {"state": "not_configured"}


@pytest.mark.usefixtures("_no_token_lookups")
def test_payload_without_live_is_unchanged() -> None:
    payload = cli_cs.status_payload(
        {"databricks": "connected", "athena": "failed", "bigquery": "not_configured"}
    )
    assert "live" not in payload
    assert payload["connections"]["databricks"] == {"state": "connected"}


@pytest.mark.usefixtures("_no_token_lookups")
def test_panel_shows_unreachable_with_detail_and_network_hint() -> None:
    buf = StringIO()
    cli_cs.print_status_panel(Console(file=buf, width=120), force=True, live=_LIVE)
    out = buf.getvalue()
    assert "unreachable" in out
    assert "AWS STS did not respond" in out
    assert "status --live" in out


def test_panel_escapes_markup_in_detail() -> None:
    live = {**_LIVE, "athena": ProbeResult("failed", "bad [bold]token[/bold]", 0.1)}
    buf = StringIO()
    with patch.object(cli_cs, "format_authed_ago", return_value=None):
        cli_cs.print_status_panel(Console(file=buf, width=120), force=True, live=live)
    assert "[bold]token[/bold]" in buf.getvalue()


def test_failed_hint_beats_unreachable() -> None:
    hint = cli_cs._build_hint({"databricks": "failed", "athena": "unreachable"})
    assert "pydatalake auth" in hint


def test_missing_package_hint_replaces_reauth_hint() -> None:
    hint = cli_cs._build_hint(
        {"databricks": "connected", "athena": "failed", "bigquery": "not_configured"},
        missing_extras={"athena": "athena"},
    )
    assert "pydatalake auth" not in hint
    assert "re-authenticate" not in hint
    assert 'pip install "pydatalake\\[athena]"' in hint
    assert "AWS" in hint


def test_missing_package_hint_combines_extras_in_connection_order() -> None:
    hint = cli_cs._build_hint(
        {"databricks": "failed", "athena": "failed", "bigquery": "failed"},
        missing_extras={"bigquery": "bigquery", "databricks": "dbx"},
    )
    assert 'pip install "pydatalake\\[dbx,bigquery]"' in hint
    assert "Databricks and BigQuery" in hint
    # AWS failed on its credentials, so it still gets the re-auth hint.
    assert "pydatalake auth --connection aws" in hint
    assert "re-authenticate AWS" in hint


def test_missing_package_hint_beats_unreachable() -> None:
    hint = cli_cs._build_hint(
        {"databricks": "unreachable", "athena": "failed"},
        missing_extras={"athena": "athena"},
    )
    assert "pip install" in hint
    assert "status --live" not in hint


@pytest.mark.usefixtures("_no_token_lookups")
def test_panel_shows_install_hint_for_missing_package() -> None:
    detail = 'boto3 not installed — pip install "pydatalake[athena]"'
    live = {
        "databricks": ProbeResult("connected", None, 0.2),
        "athena": ProbeResult("failed", detail, 0.01, missing_extra="athena"),
        "bigquery": ProbeResult("not_configured"),
    }
    buf = StringIO()
    cli_cs.print_status_panel(Console(file=buf, width=120), force=True, live=live)
    out = buf.getvalue()
    assert "failed" in out
    assert detail in out
    assert "re-authenticate" not in out
    assert 'Run pip install "pydatalake[athena]" to install the client for AWS' in out


@pytest.mark.usefixtures("_no_token_lookups")
def test_cli_status_live_with_missing_package_shows_install_hint() -> None:
    live = {
        "databricks": ProbeResult(
            "failed",
            'databricks-sdk not installed — pip install "pydatalake[dbx]"',
            0.01,
            missing_extra="dbx",
        ),
        "athena": ProbeResult("not_configured"),
        "bigquery": ProbeResult("not_configured"),
    }
    buf = StringIO()
    with (
        patch.object(status_mod, "probe_connections", return_value=live),
        patch.object(status_mod, "load_config", return_value={}),
        patch.object(status_mod, "console", Console(file=buf, width=200)),
    ):
        result = CliRunner().invoke(app, ["status", "--live"])
    assert result.exit_code == 1
    out = buf.getvalue()
    assert "re-authenticate" not in out
    assert 'Run pip install "pydatalake[dbx]" to install the client for Databricks' in out


# ── CLI ──────────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("_no_token_lookups")
@pytest.mark.parametrize(
    ("live", "exit_code"),
    [
        (_LIVE, 1),
        ({**_LIVE, "athena": ProbeResult("connected", None, 0.5)}, 0),
    ],
)
def test_cli_status_live_json(live: dict, exit_code: int) -> None:
    with (
        patch.object(status_mod, "probe_connections", return_value=live) as probe,
        patch.object(status_mod, "load_config", return_value={}),
    ):
        result = CliRunner().invoke(app, ["status", "--live", "--format", "json"])
    probe.assert_called_once_with({})
    assert result.exit_code == exit_code
    payload = json.loads(result.stdout)
    assert payload["live"] is True
    assert payload["connections"]["athena"]["state"] == live["athena"].state


def test_cli_status_without_live_does_not_probe() -> None:
    with (
        patch.object(status_mod, "probe_connections") as probe,
        patch.object(
            status_mod, "load_statuses", return_value={n: "not_configured" for n in _LIVE}
        ),
    ):
        result = CliRunner().invoke(app, ["status", "--format", "json"])
    probe.assert_not_called()
    assert result.exit_code == 0
    assert "live" not in json.loads(result.stdout)
