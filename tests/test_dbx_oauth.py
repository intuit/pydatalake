"""Tests for pydatalake.dbx._oauth."""

from __future__ import annotations

import json
import queue
from unittest.mock import MagicMock, patch

import pytest

from pydatalake.dbx import _oauth as oauth_mod
from pydatalake.exceptions import AuthenticationError

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_creds(access_token: str = "tok-123") -> MagicMock:
    token = MagicMock()
    token.access_token = access_token
    creds = MagicMock()
    creds.token.return_value = token
    return creds


# ---------------------------------------------------------------------------
# initiate_browser_auth — host resolution
# ---------------------------------------------------------------------------


def test_initiate_browser_auth_no_host_raises():
    with patch("pydatalake.dbx._oauth.get_config", return_value=None):
        with pytest.raises(AuthenticationError, match="host is not configured"):
            oauth_mod.initiate_browser_auth(host=None)


def test_initiate_browser_auth_oauth_client_failure():
    with (
        patch(
            "pydatalake.dbx._oauth.get_config",
            return_value="https://myorg.databricks.com",
        ),
        patch("pydatalake.dbx._oauth.OAuthClient") as mock_client_cls,
    ):
        mock_client_cls.from_host.side_effect = RuntimeError("OIDC not available")
        with pytest.raises(AuthenticationError, match="Failed to initiate"):
            oauth_mod.initiate_browser_auth(host="https://myorg.databricks.com")


def test_initiate_browser_auth_timeout():

    mock_consent = MagicMock()
    mock_consent.authorization_url = "https://myorg.databricks.com/oidc/v1/authorize?foo=bar"

    # Replace the module-level queue with one that times out immediately.
    empty_q: queue.Queue[dict] = queue.Queue()

    with (
        patch(
            "pydatalake.dbx._oauth.get_config",
            return_value="https://myorg.databricks.com",
        ),
        patch("pydatalake.dbx._oauth.OAuthClient") as mock_client_cls,
        patch("pydatalake.dbx._oauth._ensure_callback_server"),
        patch.object(oauth_mod, "_server", MagicMock()),
        patch.object(oauth_mod, "_callback_queue", empty_q),
        patch("builtins.print"),
        patch("pydatalake.dbx._oauth.webbrowser.open"),
    ):
        mock_client_cls.from_host.return_value.initiate_consent.return_value = mock_consent
        # Override timeout to 0 so the test doesn't actually wait 5 min.
        with patch.object(oauth_mod, "_AUTH_TIMEOUT_SECONDS", 0):
            with pytest.raises(AuthenticationError, match="timed out"):
                oauth_mod.initiate_browser_auth(host="https://myorg.databricks.com")


def test_initiate_browser_auth_success():

    mock_consent = MagicMock()
    mock_consent.authorization_url = "https://myorg.databricks.com/oidc/v1/authorize?state=abc"
    creds = _make_creds("fresh-token")
    mock_consent.exchange_callback_parameters.return_value = creds

    query = {"code": "authcode", "state": "abc"}
    ready_q: queue.Queue[dict] = queue.Queue()
    ready_q.put(query)

    with (
        patch(
            "pydatalake.dbx._oauth.get_config",
            return_value="https://myorg.databricks.com",
        ),
        patch("pydatalake.dbx._oauth.OAuthClient") as mock_client_cls,
        patch("pydatalake.dbx._oauth._ensure_callback_server"),
        patch.object(oauth_mod, "_server", MagicMock()),
        patch("pydatalake.dbx._oauth._reset_callback_queue"),
        patch("pydatalake.dbx._oauth._write_cli_token_cache"),
        patch.object(oauth_mod, "_callback_queue", ready_q),
        patch("builtins.print"),
        patch("pydatalake.dbx._oauth.webbrowser.open"),
    ):
        mock_client_cls.from_host.return_value.initiate_consent.return_value = mock_consent

        token = oauth_mod.initiate_browser_auth(host="https://myorg.databricks.com")

    assert token == "fresh-token"


