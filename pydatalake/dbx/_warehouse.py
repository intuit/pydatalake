"""SQL warehouse resolver with auto-fallback to a running warehouse."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

_logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS: float = 600.0  # 10 minutes
_WH_PATH_PREFIX: str = "/sql/1.0/warehouses/"


@dataclass(frozen=True, slots=True)
class WarehouseInfo:
    """Lightweight snapshot of a Databricks SQL warehouse."""

    id: str
    name: str
    state: str


@dataclass(frozen=True, slots=True)
class ResolvedWarehouse:
    """Result of warehouse resolution."""

    warehouse_id: str
    name: str
    http_path: str
    was_redirected: bool
    original_name: str
    original_state: str


@dataclass(slots=True)
class _WarehouseCache:
    """Cached warehouse list with monotonic timestamp."""

    warehouses: list[WarehouseInfo]
    fetched_at: float


_cache: dict[tuple[str, str | None], _WarehouseCache] = {}


def _fetch_warehouses(
    server_hostname: str,
    profile: str | None,
) -> list[WarehouseInfo]:
    """Fetch warehouse list from SDK, with TTL caching.

    Returns an empty list if the SDK is unavailable or the API call fails.
    """
    key = (server_hostname, profile)
    cached = _cache.get(key)
    if cached is not None and (time.monotonic() - cached.fetched_at) < _CACHE_TTL_SECONDS:
        return cached.warehouses

    try:
        from databricks.sdk import WorkspaceClient
    except ImportError:
        _logger.warning("databricks-sdk not installed — skipping warehouse status check")
        return []

    try:
        w = WorkspaceClient(profile=profile, host=f"https://{server_hostname}")
        sdk_warehouses = w.warehouses.list()
        warehouses = [
            WarehouseInfo(
                id=wh.id,
                name=wh.name or "unknown",
                state=wh.state.value if wh.state else "UNKNOWN",
            )
            for wh in sdk_warehouses
        ]
    except Exception as exc:
        _logger.warning("Failed to list warehouses: %s", exc)
        return []

    _cache[key] = _WarehouseCache(warehouses=warehouses, fetched_at=time.monotonic())
    return warehouses


def _start_warehouse_background(
    warehouse_id: str,
    server_hostname: str,
    profile: str | None,
) -> threading.Thread:
    """Fire-and-forget: request a stopped warehouse to start in a background thread."""

    def _do_start() -> None:
        try:
            from databricks.sdk import WorkspaceClient

            w = WorkspaceClient(profile=profile, host=f"https://{server_hostname}")
            w.warehouses.start(warehouse_id)
            _logger.info("Background start request sent for warehouse %s", warehouse_id)
        except Exception as exc:
            _logger.warning("Background warehouse start failed for %s: %s", warehouse_id, exc)

    t = threading.Thread(target=_do_start, daemon=True)
    t.start()
    return t


def resolve_warehouse(
    warehouse_id: str,
    server_hostname: str,
    profile: str | None = None,
) -> ResolvedWarehouse:
    """Return the best available warehouse to connect to.

    Checks the configured warehouse's state via the Databricks SDK.
    If it's RUNNING, returns it as-is. If not, finds the first
    alphabetically-sorted RUNNING warehouse. If none are running,
    falls back to the original.

    Parameters
    ----------
    warehouse_id : str
        The ID of the user's configured warehouse.
    server_hostname : str
        Databricks workspace hostname.
    profile : str or None
        Databricks CLI profile name.

    Returns
    -------
    ResolvedWarehouse
        The resolved warehouse to connect to.
    """
    warehouses = _fetch_warehouses(server_hostname, profile)

    configured = next((wh for wh in warehouses if wh.id == warehouse_id), None)
    if configured is None:
        return ResolvedWarehouse(
            warehouse_id=warehouse_id,
            name="unknown",
            http_path=f"{_WH_PATH_PREFIX}{warehouse_id}",
            was_redirected=False,
            original_name="unknown",
            original_state="UNKNOWN",
        )

    # Find a running alternative (alphabetical by name)
    if configured.state != "RUNNING":
        running = sorted(
            (wh for wh in warehouses if wh.state == "RUNNING" and wh.id != warehouse_id),
            key=lambda wh: wh.name.casefold(),
        )
        if running:
            alt = running[0]
            if configured.state == "STOPPED":
                _start_warehouse_background(warehouse_id, server_hostname, profile)
            return ResolvedWarehouse(
                warehouse_id=alt.id,
                name=alt.name,
                http_path=f"{_WH_PATH_PREFIX}{alt.id}",
                was_redirected=True,
                original_name=configured.name,
                original_state=configured.state,
            )

    # Configured warehouse is RUNNING, or no running alternatives
    return ResolvedWarehouse(
        warehouse_id=configured.id,
        name=configured.name,
        http_path=f"{_WH_PATH_PREFIX}{configured.id}",
        was_redirected=False,
        original_name=configured.name,
        original_state=configured.state,
    )
