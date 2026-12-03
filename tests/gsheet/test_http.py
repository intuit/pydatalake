"""Tests for the gsheet HTTP layer."""

import json
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest

from pydatalake.exceptions import GoogleAuthError, GoogleSheetError
from pydatalake.gsheet._auth import load_token
from pydatalake.gsheet._http import request


def _ok(payload, status=200, raw=None):
    resp = MagicMock()
    resp.read.return_value = raw if raw is not None else json.dumps(payload).encode()
    resp.status = status
    resp.__enter__ = lambda self: self
    resp.__exit__ = lambda self, *a: None
    return resp


def _http_err(code: int, body: bytes = b""):
    return HTTPError(url="x", code=code, msg="err", hdrs=None, fp=None)  # type: ignore[arg-type]


def test_request_sends_bearer_header(token_dict):
    tok = load_token(token_dict)
    captured = {}

    def fake_open(req, timeout):
        captured["auth"] = req.get_header("Authorization")
        return _ok({"ok": True})

    with patch("pydatalake.gsheet._http.urlopen", side_effect=fake_open):
        request("GET", "https://example.com", tok)
    assert captured["auth"] == "Bearer ya29.access"


def test_request_returns_parsed_json(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._http.urlopen", return_value=_ok({"k": 1})):
        result = request("GET", "https://example.com", tok)
    assert result == {"k": 1}


def test_request_returns_raw_when_json_false(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._http.urlopen", return_value=_ok(None, raw=b"abc,def")):
        result = request("GET", "https://example.com", tok, parse_json=False)
    assert result == b"abc,def"


def test_request_sends_json_body(token_dict):
    tok = load_token(token_dict)
    captured = {}

    def fake_open(req, timeout):
        captured["body"] = req.data
        captured["ct"] = req.get_header("Content-type")
        return _ok({})

    with patch("pydatalake.gsheet._http.urlopen", side_effect=fake_open):
        request("POST", "https://example.com", tok, json_body={"a": 1})
    assert json.loads(captured["body"]) == {"a": 1}
    assert captured["ct"] == "application/json"


def test_request_401_triggers_refresh_and_retry(token_dict):
    tok = load_token(token_dict)
    calls = []

    def fake_open(req, timeout):
        calls.append(req.get_header("Authorization"))
        if len(calls) == 1:
            raise _http_err(401)
        return _ok({"ok": True})

    with (
        patch("pydatalake.gsheet._http.urlopen", side_effect=fake_open),
        patch(
            "pydatalake.gsheet._http.refresh_token",
            side_effect=lambda t: setattr(t, "token", "refreshed"),
        ),
    ):
        result = request("GET", "https://example.com", tok)
    assert result == {"ok": True}
    assert calls == ["Bearer ya29.access", "Bearer refreshed"]


def test_request_401_after_refresh_raises_auth_error(token_dict):
    tok = load_token(token_dict)
    with (
        patch("pydatalake.gsheet._http.urlopen", side_effect=_http_err(401)),
        patch("pydatalake.gsheet._http.refresh_token"),
    ):
        with pytest.raises(GoogleAuthError):
            request("GET", "https://example.com", tok)


def test_request_403_raises_auth_error(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._http.urlopen", side_effect=_http_err(403)):
        with pytest.raises(GoogleAuthError):
            request("GET", "https://example.com", tok)


def test_request_404_raises_sheet_error(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._http.urlopen", side_effect=_http_err(404)):
        with pytest.raises(GoogleSheetError, match="not found"):
            request("GET", "https://example.com", tok)


def test_request_429_retries_then_raises(token_dict):
    tok = load_token(token_dict)
    with (
        patch("pydatalake.gsheet._http.urlopen", side_effect=_http_err(429)),
        patch("pydatalake.gsheet._http.time.sleep"),
    ):
        with pytest.raises(GoogleSheetError):
            request("GET", "https://example.com", tok)


def test_request_5xx_retries_then_raises(token_dict):
    tok = load_token(token_dict)
    with (
        patch("pydatalake.gsheet._http.urlopen", side_effect=_http_err(503)),
        patch("pydatalake.gsheet._http.time.sleep"),
    ):
        with pytest.raises(GoogleSheetError):
            request("GET", "https://example.com", tok)


def test_request_401_then_5xx_retries_5xx(token_dict):
    """After a successful 401 refresh, a subsequent 5xx must still get its own retry."""
    tok = load_token(token_dict)
    seq = [_http_err(401), _http_err(503), _ok({"ok": True})]
    calls = []

    def fake_open(req, timeout):
        calls.append(req.get_header("Authorization"))
        item = seq.pop(0)
        if isinstance(item, HTTPError):
            raise item
        return item

    with (
        patch("pydatalake.gsheet._http.urlopen", side_effect=fake_open),
        patch(
            "pydatalake.gsheet._http.refresh_token",
            side_effect=lambda t: setattr(t, "token", "refreshed"),
        ),
        patch("pydatalake.gsheet._http.time.sleep"),
    ):
        result = request("GET", "https://example.com", tok)

    assert result == {"ok": True}
    assert len(calls) == 3  # original 401, refreshed 503, refreshed retry success
