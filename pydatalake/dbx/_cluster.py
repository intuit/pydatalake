"""Cluster resolver with auto-fallback to a running cluster."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from pydatalake import _site

_logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS: float = 600.0  # 10 minutes
_INTERACTIVE_SOURCES: set[str] = {"UI", "API"}


@dataclass(frozen=True, slots=True)
class ClusterInfo:
    """Lightweight snapshot of a Databricks cluster."""

    cluster_id: str
    name: str
    state: str
    # The access mode, e.g. ``"USER_ISOLATION"`` or ``"LEGACY_SINGLE_USER"``.
    data_security_mode: str | None = None


def to_cluster_info(sdk_cluster: Any) -> ClusterInfo:
    """Snapshot an SDK cluster as ``ClusterInfo``."""
    # Absent on some clusters and in test doubles.
    mode = getattr(getattr(sdk_cluster, "data_security_mode", None), "value", None)
    return ClusterInfo(
        cluster_id=sdk_cluster.cluster_id,
        name=sdk_cluster.cluster_name or "unknown",
        state=sdk_cluster.state.value if sdk_cluster.state else "UNKNOWN",
        data_security_mode=mode if isinstance(mode, str) else None,
    )


def to_interactive_clusters(sdk_clusters: Iterable[Any]) -> list[ClusterInfo]:
    """Snapshot UI/API-created SDK clusters as ``ClusterInfo``, dropping job clusters."""
    return [
        to_cluster_info(c)
        for c in sdk_clusters
        if getattr(c.cluster_source, "value", None) in _INTERACTIVE_SOURCES
    ]


def _site_rank(cluster: ClusterInfo) -> int:
    """Return the site's rank for *cluster* (lower is preferred), or 0 without one."""
    return _site.cluster_rank(cluster) if _site.cluster_rank is not None else 0


def cluster_preference_key(cluster: ClusterInfo) -> tuple[int, bool, str]:
    """Sort key ranking clusters: site rank, then RUNNING first, then by name."""
    return (_site_rank(cluster), cluster.state != "RUNNING", cluster.name.casefold())


def pick_running_alternative(
    clusters: Iterable[ClusterInfo], primary: ClusterInfo
) -> ClusterInfo | None:
    """Return the best RUNNING cluster to use in place of *primary*, or ``None``.

    A cluster ranked worse than *primary* by the site is never chosen.
    """
    max_rank = _site_rank(primary)
    return min(
        (
            c
            for c in clusters
            if c.state == "RUNNING"
            and c.cluster_id != primary.cluster_id
            and _site_rank(c) <= max_rank
        ),
        key=cluster_preference_key,
        default=None,
    )


@dataclass(frozen=True, slots=True)
class ResolvedCluster:
    """Result of cluster resolution."""

    cluster_id: str
    name: str
    was_redirected: bool
    original_name: str
    original_state: str


@dataclass(slots=True)
class _ClusterCache:
    """Cached cluster list with monotonic timestamp."""

    clusters: list[ClusterInfo]
    fetched_at: float


_cache: dict[tuple[str, str | None], _ClusterCache] = {}


def _workspace_client_kwargs(host: str | None, profile: str | None) -> dict[str, str]:
    """Build kwargs for ``WorkspaceClient``, normalising the host URL.

    Profile takes precedence over host, matching
    ``DatabricksSQLExecutor._get_client()`` behaviour.
    """
    if profile:
        return {"profile": profile}
    if host:
        return {"host": host if host.startswith("http") else f"https://{host}"}
    return {}


def _fetch_clusters(
    host: str | None,
    profile: str | None,
) -> list[ClusterInfo]:
    """Fetch interactive cluster list from SDK, with TTL caching.

    Returns an empty list if the SDK is unavailable or the API call fails.
    """
    key = (host or "", profile)
    cached = _cache.get(key)
    if cached is not None and (time.monotonic() - cached.fetched_at) < _CACHE_TTL_SECONDS:
        return cached.clusters

    try:
        from databricks.sdk import WorkspaceClient
    except ImportError:
        _logger.warning("databricks-sdk not installed — skipping cluster status check")
        return []

    try:
        w = WorkspaceClient(**_workspace_client_kwargs(host, profile))
        clusters = to_interactive_clusters(w.clusters.list())
    except Exception as exc:
        _logger.warning("Failed to list clusters: %s", exc)
        return []

    _cache[key] = _ClusterCache(clusters=clusters, fetched_at=time.monotonic())
    return clusters


