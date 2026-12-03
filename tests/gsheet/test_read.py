"""Tests for read_gsheet."""

from unittest.mock import patch

import pytest

from pydatalake.exceptions import GoogleSheetError
from pydatalake.gsheet._auth import load_token
from pydatalake.gsheet._read import _normalize_sheet_id, _resolve_tab_title, read_gsheet

_METADATA_DEFAULT = {
    "sheets": [
        {"properties": {"title": "Sheet1", "sheetId": 0}},
        {"properties": {"title": "Data", "sheetId": 99}},
    ]
}
_VALUES = {"values": [["a", "b"], ["1", "x"], ["2", "y"]]}
_VALUES_NO_HEADER = {"values": [["1", "x"], ["2", "y"]]}


def test_normalize_sheet_id_accepts_raw_id():
    assert _normalize_sheet_id("1ExampleSheetId0000000000000000000000000000") == (
        "1ExampleSheetId0000000000000000000000000000"
    )


def test_normalize_sheet_id_extracts_from_url():
    assert (
        _normalize_sheet_id(
            "https://docs.google.com/spreadsheets/d/1ExampleSheetId0000000000000000000000000000/edit"
        )
        == "1ExampleSheetId0000000000000000000000000000"
    )


def test_normalize_sheet_id_extracts_from_url_with_query_and_fragment():
    assert (
        _normalize_sheet_id(
            "https://docs.google.com/spreadsheets/d/abcDEF_123-xyz/edit?usp=sharing#gid=987"
        )
        == "abcDEF_123-xyz"
    )


def test_normalize_sheet_id_rejects_empty_value():
    with pytest.raises(GoogleSheetError, match="cannot be empty"):
        _normalize_sheet_id("  ")


def test_normalize_sheet_id_rejects_non_google_host():
    with pytest.raises(GoogleSheetError, match="Unsupported spreadsheet URL host"):
        _normalize_sheet_id("https://example.com/spreadsheets/d/abc123/edit")


def test_normalize_sheet_id_rejects_malformed_google_sheet_url():
    with pytest.raises(GoogleSheetError, match="Malformed Google Sheets URL"):
        _normalize_sheet_id("https://docs.google.com/spreadsheets/u/0/")


def test_normalize_sheet_id_rejects_non_id_text():
    with pytest.raises(GoogleSheetError, match="Invalid spreadsheet identifier"):
        _normalize_sheet_id("not a sheet id")


