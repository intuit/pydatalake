"""Tests for to_gsheet."""

import json
from datetime import date, datetime
from unittest.mock import patch

import pandas as pd
import pytest

from pydatalake.gsheet._write import _frame_to_values, to_gsheet


def test_frame_to_values_basic():
    df = pd.DataFrame({"a": [1, 2], "b": ["x", "y"]})
    values = _frame_to_values(df)
    assert values == [["a", "b"], [1, "x"], [2, "y"]]


def test_frame_to_values_handles_nan_and_none():
    df = pd.DataFrame({"a": [1, None], "b": [float("nan"), "y"]})
    values = _frame_to_values(df)
    assert values[1] == [1, ""]
    assert values[2] == ["", "y"]


def test_frame_to_values_serializes_datetimes():
    df = pd.DataFrame(
        {
            "d": [date(2026, 4, 30)],
            "t": [datetime(2026, 4, 30, 12, 0, 0)],
        }
    )
    values = _frame_to_values(df)
    assert values[1][0] == "2026-04-30"
    assert values[1][1].startswith("2026-04-30T12:00:00")


def test_frame_to_values_preserves_bools():
    df = pd.DataFrame({"a": [True, False]})
    values = _frame_to_values(df)
    assert values[1] == [True]
    assert values[2] == [False]


def test_frame_to_values_serializes_pandas_numpy_scalars():
    df = pd.DataFrame(
        {
            "int32": pd.Series([1], dtype="int32"),
            "float32": pd.Series([1.5], dtype="float32"),
            "missing": [pd.NA],
            "timestamp": [pd.Timestamp("2026-05-04 12:00:00")],
        }
    )

    values = _frame_to_values(df)

    assert values[1] == [1, 1.5, "", "2026-05-04T12:00:00"]
    json.dumps({"values": values})


@pytest.fixture
def token_dict_local():
    return {
        "token": "ya29.access",
        "refresh_token": "1//refresh",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "client.apps.googleusercontent.com",
        "client_secret": "secret",
        "scopes": [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive.file",
        ],
    }


def _create_response(sid="NEW_ID"):
    return {"spreadsheetId": sid}


def test_to_gsheet_creates_and_writes(token_dict_local):
    df = pd.DataFrame({"a": [1, 2]})
    calls = []

    def fake_request(method, url, tok, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        if "spreadsheets" in url and method == "POST" and "values" not in url:
            return _create_response("SID123")
        return {}

    with patch("pydatalake.gsheet._write.request", side_effect=fake_request):
        url = to_gsheet(df, title="my report", token=token_dict_local)

    assert url == "https://docs.google.com/spreadsheets/d/SID123"
    create_call = calls[0]
    assert create_call["method"] == "POST"
    assert create_call["json_body"]["properties"]["title"] == "my report"
    assert create_call["json_body"]["sheets"][0]["properties"]["title"] == "Sheet1"

    values_call = calls[1]
    assert values_call["method"] == "PUT"
    assert "values/Sheet1%21A1" in values_call["url"]
    assert values_call["query"] == {"valueInputOption": "RAW"}
    assert values_call["json_body"]["values"][0] == ["a"]


def test_to_gsheet_custom_tab(token_dict_local):
    df = pd.DataFrame({"a": [1]})
    calls = []

    def fake_request(method, url, tok, **kwargs):
        calls.append((method, url))
        if method == "POST" and "values" not in url:
            return _create_response()
        return {}

    with patch("pydatalake.gsheet._write.request", side_effect=fake_request):
        to_gsheet(df, title="t", tab="Data", token=token_dict_local)
    assert any("values/Data%21A1" in url for _, url in calls)


def test_to_gsheet_moves_to_folder(token_dict_local):
    df = pd.DataFrame({"a": [1]})
    calls = []

    def fake_request(method, url, tok, **kwargs):
        calls.append({"method": method, "url": url, "query": kwargs.get("query")})
        if method == "POST" and "spreadsheets" in url and "values" not in url:
            return _create_response("SID")
        return {}

    with patch("pydatalake.gsheet._write.request", side_effect=fake_request):
        to_gsheet(df, title="t", folder_id="FOLDER", token=token_dict_local)

    move = [c for c in calls if c["method"] == "PATCH"]
    assert len(move) == 1
    assert "drive/v3/files/SID" in move[0]["url"]
    assert move[0]["query"] == {"addParents": "FOLDER", "removeParents": "root"}


def test_to_gsheet_share_with(token_dict_local):
    df = pd.DataFrame({"a": [1]})
    calls = []

    def fake_request(method, url, tok, **kwargs):
        calls.append({"method": method, "url": url, "json_body": kwargs.get("json_body")})
        if method == "POST" and "spreadsheets" in url and "values" not in url:
            return _create_response("SID")
        return {}

    with patch("pydatalake.gsheet._write.request", side_effect=fake_request):
        to_gsheet(df, title="t", share_with=["a@x.com", "b@x.com"], token=token_dict_local)

    perms = [c for c in calls if c["method"] == "POST" and "permissions" in c["url"]]
    assert len(perms) == 2
    assert {p["json_body"]["emailAddress"] for p in perms} == {"a@x.com", "b@x.com"}
    for p in perms:
        assert p["json_body"]["role"] == "writer"
        assert p["json_body"]["type"] == "user"


def test_to_gsheet_tab_with_space_is_a1_quoted_and_url_encoded(token_dict_local):
    df = pd.DataFrame({"a": [1]})
    calls = []

    def fake_request(method, url, tok, **kwargs):
        calls.append((method, url))
        if method == "POST" and "values" not in url and "permissions" not in url:
            return _create_response("SID")
        return {}

    with patch("pydatalake.gsheet._write.request", side_effect=fake_request):
        to_gsheet(df, title="t", tab="My Tab", token=token_dict_local)

    put_urls = [u for m, u in calls if m == "PUT"]
    assert len(put_urls) == 1
    # 'My Tab'!A1  →  %27My%20Tab%27%21A1
    assert "values/%27My%20Tab%27%21A1" in put_urls[0]


def test_to_gsheet_tab_with_apostrophe_doubles_quote(token_dict_local):
    df = pd.DataFrame({"a": [1]})
    calls = []

    def fake_request(method, url, tok, **kwargs):
        calls.append((method, url))
        if method == "POST" and "values" not in url and "permissions" not in url:
            return _create_response("SID")
        return {}

    with patch("pydatalake.gsheet._write.request", side_effect=fake_request):
        to_gsheet(df, title="t", tab="O'Brien", token=token_dict_local)

    put_urls = [u for m, u in calls if m == "PUT"]
    # 'O''Brien'!A1  →  %27O%27%27Brien%27%21A1
    assert "values/%27O%27%27Brien%27%21A1" in put_urls[0]
