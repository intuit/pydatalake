"""Tests for ``pydatalake.cli._internal.token_expiry``."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from pydatalake.cli._internal import token_expiry as te

# --- databricks_expiry ----------------------------------------------------


def test_databricks_expiry_returns_datetime_from_well_formed_cache(tmp_path: Path) -> None:
    cache = tmp_path / "token-cache.json"
    cache.write_text(
        json.dumps(
            {
                "version": 1,
                "tokens": {
                    "https://dbc.example.cloud.databricks.com": {
                        "access_token": "tok",
                        "expiry": "2099-01-01T00:00:00+00:00",
                    }
                },
            }
        )
    )

    with patch.object(te, "_CLI_TOKEN_CACHE_PATH", cache):
        result = te.databricks_expiry("https://dbc.example.cloud.databricks.com")

    assert result == datetime(2099, 1, 1, tzinfo=UTC)


def test_databricks_expiry_handles_host_without_scheme(tmp_path: Path) -> None:
    cache = tmp_path / "token-cache.json"
    cache.write_text(
        json.dumps(
            {
                "tokens": {
                    "https://dbc.example.cloud.databricks.com": {"expiry": "2099-01-01T00:00:00Z"}
                }
            }
        )
    )

    with patch.object(te, "_CLI_TOKEN_CACHE_PATH", cache):
        result = te.databricks_expiry("dbc.example.cloud.databricks.com")

    assert result == datetime(2099, 1, 1, tzinfo=UTC)


def test_databricks_expiry_returns_none_for_missing_file(tmp_path: Path) -> None:
    with patch.object(te, "_CLI_TOKEN_CACHE_PATH", tmp_path / "nope.json"):
        assert te.databricks_expiry("https://dbc.example.cloud.databricks.com") is None


def test_databricks_expiry_returns_none_for_malformed_json(tmp_path: Path) -> None:
    cache = tmp_path / "token-cache.json"
    cache.write_text("not json")
    with patch.object(te, "_CLI_TOKEN_CACHE_PATH", cache):
        assert te.databricks_expiry("https://dbc.example.cloud.databricks.com") is None


def test_databricks_expiry_returns_none_when_host_missing(tmp_path: Path) -> None:
    cache = tmp_path / "token-cache.json"
    cache.write_text(json.dumps({"tokens": {}}))
    with patch.object(te, "_CLI_TOKEN_CACHE_PATH", cache):
        assert te.databricks_expiry("https://other.databricks.com") is None


def test_databricks_expiry_returns_none_when_expiry_field_missing(tmp_path: Path) -> None:
    cache = tmp_path / "token-cache.json"
    cache.write_text(json.dumps({"tokens": {"https://x.databricks.com": {"access_token": "t"}}}))
    with patch.object(te, "_CLI_TOKEN_CACHE_PATH", cache):
        assert te.databricks_expiry("https://x.databricks.com") is None


# --- format_expires_in ----------------------------------------------------


def test_format_expires_in_returns_none_for_none_input() -> None:
    assert te.format_expires_in(None) is None


def test_format_expires_in_returns_bare_compact_duration() -> None:
    future = datetime.now(tz=UTC) + timedelta(hours=2, minutes=15)
    assert te.format_expires_in(future) == "2h 15m"


def test_format_expires_in_returns_none_for_expired_token() -> None:
    past = datetime.now(tz=UTC) - timedelta(minutes=3)
    assert te.format_expires_in(past) is None


# --- authed_at / format_authed_ago ---------------------------------------


def test_authed_at_reads_flat_key() -> None:
    stamp = "2026-07-01T20:00:00+00:00"
    config = {"connections": {"databricks_authed_at": stamp}}
    with patch.object(te, "load_config", return_value=config):
        assert te.authed_at("databricks") == datetime(2026, 7, 1, 20, tzinfo=UTC)


def test_authed_at_none_when_section_missing() -> None:
    with patch.object(te, "load_config", return_value={"connections": {}}):
        assert te.authed_at("databricks") is None


def test_authed_at_none_when_backend_key_missing() -> None:
    config = {"connections": {"athena_authed_at": "2026-07-01T20:00:00+00:00"}}
    with patch.object(te, "load_config", return_value=config):
        assert te.authed_at("databricks") is None


def test_authed_at_none_for_malformed_stamp() -> None:
    config = {"connections": {"databricks_authed_at": "not a datetime"}}
    with patch.object(te, "load_config", return_value=config):
        assert te.authed_at("databricks") is None


def test_format_authed_ago_renders_relative() -> None:
    past = datetime.now(tz=UTC) - timedelta(hours=3, minutes=5)
    with patch.object(te, "authed_at", return_value=past):
        assert te.format_authed_ago("databricks") == "3h 5m ago"


def test_format_authed_ago_none_when_unknown() -> None:
    with patch.object(te, "authed_at", return_value=None):
        assert te.format_authed_ago("databricks") is None


def test_format_authed_ago_none_for_future_stamp() -> None:
    future = datetime.now(tz=UTC) + timedelta(minutes=5)
    with patch.object(te, "authed_at", return_value=future):
        assert te.format_authed_ago("databricks") is None
