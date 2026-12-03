"""In-context Databricks OAuth PKCE flow for non-interactive shells.

When running inside an AI agent or IDE (no TTY), this module provides
a browser-based OAuth flow that prints a clickable URL rather than
requiring the user to switch to a terminal.

The flow:
1. Starts a local HTTP callback server on port 8020 (daemon thread).
2. Initiates a Databricks OAuth PKCE consent via ``databricks-sdk``.
3. Prints a clickable markdown link + raw URL to stdout.
4. Blocks until the browser redirects back (or timeout expires).
5. Exchanges the code for a token and writes it to
   ``~/.databricks/token-cache.json`` (same file the Databricks CLI uses).
"""

from __future__ import annotations

import json
import logging
import os
import queue
import stat
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from datetime import UTC
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl

from pydatalake._lazy import lazy_import
from pydatalake.dbx._config import get as get_config
from pydatalake.exceptions import AuthenticationError

if TYPE_CHECKING:
    from databricks.sdk.oauth import Token

_logger = logging.getLogger(__name__)

# Deferred import — databricks-sdk is an optional [local] dependency.
OAuthClient = lazy_import("databricks.sdk.oauth", "OAuthClient")

_OAUTH_PORT = int(os.environ.get("PYDATALAKE_OAUTH_PORT", "8020"))
_CLIENT_ID = "databricks-cli"
_AUTH_TIMEOUT_SECONDS = 90  # 1.5 minutes
_CLI_TOKEN_CACHE_PATH = Path.home() / ".databricks" / "token-cache.json"


# Re-exported from the dependency-free ``_host`` module so existing importers
# (``token_expiry``, ``_auth``) keep a stable path without dragging this heavier
# OAuth module onto the query hot path.
from pydatalake.dbx._host import _token_cache_host_key  # noqa: E402,F401


def _write_cli_token_cache(host: str, token: Token) -> None:
    """Persist *token* to ``~/.databricks/token-cache.json``.

    Uses the same format as the Databricks CLI so the SDK and CLI tools
    pick up the token automatically on future invocations.  All errors are
    swallowed — the in-memory cache remains the fallback.

    Parameters
    ----------
    host : str
        Databricks workspace URL (e.g. ``"https://myorg.cloud.databricks.com"``).
    token : databricks.sdk.oauth.Token
        Token object returned by ``SessionCredentials.token()``.
    """
    try:
        host_key = _token_cache_host_key(host)

        try:
            data: dict = json.loads(_CLI_TOKEN_CACHE_PATH.read_text(encoding="utf-8"))
            if not isinstance(data.get("tokens"), dict):
                raise ValueError("unexpected structure")
        except (FileNotFoundError, json.JSONDecodeError, ValueError):
            data = {"version": 1, "tokens": {}}

        entry: dict = {
            "access_token": getattr(token, "access_token", None) or "",
            "token_type": getattr(token, "token_type", "Bearer") or "Bearer",
        }
        refresh = getattr(token, "refresh_token", None)
        if refresh:
            entry["refresh_token"] = refresh
        expiry = getattr(token, "expiry", None)
        if expiry is not None:
            # Ensure timezone info is present — the Databricks CLI rejects naive datetimes.
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=UTC)
            entry["expiry"] = expiry.isoformat()
            try:
                entry["expires_in"] = max(0, int(expiry.timestamp() - time.time()))
            except (OSError, OverflowError):
                entry["expires_in"] = 3600

        data["tokens"][host_key] = entry

        # Atomic write via tempfile + os.replace, chmod 0o600.
        _CLI_TOKEN_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=_CLI_TOKEN_CACHE_PATH.parent,
                delete=False,
                suffix=".tmp",
            ) as tmp:
                json.dump(data, tmp, indent=2)
                tmp_path = tmp.name
            os.chmod(tmp_path, stat.S_IRUSR | stat.S_IWUSR)  # 0o600
            os.replace(tmp_path, _CLI_TOKEN_CACHE_PATH)
        except Exception:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise
        _logger.info("Databricks token written to %s", _CLI_TOKEN_CACHE_PATH)
    except Exception as exc:
        _logger.warning("Could not write Databricks CLI token cache: %s", exc)


# --- Callback server -------------------------------------------------------

_callback_queue: queue.Queue[dict[str, str]] = queue.Queue()
# Serializes concurrent auth flows — only one interactive browser auth at a time.
_auth_lock = threading.Lock()


def _reset_callback_queue() -> None:
    """Replace the module-level callback queue with a fresh one.

    Called at the start of each auth flow so stale callbacks from a previous
    timed-out attempt (e.g. a lingering browser tab re-sending the redirect)
    cannot be consumed by the new flow.
    """
    global _callback_queue
    _callback_queue = queue.Queue()


_server: HTTPServer | None = None
_server_lock = threading.Lock()


