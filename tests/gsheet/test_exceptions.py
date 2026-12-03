"""Tests for Google Sheets exception classes."""

import pytest

from pydatalake.exceptions import GoogleAuthError, GoogleSheetError


def test_google_auth_error_is_exception():
    with pytest.raises(GoogleAuthError, match="bad token"):
        raise GoogleAuthError("bad token")


def test_google_sheet_error_is_exception():
    with pytest.raises(GoogleSheetError, match="not found"):
        raise GoogleSheetError("not found")


def test_exceptions_are_distinct():
    assert not issubclass(GoogleAuthError, GoogleSheetError)
    assert not issubclass(GoogleSheetError, GoogleAuthError)
