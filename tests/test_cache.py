"""Tests for the disk-based parquet query cache."""

import os
import time
from unittest.mock import patch

import pyarrow as pa

from pydatalake.core._cache import DEFAULT_CACHE_DIR as CACHE_DIR
from pydatalake.core._cache import _query_hash, cache_clear, cache_get, cache_set


class TestQueryHash:
    def test_deterministic(self):
        assert _query_hash("SELECT 1") == _query_hash("SELECT 1")

    def test_different_queries_different_hashes(self):
        assert _query_hash("SELECT 1") != _query_hash("SELECT 2")

    def test_returns_hex_string(self):
        h = _query_hash("SELECT 1")
        assert len(h) == 16
        int(h, 16)  # should not raise


class TestCacheRoundtrip:
    def test_miss_returns_none(self):
        assert cache_get("SELECT never_cached", ttl=300) is None

    def test_set_then_get(self):
        table = pa.table({"x": [1, 2, 3], "y": ["a", "b", "c"]})
        cache_set("SELECT 1", table)
        result = cache_get("SELECT 1", ttl=300)
        assert result is not None
        assert result.equals(table)

    def test_different_queries_independent(self):
        t1 = pa.table({"a": [1]})
        t2 = pa.table({"b": [2]})
        cache_set("query_one", t1)
        cache_set("query_two", t2)
        assert cache_get("query_one", ttl=300).equals(t1)
        assert cache_get("query_two", ttl=300).equals(t2)

    def test_ttl_expiry(self):
        table = pa.table({"x": [1]})
        cache_set("SELECT expired", table)
        # Backdate the file's mtime
        path = os.path.join(CACHE_DIR, _query_hash("SELECT expired") + ".parquet")
        old_time = time.time() - 600
        os.utime(path, (old_time, old_time))
        assert cache_get("SELECT expired", ttl=300) is None

    def test_clear_removes_all(self):
        cache_set("q1", pa.table({"a": [1]}))
        cache_set("q2", pa.table({"b": [2]}))
        cache_clear()
        assert cache_get("q1", ttl=300) is None
        assert cache_get("q2", ttl=300) is None

    def test_cache_dir_created_on_first_write(self):
        cache_clear()
        assert not os.path.isdir(CACHE_DIR)
        cache_set("SELECT 1", pa.table({"x": [1]}))
        assert os.path.isdir(CACHE_DIR)


class TestCacheErrorHandling:
    def test_get_handles_corrupt_file(self):
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = os.path.join(CACHE_DIR, _query_hash("bad") + ".parquet")
        with open(path, "w") as f:
            f.write("not a parquet file")
        assert cache_get("bad", ttl=300) is None

    def test_set_handles_write_error(self):
        with patch("pyarrow.parquet.write_table", side_effect=OSError("disk full")):
            # Should not raise
            cache_set("SELECT 1", pa.table({"x": [1]}))
