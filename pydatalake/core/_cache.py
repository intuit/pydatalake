"""Disk-based parquet query cache for DataFetcher."""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pyarrow as pa

_logger = logging.getLogger(__name__)

DEFAULT_CACHE_DIR = os.path.join(tempfile.gettempdir(), "pydatalake_cache")


def _query_hash(prepared_query: str) -> str:
    """Return a truncated SHA-256 hex digest of the query string."""
    return hashlib.sha256(prepared_query.encode()).hexdigest()[:16]


def _cache_path(query_hash: str, cache_dir: str) -> str:
    return os.path.join(cache_dir, f"{query_hash}.parquet")


def cache_get(
    prepared_query: str, ttl: float | None, cache_dir: str = DEFAULT_CACHE_DIR
) -> pa.Table | None:
    """Return a cached Arrow table if the query was cached within *ttl* seconds."""
    if ttl is None:
        return None

    import pyarrow.parquet as pq

    path = _cache_path(_query_hash(prepared_query), cache_dir)
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    if time.time() - mtime > ttl:
        try:
            os.remove(path)
        except OSError:
            pass
        return None
    try:
        _logger.debug("Query cache hit: %s", path)
        return pq.read_table(path)
    except Exception:
        _logger.debug("Cache read failed for %s", path, exc_info=True)
        return None


def cache_set(prepared_query: str, table: pa.Table, cache_dir: str = DEFAULT_CACHE_DIR) -> None:
    """Write an Arrow table to the cache directory."""
    import pyarrow.parquet as pq

    os.makedirs(cache_dir, exist_ok=True)
    path = _cache_path(_query_hash(prepared_query), cache_dir)
    try:
        pq.write_table(table, path)
    except Exception:
        _logger.debug("Cache write failed for %s", path, exc_info=True)


def cache_clear(cache_dir: str = DEFAULT_CACHE_DIR) -> None:
    """Remove all cached query results."""
    if os.path.isdir(cache_dir):
        shutil.rmtree(cache_dir, ignore_errors=True)