def test_initiate_browser_auth_exchange_failure():

    mock_consent = MagicMock()
    mock_consent.authorization_url = "https://myorg.databricks.com/oidc/v1/authorize"
    mock_consent.exchange_callback_parameters.side_effect = ValueError("state mismatch")

    query = {"code": "bad", "state": "wrong"}
    ready_q: queue.Queue[dict] = queue.Queue()
    ready_q.put(query)

    with (
        patch(
            "pydatalake.dbx._oauth.get_config",
            return_value="https://myorg.databricks.com",
        ),
        patch("pydatalake.dbx._oauth.OAuthClient") as mock_client_cls,
        patch("pydatalake.dbx._oauth._ensure_callback_server"),
        patch.object(oauth_mod, "_server", MagicMock()),
        patch("pydatalake.dbx._oauth._reset_callback_queue"),
        patch.object(oauth_mod, "_callback_queue", ready_q),
        patch("builtins.print"),
        patch("pydatalake.dbx._oauth.webbrowser.open"),
    ):
        mock_client_cls.from_host.return_value.initiate_consent.return_value = mock_consent

        with pytest.raises(AuthenticationError, match="token exchange failed"):
            oauth_mod.initiate_browser_auth(host="https://myorg.databricks.com")


def test_initiate_browser_auth_oauth_denied():
    """User denying consent returns a clear AuthenticationError."""
    mock_consent = MagicMock()
    mock_consent.authorization_url = "https://myorg.databricks.com/oidc/v1/authorize"

    denial = {"error": "access_denied", "error_description": "User denied the request"}
    ready_q: queue.Queue[dict] = queue.Queue()
    ready_q.put(denial)

    with (
        patch(
            "pydatalake.dbx._oauth.get_config",
            return_value="https://myorg.databricks.com",
        ),
        patch("pydatalake.dbx._oauth.OAuthClient") as mock_client_cls,
        patch("pydatalake.dbx._oauth._ensure_callback_server"),
        patch.object(oauth_mod, "_server", MagicMock()),
        patch("pydatalake.dbx._oauth._reset_callback_queue"),
        patch.object(oauth_mod, "_callback_queue", ready_q),
        patch("builtins.print"),
        patch("pydatalake.dbx._oauth.webbrowser.open"),
    ):
        mock_client_cls.from_host.return_value.initiate_consent.return_value = mock_consent

        with pytest.raises(AuthenticationError, match="User denied the request"):
            oauth_mod.initiate_browser_auth(host="https://myorg.databricks.com")


def test_initiate_browser_auth_port_conflict():
    """Port conflict raises immediately with a clear message, not a 5-min hang."""
    mock_consent = MagicMock()
    mock_consent.authorization_url = "https://myorg.databricks.com/oidc/v1/authorize"

    with (
        patch(
            "pydatalake.dbx._oauth.get_config",
            return_value="https://myorg.databricks.com",
        ),
        patch("pydatalake.dbx._oauth.OAuthClient") as mock_client_cls,
        patch("pydatalake.dbx._oauth._ensure_callback_server"),
        patch.object(oauth_mod, "_server", None),  # server failed to start
        patch("builtins.print"),
        patch("pydatalake.dbx._oauth.webbrowser.open"),
    ):
        mock_client_cls.from_host.return_value.initiate_consent.return_value = mock_consent

        with pytest.raises(AuthenticationError, match="Could not start OAuth callback server"):
            oauth_mod.initiate_browser_auth(host="https://myorg.databricks.com")


# ---------------------------------------------------------------------------
# Public API: pydatalake.auth_databricks
# ---------------------------------------------------------------------------


def test_public_api_exposed():
    import pydatalake

    assert hasattr(pydatalake, "auth_databricks")
    assert callable(pydatalake.auth_databricks)


# ---------------------------------------------------------------------------
# _write_cli_token_cache
# ---------------------------------------------------------------------------


def _make_sdk_token(
    access_token: str = "eyJaccess",
    refresh_token: str = "doaurefresh",
    expiry_iso: str = "2026-04-06T22:02:25.702938+00:00",
) -> MagicMock:
    """Build a mock databricks.sdk.oauth.Token."""
    from datetime import datetime

    token = MagicMock()
    token.access_token = access_token
    token.refresh_token = refresh_token
    token.token_type = "Bearer"
    token.expiry = datetime.fromisoformat(expiry_iso)
    return token


def test_write_cli_token_cache_creates_file(tmp_path):
    """Creates token-cache.json from scratch when it does not exist."""
    cache_path = tmp_path / "token-cache.json"
    token = _make_sdk_token()

    with patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path):
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)

    assert cache_path.exists()
    data = json.loads(cache_path.read_text())
    assert data["version"] == 1
    entry = data["tokens"]["https://myorg.databricks.com"]
    assert entry["access_token"] == "eyJaccess"
    assert entry["refresh_token"] == "doaurefresh"
    assert entry["token_type"] == "Bearer"
    assert "expiry" in entry
    assert "expires_in" in entry
    assert entry["expires_in"] >= 0
    file_mode = cache_path.stat().st_mode & 0o777
    assert file_mode == 0o600