def _start_cluster_background(
    cluster_id: str,
    host: str | None,
    profile: str | None,
) -> threading.Thread:
    """Fire-and-forget: request a terminated cluster to start in a background thread."""

    def _do_start() -> None:
        try:
            from databricks.sdk import WorkspaceClient

            w = WorkspaceClient(**_workspace_client_kwargs(host, profile))
            w.clusters.start(cluster_id=cluster_id)
            _logger.info("Background start request sent for cluster %s", cluster_id)
        except Exception as exc:
            _logger.warning("Background cluster start failed for %s: %s", cluster_id, exc)

    t = threading.Thread(target=_do_start, daemon=True)
    t.start()
    return t


class ClusterNameError(ValueError):
    """A cluster name could not be uniquely resolved to a cluster ID."""


def resolve_cluster_id_by_name(
    name: str,
    host: str | None = None,
    profile: str | None = None,
) -> str:
    """Resolve a cluster *name* to its cluster ID.

    Looks up interactive clusters by exact name. If several clusters share the
    name, the RUNNING one is preferred; if that is still ambiguous (or none is
    running) the call raises rather than guessing.

    Parameters
    ----------
    name : str
        Exact cluster name to resolve.
    host : str or None
        Databricks workspace host URL.
    profile : str or None
        Databricks CLI profile name.

    Returns
    -------
    str
        The resolved cluster ID.

    Raises
    ------
    ClusterNameError
        If no cluster matches, or the name is ambiguous after preferring
        RUNNING clusters.
    """
    clusters = _fetch_clusters(host, profile)
    matches = [c for c in clusters if c.name == name]

    if not matches:
        available = ", ".join(sorted({c.name for c in clusters})) or "(none found)"
        raise ClusterNameError(f"No cluster named {name!r}. Available cluster names: {available}")

    if len(matches) == 1:
        return matches[0].cluster_id

    running = [c for c in matches if c.state == "RUNNING"]
    if len(running) == 1:
        return running[0].cluster_id

    ambiguous = running or matches
    ids = ", ".join(f"{c.cluster_id} ({c.state})" for c in ambiguous)
    raise ClusterNameError(
        f"Cluster name {name!r} is ambiguous — pass cluster_id instead. Candidates: {ids}"
    )


def resolve_cluster(
    cluster_id: str,
    host: str | None = None,
    profile: str | None = None,
    explicit: bool = False,
) -> ResolvedCluster:
    """Return the best available cluster to connect to.

    Checks the configured cluster's state via the Databricks SDK.
    If it's RUNNING, returns it as-is. If not, picks the best RUNNING
    cluster (site rank, then name). If none are running,
    falls back to the original.

    Parameters
    ----------
    cluster_id : str
        The ID of the user's configured cluster.
    host : str or None
        Databricks workspace host URL.
    profile : str or None
        Databricks CLI profile name.
    explicit : bool
        Set when the user named this cluster directly (e.g.
        ``%pdl_connect cluster_id=...``). Suppresses the swap to a different
        RUNNING cluster — the requested cluster is always returned as-is, even
        when it is not RUNNING — so an explicit choice is honored rather than
        silently redirected. Auto-redirect applies only to implicit
        env/config defaults (``explicit=False``).

    Returns
    -------
    ResolvedCluster
        The resolved cluster to connect to.
    """
    clusters = _fetch_clusters(host, profile)

    configured = next((c for c in clusters if c.cluster_id == cluster_id), None)
    if configured is None:
        return ResolvedCluster(
            cluster_id=cluster_id,
            name="unknown",
            was_redirected=False,
            original_name="unknown",
            original_state="UNKNOWN",
        )

    # Find a running alternative, unless the user named
    # this cluster explicitly — then honor their choice and never swap away.
    if configured.state != "RUNNING" and not explicit:
        alt = pick_running_alternative(clusters, configured)
        if alt is not None:
            if configured.state == "TERMINATED":
                _start_cluster_background(cluster_id, host, profile)
            return ResolvedCluster(
                cluster_id=alt.cluster_id,
                name=alt.name,
                was_redirected=True,
                original_name=configured.name,
                original_state=configured.state,
            )

    # Configured cluster is RUNNING, or no running alternatives
    return ResolvedCluster(
        cluster_id=configured.cluster_id,
        name=configured.name,
        was_redirected=False,
        original_name=configured.name,
        original_state=configured.state,
    )
