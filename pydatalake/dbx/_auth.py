"""Shared helper for detecting Databricks authentication errors."""

from __future__ import annotations

import logging
from typing import Literal

from pydatalake._internal.connection_status import (
    DATABRICKS,
    ConnectionStatus,
    save_status,
)
from pydatalake._lazy import lazy_import
from pydatalake.dbx._config import get as _config_get
from pydatalake.dbx._host import _token_cache_host_key
from pydatalake.exceptions import AuthenticationError

_logger = logging.getLogger(__name__)

# Deferred import — databricks-sdk resolves the OAuth token cache lazily.
dbx_sdk = lazy_import("databricks.sdk")

# "Hard" errors mean the cached refresh token is gone or unusable — a genuine
# re-auth is required, so the connection is persisted as ``failed`` (which the
# offline ``pydatalake status`` panel and the plugin hook then surface).
_DBX_HARD_AUTH_ERROR_PATTERNS = (
    "cannot configure default credentials",
    "default auth:",
)

# "Soft" errors mean only the short-lived *access* token lapsed; the SDK
# silently mints a new one from the ``offline_access`` refresh token on the next
# request. These still fail the *current* query (it has no valid token yet), but
# must NOT persist ``failed`` — doing so leaves a sticky status that nags the
# user to re-authenticate even though the very next query would heal itself
# (see ``pydatalake.cli.query.ping`` which re-stamps ``connected`` on success).
_DBX_SOFT_AUTH_ERROR_PATTERNS = (
    "invalid access token",
    "token expired",
)

# Ambiguous-profile failure: an old ``databricks-sdk`` (< 0.94.0) that does not
# forward ``--profile`` shells out to ``databricks auth token --host <host>``,
# and the CLI cannot disambiguate when two ``~/.databrickscfg`` profiles share
# that host. Re-authenticating won't fix it, so this needs its own message
# instead of the generic ``_USER_MESSAGE``. Matched before the hard patterns
# (which also match the surrounding ``default auth:`` text).
_DBX_AMBIGUOUS_PROFILE_MARKER = "use --profile to specify which profile"

# Error-text fragments meaning the network failed, not the credentials.
_NETWORK_ERROR_MARKERS = (
    "no such host",
    "dial tcp",
    "connection refused",
    "connection reset",
    "network is unreachable",
    "i/o timeout",
    "timed out",
    "context deadline exceeded",
)

_USER_MESSAGE = (
    "Databricks credentials have expired or are not configured.\n"
    "\n"
    "Run this to re-authenticate (works in editors and agents — no terminal needed):\n"
    "\n"
    "  pydatalake auth --connection databricks\n"
    "\n"
    "The auth URL will be copied to your clipboard. Open a browser and paste it.\n"
    "\n"
    "For first-time setup, run in a terminal instead:\n"
    "  pydatalake login --connection databricks\n"
    "\n"
    "If the issue persists, clear stale OAuth state:\n"
    "  lsof -ti :8020 | xargs kill -9 2>/dev/null\n"
    "  rm -f ~/.databricks/token-cache.json\n"
    "Then re-run 'pydatalake login' in a new terminal."
)


def resolve_dbx_token(host: str, profile: str | None = None) -> str | None:
    """Resolve a Databricks access token from the ``databricks-sdk`` Config.

    Builds a ``WorkspaceClient`` for *host*/*profile* and forces credential
    resolution. Under the ``databricks-cli`` auth strategy the SDK reads its
    local token cache and — when the short-lived access token has lapsed —
    silently mints a fresh one from the long-lived ``offline_access`` refresh
    token, opening **no** browser.

    This is the shared token-resolution core used by both the non-raising
    :func:`refresh_databricks_silently` probe and
    :meth:`DatabricksSQLBackend._get_access_token
    <pydatalake.backends.dbxsql.DatabricksSQLBackend._get_access_token>`; it
    neither swallows nor persists — callers own error and status policy.

    Parameters
    ----------
    host : str
        Databricks workspace URL or bare hostname. Normalized to the scheme-
        qualified form used to key the token cache via
        :func:`~pydatalake.dbx._oauth._token_cache_host_key`.
    profile : str or None, optional
        Databricks CLI profile name for token resolution.

    Returns
    -------
    str or None
        The bearer access token, or ``None`` if the SDK yields no usable token.
    """
    cfg = dbx_sdk.WorkspaceClient(host=_token_cache_host_key(host), profile=profile).config
    if cfg.token:
        return cfg.token
    headers = cfg.authenticate()
    if callable(headers):
        headers = headers()
    auth_header = headers.get("Authorization", "") if isinstance(headers, dict) else ""
    return auth_header[len("Bearer ") :] if auth_header.startswith("Bearer ") else None