def test_write_cli_token_cache_merges_existing(tmp_path):
    """Adds new host entry without disturbing existing entries."""
    cache_path = tmp_path / "token-cache.json"
    existing = {
        "version": 1,
        "tokens": {
            "https://other.databricks.com": {
                "access_token": "old-token",
                "token_type": "Bearer",
            }
        },
    }
    cache_path.write_text(json.dumps(existing))
    token = _make_sdk_token(access_token="new-token")

    with patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path):
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)

    data = json.loads(cache_path.read_text())
    assert data["tokens"]["https://other.databricks.com"]["access_token"] == "old-token"
    assert data["tokens"]["https://myorg.databricks.com"]["access_token"] == "new-token"


def test_write_cli_token_cache_overwrites_stale_entry(tmp_path):
    """Replaces an existing entry for the same host."""
    cache_path = tmp_path / "token-cache.json"
    existing = {
        "version": 1,
        "tokens": {
            "https://myorg.databricks.com": {
                "access_token": "stale-token",
                "token_type": "Bearer",
            }
        },
    }
    cache_path.write_text(json.dumps(existing))
    token = _make_sdk_token(access_token="fresh-token")

    with patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path):
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)

    data = json.loads(cache_path.read_text())
    assert data["tokens"]["https://myorg.databricks.com"]["access_token"] == "fresh-token"
    assert len(data["tokens"]) == 1


def test_write_cli_token_cache_handles_corrupt_json(tmp_path):
    """Overwrites corrupt JSON with a fresh structure."""
    cache_path = tmp_path / "token-cache.json"
    cache_path.write_text("this is not json {{{{")
    token = _make_sdk_token(access_token="good-token")

    with patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path):
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)

    data = json.loads(cache_path.read_text())
    assert data["tokens"]["https://myorg.databricks.com"]["access_token"] == "good-token"


def test_write_cli_token_cache_swallows_permission_error(tmp_path):
    """Does not raise when the cache file cannot be written."""
    cache_path = tmp_path / "token-cache.json"
    token = _make_sdk_token()

    with (
        patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path),
        patch(
            "pydatalake.dbx._oauth.tempfile.NamedTemporaryFile",
            side_effect=PermissionError("denied"),
        ),
    ):
        # Must not raise — errors are swallowed
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)


def test_write_cli_token_cache_no_refresh_token(tmp_path):
    """Writes entry without refresh_token field when token has none."""
    cache_path = tmp_path / "token-cache.json"
    token = _make_sdk_token()
    token.refresh_token = None  # workspace didn't return one

    with patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path):
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)

    data = json.loads(cache_path.read_text())
    entry = data["tokens"]["https://myorg.databricks.com"]
    assert "refresh_token" not in entry
    assert entry["access_token"] == "eyJaccess"


def test_offline_access_in_scopes():
    """offline_access must be included so a refresh_token is returned."""
    captured_scopes = []

    def capture_scopes(*args, **kwargs):
        captured_scopes.extend(kwargs.get("scopes", []))
        raise RuntimeError("stop after capture")

    with (
        patch("pydatalake.dbx._oauth.get_config", return_value="https://myorg.databricks.com"),
        patch("pydatalake.dbx._oauth.OAuthClient") as mock_cls,
    ):
        mock_cls.from_host.side_effect = capture_scopes
        try:
            oauth_mod.initiate_browser_auth(host="https://myorg.databricks.com")
        except Exception:
            pass

    assert "offline_access" in captured_scopes


# ---------------------------------------------------------------------------
# _write_cli_token_cache — additional branch coverage
# ---------------------------------------------------------------------------


def test_write_cli_token_cache_host_without_https(tmp_path):
    """Prepends https:// when host is bare hostname."""
    cache_path = tmp_path / "token-cache.json"
    token = _make_sdk_token()

    with patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path):
        oauth_mod._write_cli_token_cache("myorg.databricks.com", token)

    data = json.loads(cache_path.read_text())
    assert "https://myorg.databricks.com" in data["tokens"]


