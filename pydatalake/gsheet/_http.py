"""Minimal authenticated HTTP layer for Google APIs.

Wraps ``urllib.request`` with: bearer-token auth, JSON body encoding,
401-refresh-and-retry, and 429/5xx single-retry with backoff. The two retry
paths are independent: a 401 refresh and a 5xx/429 backoff retry may each
occur once within the same request. Errors are mapped to ``GoogleAuthError``
(auth/permission) or ``GoogleSheetError`` (everything else).
"""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pydatalake.exceptions import GoogleAuthError, GoogleSheetError
from pydatalake.gsheet._auth import Token, refresh_token

_TIMEOUT_S = 60
_RETRY_SLEEP_S = 1.0


def request(
    method: str,
    url: str,
    tok: Token,
    *,
    json_body: dict | list | None = None,
    query: dict | None = None,
    parse_json: bool = True,
    extra_headers: dict | None = None,
) -> Any:
    """Perform an authenticated HTTP request against a Google API.

    Parameters
    ----------
    method : str
        HTTP method (``GET``, ``POST``, ``PUT``, ``PATCH``, ``DELETE``).
    url : str
        Full URL.
    tok : Token
        Bearer token; refreshed in place on 401.
    json_body : dict, list, or None
        If set, JSON-encoded as the request body.
    query : dict or None
        Query string parameters.
    parse_json : bool, default True
        If True, parse the response body as JSON and return the result.
        If False, return raw bytes (used for CSV export).
    extra_headers : dict or None
        Additional headers (e.g. for non-default Content-Type).

    Returns
    -------
    dict, list, or bytes
        Parsed JSON when ``parse_json=True``; raw bytes otherwise.
    """
    if query:
        url = f"{url}?{urlencode(query)}"

    body_bytes = None
    headers: dict[str, str] = {"Accept": "application/json"}
    if json_body is not None:
        body_bytes = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    if extra_headers:
        headers.update(extra_headers)

    return _send(method, url, tok, body_bytes, headers, parse_json)


def _send(
    method: str,
    url: str,
    tok: Token,
    body_bytes: bytes | None,
    headers: dict[str, str],
    parse_json: bool,
    auth_retry: bool = False,
    transient_retry: bool = False,
) -> Any:
    req = Request(url, data=body_bytes, method=method)
    for k, v in headers.items():
        req.add_header(k, v)
    req.add_header("Authorization", f"Bearer {tok.token}")

    try:
        with urlopen(req, timeout=_TIMEOUT_S) as resp:
            data = resp.read()
    except HTTPError as e:
        return _handle_http_error(
            e, method, url, tok, body_bytes, headers, parse_json, auth_retry, transient_retry
        )
    except URLError as e:
        raise GoogleSheetError(f"Network error calling {url}: {e}") from e

    if not parse_json:
        return data
    if not data:
        return None
    return json.loads(data.decode())


def _handle_http_error(
    e: HTTPError,
    method: str,
    url: str,
    tok: Token,
    body_bytes: bytes | None,
    headers: dict[str, str],
    parse_json: bool,
    auth_retry: bool,
    transient_retry: bool,
) -> Any:
    code = e.code
    err_body = _safe_read_error(e)

    if code == 401 and not auth_retry:
        refresh_token(tok)
        return _send(
            method,
            url,
            tok,
            body_bytes,
            headers,
            parse_json,
            auth_retry=True,
            transient_retry=transient_retry,
        )
    if code in (401, 403):
        raise GoogleAuthError(
            f"{code} from {url}: {err_body}. "
            "Re-authenticate to refresh the Google OAuth token if credentials have "
            "expired or scopes are insufficient."
        )
    if code == 404:
        raise GoogleSheetError(f"Resource not found at {url}: {err_body}")
    if code == 429 or 500 <= code < 600:
        if not transient_retry:
            time.sleep(_RETRY_SLEEP_S)
            return _send(
                method,
                url,
                tok,
                body_bytes,
                headers,
                parse_json,
                auth_retry=auth_retry,
                transient_retry=True,
            )
        raise GoogleSheetError(f"{code} from {url} after retry: {err_body}")
    raise GoogleSheetError(f"{code} from {url}: {err_body}")


def _safe_read_error(e: HTTPError) -> str:
    try:
        return e.read().decode()  # type: ignore[union-attr]
    except Exception:
        return str(e)
