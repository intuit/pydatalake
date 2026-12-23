"""Google OAuth token loading and refresh."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pydatalake._constants import home_dir
from pydatalake.exceptions import GoogleAuthError

_DEFAULT_TOKEN_PATH = home_dir() / ".google-drive-mcp" / "oauth_token.json"
_REQUIRED_FIELDS = ("token", "refresh_token", "token_uri", "client_id", "client_secret")

SCOPE_SHEETS = "https://www.googleapis.com/auth/spreadsheets"
SCOPE_DRIVE_FILE = "https://www.googleapis.com/auth/drive.file"


@dataclass
class Token:
    """Resolved Google OAuth token.

    Parameters
    ----------
    token : str
        Current access token.
    refresh_token : str
        Long-lived refresh token.
    token_uri : str
        OAuth token endpoint, e.g. ``https://oauth2.googleapis.com/token``.
    client_id : str
        OAuth client id.
    client_secret : str
        OAuth client secret.
    scopes : list of str
        Granted scopes.
    source_path : pathlib.Path or None
        File the token was loaded from. ``None`` when loaded from a dict.
    source_dict : dict or None
        Original dict reference, mutated in place on refresh when set.
    """

    token: str
    refresh_token: str
    token_uri: str
    client_id: str
    client_secret: str
    scopes: list[str] = field(default_factory=list)
    source_path: Path | None = None
    source_dict: dict | None = None

    def __repr__(self) -> str:
        return (
            f"Token(token='***', refresh_token='***', "
            f"token_uri={self.token_uri!r}, "
            f"client_id={self.client_id!r}, "
            f"client_secret='***', "
            f"scopes={self.scopes!r}, "
            f"source_path={self.source_path!r})"
        )


def load_token(token: str | Path | dict | None) -> Token:
    """Resolve a Google OAuth token from arg, env var, or default path.

    Resolution order: explicit arg → ``PDL_GOOGLE_OAUTH_TOKEN`` env var →
    ``~/.google-drive-mcp/oauth_token.json``.

    Parameters
    ----------
    token : str, Path, dict, or None
        Path to a token JSON file, an already-loaded dict, or ``None`` to
        fall back to env var / default path.

    Returns
    -------
    Token

    Raises
    ------
    GoogleAuthError
        If no token can be located, the file cannot be parsed, or required
        fields are missing.
    """
    if isinstance(token, dict):
        return _from_dict(token, source_dict=token)
    if isinstance(token, (str, Path)):
        return _from_path(Path(token))

    env_path = os.environ.get("PDL_GOOGLE_OAUTH_TOKEN")
    if env_path:
        return _from_path(Path(env_path))

    if _DEFAULT_TOKEN_PATH.exists():
        return _from_path(_DEFAULT_TOKEN_PATH)

    raise GoogleAuthError(
        "No Google OAuth token found. Pass `token=<path-or-dict>`, set "
        "PDL_GOOGLE_OAUTH_TOKEN, or place a token at "
        f"{_DEFAULT_TOKEN_PATH}. "
        "To create one, obtain a Google OAuth token "
        "and run a Google OAuth login."
    )


def _from_path(path: Path) -> Token:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError as exc:
        raise GoogleAuthError(
            f"Token file not found: {path}. " "Create a Google OAuth token file " "."
        ) from exc
    except json.JSONDecodeError as e:
        raise GoogleAuthError(
            f"Failed to parse token file {path}: {e}. " "Re-create the Google OAuth token file."
        ) from e
    if not isinstance(data, dict):
        raise GoogleAuthError(
            f"Token file {path} must contain a JSON object. "
            "Re-create the Google OAuth token file."
        )
    return _from_dict(data, source_path=path)


def _from_dict(
    data: dict,
    *,
    source_path: Path | None = None,
    source_dict: dict | None = None,
) -> Token:
    missing = [f for f in _REQUIRED_FIELDS if f not in data]
    if missing:
        raise GoogleAuthError(
            f"Token is missing required fields: {missing}. "
            "Re-authenticate to mint a fresh Google OAuth token."
        )
    return Token(
        token=data["token"],
        refresh_token=data["refresh_token"],
        token_uri=data["token_uri"],
        client_id=data["client_id"],
        client_secret=data["client_secret"],
        scopes=list(data.get("scopes", [])),
        source_path=source_path,
        source_dict=source_dict,
    )


def refresh_token(tok: Token) -> None:
    """Refresh ``tok.token`` in place using its refresh token.

    On success, mutates ``tok.token``, writes the new value back to
    ``tok.source_path`` if set, and updates ``tok.source_dict`` if set.

    Raises
    ------
    GoogleAuthError
        If the refresh call fails for any reason.
    """
    body = urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": tok.refresh_token,
            "client_id": tok.client_id,
            "client_secret": tok.client_secret,
        }
    ).encode()
    req = Request(
        tok.token_uri,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode())
    except (HTTPError, URLError) as e:
        raise GoogleAuthError(
            f"Token refresh failed: {e}. "
            "If the refresh token has been revoked, re-authenticate with "
            "a Google OAuth login."
        ) from e

    new_access = payload.get("access_token")
    if not new_access:
        raise GoogleAuthError(
            f"Token refresh returned no access_token: {payload}. "
            "Re-authenticate to refresh the token."
        )
    tok.token = new_access

    if tok.source_dict is not None:
        tok.source_dict["token"] = new_access
    if tok.source_path is not None:
        on_disk = json.loads(tok.source_path.read_text())
        on_disk["token"] = new_access
        tok.source_path.write_text(json.dumps(on_disk, indent=2))


def require_scopes(tok: Token, required: list[str]) -> None:
    """Raise ``GoogleAuthError`` unless every scope in ``required`` is present.

    Parameters
    ----------
    tok : Token
        The token to check.
    required : list of str
        Scopes that must be present in ``tok.scopes``.

    Raises
    ------
    GoogleAuthError
        If any required scope is absent.
    """
    missing = [s for s in required if s not in tok.scopes]
    if missing:
        raise GoogleAuthError(
            f"Token is missing required scope(s): {missing}. "
            "Re-authenticate with the missing scopes granted "
            "(any Google OAuth flow that writes this file)."
        )
