"""Backend connection-status primitives (data, no presentation).

The ``ConnectionStatus`` enum, the backend-name constants, and the
``save_status``/``load_statuses`` persistence helpers live here -- depending only
on :mod:`pydatalake.dbx._config` -- so library code (``dbx._auth``, the Athena
and Databricks-SQL backends) can record connection health without importing the
``cli`` layer or ``rich``. The Rich rendering of these statuses lives in
:mod:`pydatalake.cli._internal.connection_status`, which re-exports these names.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from enum import StrEnum

from pydatalake.dbx._config import load_config, save_config, update

_logger = logging.getLogger(__name__)

DATABRICKS = "databricks"
ATHENA = "athena"
BIGQUERY = "bigquery"
ALL_CONNECTIONS = (DATABRICKS, ATHENA, BIGQUERY)

_DISPLAY_NAMES: dict[str, str] = {
    DATABRICKS: "Databricks",
    ATHENA: "AWS",
    BIGQUERY: "BigQuery",
}

_CLI_CONNECTION_NAMES: dict[str, str] = {
    DATABRICKS: "databricks",
    ATHENA: "aws",
    BIGQUERY: "bigquery",
}


class ConnectionStatus(StrEnum):
    """Status of a backend connection."""

    connected = "connected"
    failed = "failed"
    not_configured = "not_configured"


def authed_at_key(connection: str) -> str:
    """Return the ``[connections]`` key that stores *connection*'s last-auth time.

    A flat ``<connection>_authed_at`` key (not a nested sub-table): ``save_config``
    is a two-level TOML writer that can't serialize nested dicts. Shared by the
    writer (:func:`save_status`) and reader
    (:func:`~pydatalake.cli._internal.token_expiry.authed_at`) so the two can't
    drift — a mismatch would make the stamp silently unreadable.
    """
    return f"{connection}_authed_at"


def save_status(connection: str, status: ConnectionStatus, *, stamp_authed: bool = False) -> None:
    """Write a single connection's status to the ``[connections]`` config section.

    Records connection health. Skips the status write when the persisted value
    already matches ``status``.

    Parameters
    ----------
    connection : str
        Backend name (``databricks`` / ``athena`` / ``bigquery``).
    status : ConnectionStatus
        The health to persist.
    stamp_authed : bool, optional
        When ``True`` and *status* is ``connected``, also record "now" as the
        moment this backend was authenticated, in the flat ``<connection>_authed_at``
        key of the ``[connections]`` section. Pass this **only** from real auth
        events (``login`` / ``auth``), never from the passive query-path checks —
        so the stamp reflects a genuine login, not a mere connectivity probe. The
        stamp is written even when the status itself is unchanged (an auth refresh
        typically re-affirms an already-``connected`` backend).

    Notes
    -----
    Persisting is best-effort: this runs on the query hot path, so a failed
    config write (read-only home, full disk, lock) is logged and swallowed
    rather than failing an otherwise-successful query.

    A flat key is used deliberately: ``save_config`` is a two-level TOML writer
    that cannot serialize a nested sub-table, so a ``[connections.authed_at]``
    dict would be corrupted to a stringified ``repr`` (the bug this replaced).
    """
    # The whole read/compute/write is guarded: this runs on the query hot path,
    # so a config *read* failure (lock, transient FS error) must be swallowed too,
    # not just a write failure -- otherwise it would fail an otherwise-successful
    # query, contradicting the best-effort guarantee above.
    try:
        config = load_config()
        status_changed = _status_from_config(config, connection) != status
        stamping = stamp_authed and status == ConnectionStatus.connected
        if not status_changed and not stamping:
            return
        if stamping:
            # Stamping needs to delete obsolete keys, which ``update`` (merge-only)
            # cannot do -- so mutate the loaded config and save_config directly.
            connections = config.setdefault("connections", {})
            if status_changed:
                connections[connection] = status.value
            connections[authed_at_key(connection)] = datetime.now(tz=UTC).isoformat()
            # Self-heal installs written by the broken nested-dict scheme, and drop
            # the stale pre-existing Athena refresh stamp.
            connections.pop("authed_at", None)
            connections.pop("athena_refreshed_at", None)
            save_config(config)
        else:
            update({"connections": {connection: status.value}})
    except OSError as exc:
        _logger.debug("Could not persist connection status: %s", exc)


def mark_authenticated(connection: str) -> None:
    """Record that *connection* just authenticated via a real auth event.

    The single intent-named entry point for ``login`` / ``auth`` success paths:
    marks the backend ``connected`` **and** stamps ``authed_at``. Call this
    instead of ``save_status(..., connected, stamp_authed=True)`` so the "auth
    succeeded" semantics and the timestamp can't drift apart — the passive
    query-path checks keep calling :func:`save_status` (no stamp).
    """
    save_status(connection, ConnectionStatus.connected, stamp_authed=True)


def _is_configured(config: dict, connection: str) -> bool:
    """Return ``True`` if the backend has minimum required config."""
    if connection == DATABRICKS:
        return bool(config.get("databricks", {}).get("host"))
    if connection == ATHENA:
        athena = config.get("athena", {})
        return bool(athena.get("aws_account_id") and athena.get("aws_role"))
    if connection == BIGQUERY:
        return bool(config.get("bigquery", {}).get("project"))
    return False


def _status_from_config(config: dict, connection: str) -> ConnectionStatus:
    """Resolve one connection's status from an already-loaded *config*.

    Falls back to ``not_configured`` when the backend's config section is
    missing or incomplete -- prevents a stale ``connected`` value from
    surviving a config purge.

    Note: ``[connections]`` holds one status string per backend, plus per-backend
    ``<backend>_authed_at`` timestamp keys. Read by explicit backend key (never by
    iterating the section) so the ``*_authed_at`` keys are ignored here.
    """
    if not _is_configured(config, connection):
        return ConnectionStatus.not_configured
    raw = config.get("connections", {}).get(connection, ConnectionStatus.not_configured.value)
    try:
        return ConnectionStatus(raw)
    except ValueError:
        return ConnectionStatus.not_configured


def load_statuses() -> dict[str, ConnectionStatus]:
    """Read all connection statuses, defaulting to ``not_configured``."""
    config = load_config()
    return {name: _status_from_config(config, name) for name in ALL_CONNECTIONS}
