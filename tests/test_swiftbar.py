"""Tests for the SwiftBar menubar renderer and ``pdl status --format swiftbar``."""

from __future__ import annotations

import tomllib
from datetime import datetime
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from pydatalake.cli import app
from pydatalake.cli._internal import swiftbar
from pydatalake.cli._internal.connection_status import UNREACHABLE, ConnectionStatus
from pydatalake.cli._internal.live_status import ProbeResult
from pydatalake.cli._internal.swiftbar import render_swiftbar, render_swiftbar_error
from pydatalake.cli.maintenance import status as status_mod

_T = datetime(2026, 11, 18, 14, 41)
_PDL = "/u/bin/pdl"
_GREEN, _YELLOW, _RED, _GREY = "#34C759", "#FFCC00", "#FF3B30", "#8E8E93"

_CONNECTED = ProbeResult(ConnectionStatus.connected, None, 0.3)
_FAILED = ProbeResult(ConnectionStatus.failed, "credentials expired or invalid", 0.4)
_UNREACHABLE = ProbeResult(UNREACHABLE, "timed out after 10s", 10.0)
_NOT_CONFIGURED = ProbeResult(ConnectionStatus.not_configured)


def _results(databricks=_CONNECTED, athena=_CONNECTED, bigquery=_NOT_CONFIGURED) -> dict:
    return {"databricks": databricks, "athena": athena, "bigquery": bigquery}


def _render(results: dict, *, pdl: str = _PDL, checked_at: datetime = _T) -> list[str]:
    with patch.object(swiftbar, "format_authed_ago", return_value=None):
        return render_swiftbar(results, pdl=pdl, checked_at=checked_at).splitlines()


@pytest.mark.parametrize(
    ("results", "colour"),
    [
        (_results(), _GREEN),
        (_results(athena=_UNREACHABLE), _YELLOW),
        (_results(databricks=_UNREACHABLE, athena=_FAILED), _RED),
        (_results(databricks=_NOT_CONFIGURED, athena=_NOT_CONFIGURED), _GREY),
    ],
)
def test_title_colour_rollup(results: dict, colour: str) -> None:
    assert _render(results)[0] == f"| sfimage=cylinder.split.1x2.fill sfcolor={colour}"


def test_rows_in_connection_order_with_state_text() -> None:
    results = _results(athena=_FAILED)
    with patch.object(swiftbar, "format_authed_ago", return_value="2h ago"):
        lines = render_swiftbar(results, pdl=_PDL, checked_at=_T).splitlines()
    dbx = f"Databricks — connected · authed 2h ago | sfimage=circle.fill sfcolor={_GREEN}"
    aws = f"AWS — failed · credentials expired or invalid | sfimage=circle.fill sfcolor={_RED}"
    bq = f"BigQuery — not configured | sfimage=circle sfcolor={_GREY}"
    assert lines.index(dbx) < lines.index(aws) < lines.index(bq)


def test_unreachable_row_is_yellow_with_detail() -> None:
    lines = _render(_results(databricks=_UNREACHABLE))
    row = f"Databricks — unreachable · timed out after 10s | sfimage=circle.fill sfcolor={_YELLOW}"
    assert row in lines


def test_reconnect_only_for_failed() -> None:
    lines = _render(_results(databricks=_UNREACHABLE, athena=_FAILED))
    reconnects = [line for line in lines if line.startswith("--Reconnect")]
    assert len(reconnects) == 1
    assert reconnects[0] == (
        f'--Reconnect AWS… | bash="{_PDL}" param1=menubar-reconnect param2=aws terminal=true'
    )


def test_reconnect_follows_its_failed_row() -> None:
    lines = _render(_results(athena=_FAILED))
    aws_row = next(i for i, line in enumerate(lines) if line.startswith("AWS — failed"))
    assert lines[aws_row + 1].startswith("--Reconnect AWS…")


