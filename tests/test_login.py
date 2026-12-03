"""Tests for the pdl login command."""

import pytest
import typer
from typer.testing import CliRunner

import pydatalake.cli.auth.login as login_mod
from pydatalake.cli import app


def test_login_bigquery_runs_gcloud_and_saves(monkeypatch):
    monkeypatch.setattr(login_mod.shutil, "which", lambda _: "/usr/bin/gcloud")
    monkeypatch.setattr(login_mod, "_prompt", lambda *a, **k: "my-gcp-project")
    calls = []
    monkeypatch.setattr(login_mod.subprocess, "run", lambda *a, **k: calls.append(a[0]) or None)
    saved = {}
    monkeypatch.setattr(login_mod, "update_bigquery", lambda u: saved.update(u))
    monkeypatch.setattr(login_mod, "save_status", lambda *a, **k: None)
    monkeypatch.setattr(login_mod, "get_config_section", lambda _: {})

    result = login_mod._login_bigquery()
    assert result is True
    # Sets up ADC + the ADC quota project only — the backend reads ADC, not the
    # gcloud CLI credential, so `gcloud auth login` / `gcloud config set project`
    # are deliberately skipped (the latter routes through the stale-prone CLI
    # credential and writes a value the client never reads).
    assert calls == [
        ["gcloud", "auth", "application-default", "login"],
        ["gcloud", "auth", "application-default", "set-quota-project", "my-gcp-project"],
    ]
    assert saved["project"] == "my-gcp-project"


def test_login_bigquery_quota_project_failure_is_nonfatal(monkeypatch):
    """A failing set-quota-project only warns; ADC login still succeeds."""
    monkeypatch.setattr(login_mod.shutil, "which", lambda _: "/usr/bin/gcloud")
    monkeypatch.setattr(login_mod, "_prompt", lambda *a, **k: "my-gcp-project")

    def fake_run(cmd, **kwargs):
        if "set-quota-project" in cmd:
            raise login_mod.subprocess.CalledProcessError(1, cmd)
        return None

    monkeypatch.setattr(login_mod.subprocess, "run", fake_run)
    saved = {}
    monkeypatch.setattr(login_mod, "update_bigquery", lambda u: saved.update(u))
    statuses = []
    monkeypatch.setattr(
        login_mod, "save_status", lambda conn, status, **kw: statuses.append((conn, status))
    )
    marked = []
    monkeypatch.setattr(login_mod, "mark_authenticated", lambda conn: marked.append(conn))
    monkeypatch.setattr(login_mod, "get_config_section", lambda _: {})

    result = login_mod._login_bigquery()
    assert result is True
    assert saved["project"] == "my-gcp-project"
    # The quota-project permission gap is not an auth failure: BigQuery is marked
    # authenticated, and no failed status is recorded.
    assert login_mod.BIGQUERY in marked
    assert (login_mod.BIGQUERY, login_mod.ConnectionStatus.failed) not in statuses


def test_login_bigquery_missing_gcloud(monkeypatch):
    """Missing gcloud exits 1 and leaves the connection not_configured (a setup gap)."""
    monkeypatch.setattr(login_mod.shutil, "which", lambda _: None)
    statuses = []
    monkeypatch.setattr(
        login_mod, "save_status", lambda conn, status, **kw: statuses.append((conn, status))
    )

    with pytest.raises(typer.Exit) as exc_info:
        login_mod._login_bigquery()

    assert exc_info.value.exit_code == 1
    assert (login_mod.BIGQUERY, login_mod.ConnectionStatus.not_configured) in statuses


def test_login_command_missing_gcloud_is_not_configured(monkeypatch):
    """`pdl login -c bigquery` without gcloud: clean message, exit 1, not_configured."""
    monkeypatch.setattr(login_mod.shutil, "which", lambda _: None)
    statuses = []
    monkeypatch.setattr(
        login_mod, "save_status", lambda conn, status, **kw: statuses.append((conn, status))
    )

    result = CliRunner().invoke(app, ["login", "-c", "bigquery"])

    assert result.exit_code == 1
    # The install guidance survives intact (not collapsed to one line / no traceback).
    assert "gcloud CLI not found" in result.output
    assert "brew install --cask google-cloud-sdk" in result.output
    assert "Traceback" not in result.output
    # A missing binary is a setup gap, not an auth failure.
    assert (login_mod.BIGQUERY, login_mod.ConnectionStatus.not_configured) in statuses
    assert (login_mod.BIGQUERY, login_mod.ConnectionStatus.failed) not in statuses


def test_bigquery_in_valid_connections():
    assert "bigquery" in login_mod._VALID_CONNECTIONS
