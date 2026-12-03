"""Read remaining lifetime of cached auth tokens.

Provides best-effort lookups against the Databricks CLI token cache. Every
public function returns ``None`` when the source is missing or malformed —
callers are expected to degrade silently rather than surface errors.

Only **Databricks** exposes a usable lifetime here: its access tokens are
short-lived (~1h) but silently refreshed by the SDK via a long-lived
``offline_access`` refresh token, so the cached expiry is a *refresh countdown*,
not a session deadline — a lapsed access token still works.

**AWS** has no reliable local expiry — the credential process discards the STS
expiration before writing ``~/.aws/credentials`` — so no countdown is shown for
AWS; its connectivity is reflected by the ``connected`` / ``failed`` status
instead.

The one lifetime this module reports (Databricks) never says ``"expired ... ago"``
for a connected backend.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime

from pydatalake._internal.connection_status import authed_at_key
from pydatalake.dbx._config import load_config
from pydatalake.dbx._host import _token_cache_host_key
from pydatalake.dbx._oauth import _CLI_TOKEN_CACHE_PATH


def _parse_iso(value: str) -> datetime | None:
    """Return *value* as an aware ``datetime``, or ``None`` if unparseable."""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def databricks_expiry(host: str) -> datetime | None:
    """Return the access-token expiry for *host* from the Databricks CLI cache.

    This is the short-lived access-token deadline used to drive the Databricks
    refresh countdown surfaced as ``expires_in`` (see :func:`format_expires_in`),
    not a session deadline — the SDK silently refreshes the token past this point.

    Parameters
    ----------
    host : str
        Databricks workspace URL or hostname. Matched case-sensitively against
        the keys in ``~/.databricks/token-cache.json``; ``https://`` is added
        if missing and any trailing ``/`` is stripped.

    Returns
    -------
    datetime | None
        Timezone-aware expiry, or ``None`` if the cache, host entry, or
        ``expiry`` field is missing or malformed.
    """
    host_key = _token_cache_host_key(host)

    try:
        data = json.loads(_CLI_TOKEN_CACHE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None

    entry = (data.get("tokens") or {}).get(host_key)
    if not isinstance(entry, dict):
        return None

    expiry = entry.get("expiry")
    if not isinstance(expiry, str):
        return None
    return _parse_iso(expiry)


def format_expires_in(expiry: datetime | None) -> str | None:
    """Format *expiry* as a bare compact duration for machine-readable output.

    Returns the remaining lifetime without phrasing — e.g. ``"23h"``,
    ``"2h 15m"``, or ``"42m"`` — for the JSON ``expires_in`` field. Returns
    ``None`` when *expiry* is ``None`` or already in the past, so consumers can
    treat an absent ``expires_in`` as "unknown or expired".
    """
    if expiry is None:
        return None
    seconds = (expiry - datetime.now(tz=UTC)).total_seconds()
    if seconds <= 0:
        return None
    return _humanize(math.ceil(seconds))


def _humanize(seconds: int) -> str:
    """Render *seconds* as ``"Xh Ym"``, ``"Ym"``, or ``"<1m"``."""
    if seconds < 60:
        return "<1m"
    minutes, _ = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    return f"{minutes}m"


def authed_at(connection: str) -> datetime | None:
    """Return when *connection* was last authenticated, or ``None``.

    Reads the flat ``connections.<connection>_authed_at`` key from
    ``~/.pydatalake.toml`` — a stamp written only on real auth events (``login`` /
    ``auth``), never on passive query-path checks (see
    :func:`~pydatalake._internal.connection_status.save_status`). Returns ``None``
    when the key is absent or the value is malformed.
    """
    value = load_config().get("connections", {}).get(authed_at_key(connection))
    return _parse_iso(value) if isinstance(value, str) else None


def format_authed_ago(connection: str) -> str | None:
    """Format elapsed time since *connection*'s last auth as ``"Xh ago"``, or ``None``.

    Reports elapsed time since the last real auth event as a plain relative fact
    — deliberately **not** a credential-expiry estimate. Returns e.g. ``"3h ago"``
    / ``"42m ago"``; ``None`` when no stamp is recorded, or (defensively) when the
    stamp is in the future.
    """
    stamp = authed_at(connection)
    if stamp is None:
        return None
    seconds = (datetime.now(tz=UTC) - stamp).total_seconds()
    if seconds < 0:
        return None
    return f"{_humanize(math.ceil(seconds))} ago"