def refresh_databricks_silently(host: str, profile: str | None = None) -> bool:
    """Report whether a valid Databricks token is obtainable with no browser.

    A pure probe over :func:`resolve_dbx_token`: it never raises and has no
    side effects (no status persistence, no printing), so callers own the UX.

    Parameters
    ----------
    host : str
        Databricks workspace URL, as stored in ``[databricks].host`` of
        ``~/.pydatalake.toml``. A bare hostname is accepted and normalized.
    profile : str or None, optional
        Databricks CLI profile name for token resolution.

    Returns
    -------
    bool
        ``True`` if a valid (or silently refreshed) token was obtained,
        ``False`` if the refresh token is missing/expired, the SDK is
        unavailable, or resolution fails for any reason.
    """
    try:
        return resolve_dbx_token(host, profile) is not None
    except Exception as exc:  # noqa: BLE001 — probe must never propagate.
        _logger.debug("Silent Databricks refresh failed: %s", exc)
        return False


def _ambiguous_profile_message() -> str:
    """Build the actionable message for the duplicate-host ``.databrickscfg`` case.

    Names the profile pydatalake is configured to use so the user can identify
    the collision, and gives both the direct fix (drop the duplicate profile) and
    the durable one (upgrade the SDK so ``--profile`` is honored regardless).
    """
    # DEFAULT_DBX_PROFILE stays lazy: importing _constants reads teams.toml from
    # disk at module load, which the query hot path must not trigger. _config is
    # already imported at module top (it's on connection_status's import chain).
    from pydatalake._constants import DEFAULT_DBX_PROFILE

    profile = _config_get("profile") or DEFAULT_DBX_PROFILE
    return (
        f"Databricks auth is ambiguous: another profile in ~/.databrickscfg shares the same "
        f"host as pydatalake's profile ('{profile}'), so the Databricks CLI cannot tell them "
        "apart.\n"
        "\n"
        "Fix it either way:\n"
        f"  • Remove or rename the duplicate ~/.databrickscfg profile (keep '{profile}'), or\n"
        "  • Upgrade the Databricks SDK so it always passes the profile:\n"
        "      pip install -U 'databricks-sdk>=0.100.0'"
    )


def hard_auth_error_kind(exc: Exception) -> Literal["ambiguous", "expired"] | None:
    """Classify an auth error a silent refresh cannot fix, else ``None``.

    ``"ambiguous"``: two ``~/.databrickscfg`` profiles share the host.
    ``"expired"``: the refresh token is missing or unusable.
    """
    msg = str(exc).lower()
    if _DBX_AMBIGUOUS_PROFILE_MARKER in msg:
        return "ambiguous"
    if any(pattern in msg for pattern in _DBX_HARD_AUTH_ERROR_PATTERNS):
        return "expired"
    return None


def is_network_error(exc: Exception) -> bool:
    """Return ``True`` if *exc* reports a network failure.

    The SDK wraps these in ``default auth: ...`` too, so check this before
    treating one as expired credentials.
    """
    msg = str(exc).lower()
    return any(marker in msg for marker in _NETWORK_ERROR_MARKERS)


def raise_if_auth_error(exc: Exception) -> None:
    """If *exc* looks like a Databricks authentication/credential error, raise AuthenticationError.

    Persists ``failed`` only for *hard* failures (the refresh token is gone) so a
    *soft* failure — a lapsed access token the SDK refreshes on the next request —
    does not leave a sticky ``failed`` status that nags the user. Both cases still
    raise, since the *current* query has no usable token.

    Parameters
    ----------
    exc : Exception
        The exception to inspect.

    Raises
    ------
    AuthenticationError
        If the exception message matches a known Databricks auth error pattern.
    """
    kind = hard_auth_error_kind(exc)
    if kind is not None:
        save_status(DATABRICKS, ConnectionStatus.failed)
        message = _ambiguous_profile_message() if kind == "ambiguous" else _USER_MESSAGE
        raise AuthenticationError(message) from exc
    msg = str(exc).lower()
    if any(pattern in msg for pattern in _DBX_SOFT_AUTH_ERROR_PATTERNS):
        raise AuthenticationError(_USER_MESSAGE) from exc