def test_reconnect_quotes_path_with_spaces() -> None:
    lines = _render(_results(athena=_FAILED), pdl="/Users/Jane Doe/.local/bin/pdl")
    reconnect = next(line for line in lines if line.startswith("--Reconnect"))
    # SwiftBar's parameter parser doesn't nest quotes: the action has exactly one quoted value.
    assert 'bash="/Users/Jane Doe/.local/bin/pdl" param1=menubar-reconnect' in reconnect
    assert "'" not in reconnect
    assert reconnect.count('"') == 2


def test_detail_is_sanitised() -> None:
    detail = "boom | color=red\nsecond   line " + "x" * 200
    lines = _render(_results(athena=ProbeResult(ConnectionStatus.failed, detail, 0.1)))
    row = next(line for line in lines if line.startswith("AWS — failed"))
    text, params = row.split(" | ")
    assert row.count("|") == 1
    assert "color=red" not in params
    assert "boom / color=red second line" in text
    assert len(text) <= len("AWS — failed · ") + 80
    assert text.endswith("…")


@pytest.mark.parametrize(
    ("checked_at", "expected"),
    [
        (datetime(2026, 11, 18, 14, 41), "2:41 pm"),
        (datetime(2026, 11, 18, 9, 5), "9:05 am"),
        (datetime(2026, 11, 18, 0, 0), "12:00 am"),
        (datetime(2026, 11, 18, 12, 30), "12:30 pm"),
    ],
)
def test_footer_clock_time_and_check_now(checked_at: datetime, expected: str) -> None:
    lines = _render(_results(), checked_at=checked_at)
    assert f"Last checked {expected} | color={_GREY}" in lines
    assert lines[-1] == "Check now | refresh=true"


def test_error_menu() -> None:
    lines = render_swiftbar_error("bad toml | here", checked_at=_T).splitlines()
    assert lines[0] == f"| sfimage=exclamationmark.triangle.fill sfcolor={_RED}"
    assert any(line.startswith("pydatalake status failed: bad toml / here") for line in lines)
    assert lines[-1] == "Check now | refresh=true"


# ── pdl status --format swiftbar ─────────────────────────────────────────────


def _invoke_swiftbar(args: list[str], *, pdl_kwargs: dict | None = None, **probe_kwargs: object):
    probe_kwargs.setdefault("return_value", _results(athena=_FAILED))
    pdl_kwargs = pdl_kwargs or {"return_value": _PDL}
    with (
        patch.object(status_mod, "probe_connections", **probe_kwargs) as probe,
        patch.object(status_mod, "load_config", return_value={}),
        patch.object(swiftbar, "format_authed_ago", return_value=None),
        patch.object(status_mod, "pdl_executable", **pdl_kwargs),
    ):
        result = CliRunner().invoke(app, ["status", *args])
    return result, probe


def test_swiftbar_format_exits_zero_even_when_failed() -> None:
    result, probe = _invoke_swiftbar(["--format", "swiftbar"])
    assert result.exit_code == 0
    assert result.stdout.splitlines()[0] == f"| sfimage=cylinder.split.1x2.fill sfcolor={_RED}"
    assert f'bash="{_PDL}" param1=menubar-reconnect param2=aws' in result.stdout
    probe.assert_called_once_with({})  # implies --live even without the flag


def test_swiftbar_renders_error_menu_when_probing_raises() -> None:
    error = tomllib.TOMLDecodeError("Invalid value", "x = ", 4)
    result, _ = _invoke_swiftbar(["--live", "--format", "swiftbar"], side_effect=error)
    assert result.exit_code == 0
    assert "pydatalake status failed: " in result.stdout
    assert result.stdout.splitlines()[0].startswith("| sfimage=exclamationmark.triangle.fill")


def test_swiftbar_renders_error_menu_when_pdl_not_found() -> None:
    missing = RuntimeError("Could not find the pdl executable.")
    result, _ = _invoke_swiftbar(["--format", "swiftbar"], pdl_kwargs={"side_effect": missing})
    assert result.exit_code == 0
    assert "Could not find the pdl executable" in result.stdout