class _CallbackHandler(BaseHTTPRequestHandler):
    """HTTP handler that captures the OAuth redirect query parameters."""

    def do_GET(self) -> None:  # noqa: N802
        parts = self.path.split("?", 1)
        if len(parts) != 2:
            self.send_error(400, "Missing query parameters")
            return

        query = dict(parse_qsl(parts[1]))
        _callback_queue.put(query)

        if "error" in query:
            self.send_response(400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                f"<html><body><p>OAuth error: {query['error']}</p></body></html>".encode()
            )
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            b"<html><body style='font-family:Arial,sans-serif;text-align:center;padding-top:60px'>"
            b"<h2>Authentication complete.</h2>"
            b"<p>You can close this tab and return to your editor.</p>"
            b"</body></html>"
        )

    def log_message(self, fmt: str, *args: object) -> None:
        _logger.debug("OAuth callback: " + fmt, *args)


def _copy_to_clipboard(text: str) -> bool:
    """Attempt to copy *text* to the system clipboard.

    Returns
    -------
    bool
        ``True`` if the URL was successfully copied, ``False`` otherwise.
    """
    try:
        if sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=text.encode(), check=True, timeout=2)
            return True
        elif sys.platform.startswith("linux"):
            for cmd in (["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
                try:
                    subprocess.run(cmd, input=text.encode(), check=True, timeout=2)
                    return True
                except (FileNotFoundError, subprocess.CalledProcessError):
                    continue
    except Exception:  # noqa: BLE001, S110
        pass  # clipboard is best-effort; never block auth
    return False


def _ensure_callback_server() -> None:
    global _server
    with _server_lock:
        if _server is not None:
            return
        try:
            _server = HTTPServer(("localhost", _OAUTH_PORT), _CallbackHandler)
        except OSError as exc:
            _logger.warning(
                "Could not start OAuth callback server on port %d: %s", _OAUTH_PORT, exc
            )
            return
        t = threading.Thread(
            target=lambda: _server.serve_forever(0.5),
            name="pydatalake-oauth-callback",
            daemon=True,
        )
        t.start()
    _logger.debug("OAuth callback server listening on http://localhost:%d", _OAUTH_PORT)


# --- Main flow -------------------------------------------------------------


def initiate_browser_auth(host: str | None = None) -> str:
    """Run the Databricks OAuth PKCE flow and return an access token.

    Starts a local callback server, generates an OAuth consent URL, and
    prints a clickable link to stdout. Blocks until the browser redirects
    back or the timeout expires.

    Parameters
    ----------
    host : str or None
        Databricks workspace URL. If ``None``, reads from ``~/.pydatalake.toml``.

    Returns
    -------
    str
        A valid Databricks access token.

    Raises
    ------
    AuthenticationError
        If the host is not configured, auth times out, or the OAuth flow fails.
    """
    with _auth_lock:
        resolved_host = host or get_config("host")
        if not resolved_host:
            raise AuthenticationError(
                "Databricks host is not configured. Run 'pydatalake login' in a terminal first."
            )

        redirect_url = f"http://localhost:{_OAUTH_PORT}"

        try:
            oauth_client = OAuthClient.from_host(
                host=resolved_host,
                client_id=_CLIENT_ID,
                redirect_url=redirect_url,
                scopes=["all-apis", "offline_access"],
            )
            consent = oauth_client.initiate_consent()
        except Exception as exc:
            raise AuthenticationError(
                f"Failed to initiate Databricks OAuth: {exc}\n"
                "Run 'pydatalake login' in a terminal to authenticate manually."
            ) from exc

        auth_url = consent.authorization_url

        _ensure_callback_server()
        if _server is None:
            raise AuthenticationError(
                f"Could not start OAuth callback server on port {_OAUTH_PORT}. "
                f"Free the port and retry: lsof -ti :{_OAUTH_PORT} | xargs kill -9"
            )

        # Replace the queue so stale callbacks from a previous timed-out
        # attempt (e.g. a lingering browser tab) cannot be consumed here.
        _reset_callback_queue()

        copied = _copy_to_clipboard(auth_url)
        opened = webbrowser.open(auth_url)

        if opened:
            status = "Opening browser for authentication..."
        elif copied:
            status = "Could not open browser — URL copied to clipboard, paste it manually."
        else:
            status = "Could not open browser or copy URL — paste the link below manually."

        _logger.info("Authentication required. [Authenticate with Databricks](%s)", auth_url)
        print(
            f"\n{status}\n\n" f"  [Authenticate with Databricks]({auth_url})\n\n" f"  {auth_url}\n",
            flush=True,
        )

        _logger.info("Waiting for OAuth callback (timeout: %ds)...", _AUTH_TIMEOUT_SECONDS)
        try:
            query = _callback_queue.get(timeout=_AUTH_TIMEOUT_SECONDS)
        except queue.Empty as exc:
            raise AuthenticationError(
                f"Databricks authentication timed out after {_AUTH_TIMEOUT_SECONDS}s. "
                "Complete the login in the browser window, then retry."
            ) from exc

        if "error" in query:
            description = query.get("error_description") or query["error"]
            raise AuthenticationError(
                f"Databricks OAuth failed: {description}\n"
                "If you denied access, re-run and approve the authorization request."
            )

        try:
            creds = consent.exchange_callback_parameters(query)
        except Exception as exc:
            raise AuthenticationError(f"OAuth token exchange failed: {exc}") from exc

        token = creds.token()
        access_token = token.access_token

    # File I/O outside the lock — token exchange is complete.
    _write_cli_token_cache(resolved_host, token)
    _logger.info("Databricks OAuth authentication successful.")
    return access_token