def test_write_cli_token_cache_unexpected_structure(tmp_path):
    """Overwrites cache when top-level structure is not a dict with 'tokens'."""
    cache_path = tmp_path / "token-cache.json"
    cache_path.write_text(json.dumps({"version": 1, "tokens": "not-a-dict"}))
    token = _make_sdk_token(access_token="fresh")

    with patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path):
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)

    data = json.loads(cache_path.read_text())
    assert data["tokens"]["https://myorg.databricks.com"]["access_token"] == "fresh"


def test_write_cli_token_cache_naive_expiry_gets_utc(tmp_path):
    """Naive datetime expiry is given UTC timezone before writing."""
    from datetime import datetime

    cache_path = tmp_path / "token-cache.json"
    token = _make_sdk_token()
    token.expiry = datetime(2026, 4, 7, 12, 0, 0)  # naive, no tzinfo

    with patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path):
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)

    data = json.loads(cache_path.read_text())
    expiry = data["tokens"]["https://myorg.databricks.com"]["expiry"]
    assert "+00:00" in expiry or "Z" in expiry or "UTC" in expiry


def test_write_cli_token_cache_tempfile_unlink_on_chmod_failure(tmp_path):
    """Tempfile is removed when chmod raises, and error is swallowed."""
    cache_path = tmp_path / "token-cache.json"
    token = _make_sdk_token()
    created_tmp: list[str] = []

    original_ntf = __import__("tempfile").NamedTemporaryFile

    def capturing_ntf(*args, **kwargs):
        f = original_ntf(*args, **kwargs)
        created_tmp.append(f.name)
        return f

    with (
        patch("pydatalake.dbx._oauth._CLI_TOKEN_CACHE_PATH", cache_path),
        patch("pydatalake.dbx._oauth.tempfile.NamedTemporaryFile", side_effect=capturing_ntf),
        patch("pydatalake.dbx._oauth.os.chmod", side_effect=OSError("chmod failed")),
    ):
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)

    # Error swallowed, no tempfile left on disk
    for p in created_tmp:
        assert not __import__("os").path.exists(p)


# ---------------------------------------------------------------------------
# _copy_to_clipboard — branch coverage
# ---------------------------------------------------------------------------


def test_copy_to_clipboard_linux_xclip(monkeypatch):
    """Uses xclip on Linux when available."""
    monkeypatch.setattr(oauth_mod.sys, "platform", "linux")
    with patch("pydatalake.dbx._oauth.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        oauth_mod._copy_to_clipboard("https://example.com")
    assert mock_run.called
    cmd = mock_run.call_args[0][0]
    assert "xclip" in cmd or "xsel" in cmd


def test_copy_to_clipboard_linux_xclip_missing_falls_through(monkeypatch):
    """Silently continues when xclip and xsel are both missing."""
    monkeypatch.setattr(oauth_mod.sys, "platform", "linux")
    with patch(
        "pydatalake.dbx._oauth.subprocess.run",
        side_effect=FileNotFoundError("not found"),
    ):
        oauth_mod._copy_to_clipboard("https://example.com")  # must not raise


# ---------------------------------------------------------------------------
# _ensure_callback_server — server start path
# ---------------------------------------------------------------------------


def test_ensure_callback_server_starts_once():
    """Server is created only once even when called multiple times."""
    original_server = oauth_mod._server
    try:
        oauth_mod._server = None
        with patch("pydatalake.dbx._oauth.HTTPServer") as mock_http:
            mock_http.return_value = MagicMock()
            oauth_mod._ensure_callback_server()
            oauth_mod._ensure_callback_server()  # second call is a no-op
        assert mock_http.call_count == 1
    finally:
        oauth_mod._server = original_server


def test_ensure_callback_server_handles_port_in_use():
    """OSError on bind is swallowed and server stays None."""
    original_server = oauth_mod._server
    try:
        oauth_mod._server = None
        with patch("pydatalake.dbx._oauth.HTTPServer", side_effect=OSError("in use")):
            oauth_mod._ensure_callback_server()
        assert oauth_mod._server is None
    finally:
        oauth_mod._server = original_server


def test_write_cli_token_cache_top_level_not_a_dict(tmp_path):
    """A cache file whose JSON is not an object is replaced, not crashed on."""
    cache_path = tmp_path / "token-cache.json"
    cache_path.write_text("[]")
    token = _make_sdk_token(access_token="fresh")

    with patch.object(oauth_mod, "_CLI_TOKEN_CACHE_PATH", cache_path):
        oauth_mod._write_cli_token_cache("https://myorg.databricks.com", token)

    data = json.loads(cache_path.read_text())
    assert data["tokens"]["https://myorg.databricks.com"]["access_token"] == "fresh"