def test_resolve_tab_title_default_returns_first_tab(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._read.request", return_value=_METADATA_DEFAULT):
        assert _resolve_tab_title("sid", None, tok) == "Sheet1"


def test_resolve_tab_title_passes_through_str(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._read.request", return_value=_METADATA_DEFAULT):
        assert _resolve_tab_title("sid", "Data", tok) == "Data"


def test_resolve_tab_title_looks_up_gid(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._read.request", return_value=_METADATA_DEFAULT):
        assert _resolve_tab_title("sid", 99, tok) == "Data"


def test_resolve_tab_title_unknown_str_raises(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._read.request", return_value=_METADATA_DEFAULT):
        with pytest.raises(GoogleSheetError, match="Tab 'Missing' not found"):
            _resolve_tab_title("sid", "Missing", tok)


def test_resolve_tab_title_unknown_gid_raises(token_dict):
    tok = load_token(token_dict)
    with patch("pydatalake.gsheet._read.request", return_value=_METADATA_DEFAULT):
        with pytest.raises(GoogleSheetError, match="gid=42 not found"):
            _resolve_tab_title("sid", 42, tok)


def test_read_gsheet_default_first_tab(token_dict):
    captured = {}

    def fake_request(method, url, tok, **kwargs):
        captured.setdefault("urls", []).append(url)
        if "/values/" in url:
            return _VALUES
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        df = read_gsheet("SID", token=token_dict)
    assert list(df.columns) == ["a", "b"]
    assert df.shape == (2, 2)
    assert any("/values/Sheet1" in u for u in captured["urls"])


def test_read_gsheet_accepts_full_sheet_url(token_dict):
    captured = {}

    def fake_request(method, url, tok, **kwargs):
        captured.setdefault("urls", []).append(url)
        if "/values/" in url:
            return _VALUES
        return _METADATA_DEFAULT

    full_url = "https://docs.google.com/spreadsheets/d/SID123/edit?usp=sharing#gid=0"
    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        df = read_gsheet(full_url, token=token_dict)
    assert df.shape == (2, 2)
    assert any("/spreadsheets/SID123" in u for u in captured["urls"])


def test_read_gsheet_with_int_gid(token_dict):
    def fake_request(method, url, tok, **kwargs):
        if "/values/" in url:
            assert "/values/Data" in url
            return _VALUES
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        df = read_gsheet("SID", tab=99, token=token_dict)
    assert df.shape == (2, 2)


def test_read_gsheet_header_false(token_dict):
    def fake_request(method, url, tok, **kwargs):
        if "/values/" in url:
            return _VALUES_NO_HEADER
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        df = read_gsheet("SID", header=False, token=token_dict)
    assert df.shape == (2, 2)
    assert list(df.columns) == ["f0", "f1"]


def test_read_gsheet_resolves_tab_name(token_dict):
    def fake_request(method, url, tok, **kwargs):
        if "/values/" in url:
            assert "/values/Data" in url
            return _VALUES
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        df = read_gsheet("SID", tab="Data", token=token_dict)
    assert df.shape == (2, 2)


def test_read_gsheet_empty_sheet(token_dict):
    def fake_request(method, url, tok, **kwargs):
        if "/values/" in url:
            return {}
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        df = read_gsheet("SID", token=token_dict)
    assert df.shape == (0, 0)


def test_read_gsheet_pads_ragged_rows(token_dict):
    def fake_request(method, url, tok, **kwargs):
        if "/values/" in url:
            return {"values": [["a", "b", "c"], ["1", "x"]]}
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        df = read_gsheet("SID", token=token_dict)
    assert df.shape == (1, 3)
    assert df.iloc[0]["c"] == ""


def test_read_gsheet_row_wider_than_header_raises(token_dict):
    def fake_request(method, url, tok, **kwargs):
        if "/values/" in url:
            return {"values": [["a", "b"], ["1", "x", "extra"]]}
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        with pytest.raises(GoogleSheetError, match="Row 2 has 3 cells but header has 2"):
            read_gsheet("SID", token=token_dict)


def test_read_gsheet_row_wider_than_header_recoverable_with_header_false(token_dict):
    def fake_request(method, url, tok, **kwargs):
        if "/values/" in url:
            return {"values": [["a", "b"], ["1", "x", "extra"]]}
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        df = read_gsheet("SID", header=False, token=token_dict)
    assert df.shape == (2, 3)


def test_read_gsheet_duplicate_header_raises(token_dict):
    def fake_request(method, url, tok, **kwargs):
        if "/values/" in url:
            return {"values": [["a", "b", "a"], ["1", "x", "y"]]}
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        with pytest.raises(GoogleSheetError, match="duplicate column name"):
            read_gsheet("SID", token=token_dict)


def test_read_gsheet_url_encodes_tab_with_space(token_dict):
    metadata = {"sheets": [{"properties": {"title": "My Tab", "sheetId": 0}}]}
    captured = {}

    def fake_request(method, url, tok, **kwargs):
        captured.setdefault("urls", []).append(url)
        if "/values/" in url:
            return {"values": [["a"], ["1"]]}
        return metadata

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        read_gsheet("SID", tab="My Tab", token=token_dict)
    values_urls = [u for u in captured["urls"] if "/values/" in u]
    assert len(values_urls) == 1
    assert "/values/My%20Tab" in values_urls[0]


def test_read_gsheet_empty_header_cell_raises(token_dict):
    def fake_request(method, url, tok, **kwargs):
        if "/values/" in url:
            return {"values": [["a", "", "b"], ["1", "x", "y"]]}
        return _METADATA_DEFAULT

    with patch("pydatalake.gsheet._read.request", side_effect=fake_request):
        with pytest.raises(GoogleSheetError, match="empty column name"):
            read_gsheet("SID", token=token_dict)
