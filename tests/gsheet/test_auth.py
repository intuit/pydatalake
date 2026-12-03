"""Tests for token loading."""

import json
from unittest.mock import MagicMock, patch

import pytest

from pydatalake.exceptions import GoogleAuthError
from pydatalake.gsheet._auth import Token, load_token
from pydatalake.gsheet._auth import refresh_token as do_refresh
from pydatalake.gsheet._auth import require_scopes


def test_load_token_from_dict(token_dict):
    tok = load_token(token_dict)
    assert isinstance(tok, Token)
    assert tok.token == "ya29.access"
    assert tok.refresh_token == "1//refresh"
    assert "spreadsheets" in tok.scopes[0]


def test_load_token_from_path(token_file):
    tok = load_token(token_file)
    assert tok.token == "ya29.access"
    assert tok.source_path == token_file


def test_load_token_from_str_path(token_file):
    tok = load_token(str(token_file))
    assert tok.source_path == token_file


def test_load_token_from_env_var(monkeypatch, token_file):
    monkeypatch.setenv("PDL_GOOGLE_OAUTH_TOKEN", str(token_file))
    tok = load_token(None)
    assert tok.source_path == token_file


def test_load_token_default_path(monkeypatch, token_file):
    monkeypatch.delenv("PDL_GOOGLE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr("pydatalake.gsheet._auth._DEFAULT_TOKEN_PATH", token_file)
    tok = load_token(None)
    assert tok.source_path == token_file


def test_load_token_missing_raises(monkeypatch, tmp_path):
    monkeypatch.delenv("PDL_GOOGLE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr("pydatalake.gsheet._auth._DEFAULT_TOKEN_PATH", tmp_path / "missing.json")
    with pytest.raises(GoogleAuthError, match="No Google OAuth token"):
        load_token(None)


def test_load_token_malformed_json_raises(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    with pytest.raises(GoogleAuthError, match="parse"):
        load_token(bad)


def test_load_token_missing_required_field_raises(tmp_path):
    bad = tmp_path / "incomplete.json"
    bad.write_text(json.dumps({"token": "x"}))
    with pytest.raises(GoogleAuthError, match="missing"):
        load_token(bad)


def test_token_repr_masks_secrets(token_dict):
    tok = load_token(token_dict)
    r = repr(tok)
    assert "ya29.access" not in r
    assert "1//refresh" not in r
    assert "client_secret='secret'" not in r
    # Non-secret fields should still appear:
    assert "client.apps.googleusercontent.com" in r
    assert "spreadsheets" in r


def _fake_response(payload: dict, status: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = json.dumps(payload).encode()
    resp.status = status
    resp.__enter__ = lambda self: self
    resp.__exit__ = lambda self, *a: None
    return resp


def test_refresh_updates_in_memory_token(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._auth.urlopen") as mock_open:
        mock_open.return_value = _fake_response({"access_token": "new_access"})
        do_refresh(tok)
    assert tok.token == "new_access"


def test_refresh_writes_back_to_file(token_file):
    tok = load_token(token_file)
    with patch("pydatalake.gsheet._auth.urlopen") as mock_open:
        mock_open.return_value = _fake_response({"access_token": "new_access"})
        do_refresh(tok)
    on_disk = json.loads(token_file.read_text())
    assert on_disk["token"] == "new_access"
    assert on_disk["refresh_token"] == "1//refresh"  # untouched


def test_refresh_mutates_source_dict(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._auth.urlopen") as mock_open:
        mock_open.return_value = _fake_response({"access_token": "new_access"})
        do_refresh(tok)
    assert token_dict["token"] == "new_access"


def test_refresh_failure_raises(token_dict):
    from urllib.error import HTTPError

    tok = load_token(token_dict)
    err = HTTPError(url="x", code=400, msg="bad", hdrs=None, fp=None)  # type: ignore[arg-type]
    with patch("pydatalake.gsheet._auth.urlopen", side_effect=err):
        with pytest.raises(GoogleAuthError, match="refresh"):
            do_refresh(tok)


def test_require_scopes_passes_when_present(token_dict):
    tok = load_token(token_dict)
    require_scopes(tok, ["https://www.googleapis.com/auth/spreadsheets"])


def test_require_scopes_raises_when_missing(token_dict):
    token_dict["scopes"] = ["https://www.googleapis.com/auth/drive.file"]
    tok = load_token(token_dict)
    with pytest.raises(GoogleAuthError, match="missing required scope"):
        require_scopes(tok, ["https://www.googleapis.com/auth/spreadsheets"])
