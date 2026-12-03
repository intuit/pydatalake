"""Shared fixtures for gsheet tests."""

import json
from pathlib import Path

import pytest

VALID_TOKEN = {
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


@pytest.fixture
def token_dict() -> dict:
    return dict(VALID_TOKEN)


@pytest.fixture
def token_file(tmp_path: Path, token_dict: dict) -> Path:
    p = tmp_path / "token.json"
    p.write_text(json.dumps(token_dict))
    return p
