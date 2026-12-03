"""Benchmark query performance across backends and optimization paths.

Profiles:
  1. SQL Warehouse: old path (arrow->pandas->narwhals) vs new (arrow->narwhals)
  2. Athena: CTAS=True (new default) vs CTAS=False (old default)
  3. Athena: client-side cache hit vs no cache
  4. End-to-end: Athena vs SQL Warehouse

Usage:
    poetry run python scripts/benchmark_backends.py

Point it at a table you can read:
    PYDATALAKE_BENCHMARK_TABLE=my_schema.my_table \\
      poetry run python scripts/benchmark_backends.py
"""

import logging
import os
import time

import narwhals as nw

from pydatalake import DataFetcher

logging.basicConfig(level=logging.WARNING)

TABLE = os.environ.get("PYDATALAKE_BENCHMARK_TABLE", "my_schema.my_table")
QUERY = f"SELECT * FROM {TABLE}"


# ---------------------------------------------------------------------------
# SQL Warehouse: old vs new conversion path
# ---------------------------------------------------------------------------


def benchmark_sqlwarehouse():
    """Profile old vs new conversion on real SQL warehouse query results."""
    print("=" * 70)
    print("SQL WAREHOUSE: Old vs New conversion path")
    print("=" * 70)

    fetcher = DataFetcher(backend="sqlwarehouse", fallback_backend=None)
    conn = fetcher._backend._get_connection()

    limits = [5000, 10000]
    print(f"\n{'Query':<40} {'Old (ms)':>10} {'New (ms)':>10} {'Speedup':>10}")
    print("-" * 75)

    for limit in limits:
        query = f"{QUERY} LIMIT {limit}"

        # Execute query and get raw arrow table
        cursor = conn.cursor()
        cursor.execute(query)
        arrow_table = cursor.fetchall_arrow()
        cursor.close()

        rows = arrow_table.num_rows
        cols = arrow_table.num_columns

        # OLD path: arrow -> pandas -> narwhals (100 iterations)
        iters = 100
        times_old = []
        for _ in range(iters):
            start = time.perf_counter()
            pdf = arrow_table.to_pandas()
            _ = nw.from_native(pdf)
            times_old.append(time.perf_counter() - start)
        old_ms = (sum(times_old) / len(times_old)) * 1000

        # NEW path: arrow -> narwhals directly (100 iterations)
        times_new = []
        for _ in range(iters):
            start = time.perf_counter()
            _ = nw.from_native(arrow_table)
            times_new.append(time.perf_counter() - start)
        new_ms = (sum(times_new) / len(times_new)) * 1000

        speedup = old_ms / new_ms if new_ms > 0 else float("inf")
        label = f"{TABLE} ({rows}x{cols})"
        print(f"{label:<40} {old_ms:>9.3f} {new_ms:>9.3f} {speedup:>9.1f}x")

    # End-to-end query time
    print(f"\n{'End-to-end (includes server execution):'}")
    print(f"{'Query':<40} {'Total (s)':>10} {'Convert (ms)':>14}")
    print("-" * 65)
    for limit in limits:
        query = f"{QUERY} LIMIT {limit}"
        start = time.perf_counter()
        df = fetcher.sql(query, limit=None)
        total = time.perf_counter() - start

        start2 = time.perf_counter()
        _ = df.to_pandas()
        convert = (time.perf_counter() - start2) * 1000

        print(f"{TABLE} LIMIT {limit:<20} {total:>9.3f} {convert:>13.3f}")


# ---------------------------------------------------------------------------
# Athena: cache comparison
# ---------------------------------------------------------------------------


def benchmark_athena_cache():
    """Profile Athena with and without cache settings."""
    print("\n" + "=" * 70)
    print("ATHENA: Baseline vs Cached queries")
    print("=" * 70)

    query = f"{QUERY} LIMIT 5000"

    # Baseline: no cache
    fetcher_no_cache = DataFetcher(
        backend="athena", fallback_backend=None, athena_cache_seconds=None
    )

    print("\n  1st run (cold, no cache)...")
    start = time.perf_counter()
    df1 = fetcher_no_cache.sql(query, limit=None)
    cold_time = time.perf_counter() - start
    print(f"    -> {df1.shape[0]:,} rows | {cold_time:.3f}s")

    print("  2nd run (warm server, no client cache)...")
    start = time.perf_counter()
    df2 = fetcher_no_cache.sql(query, limit=None)
    warm_no_cache = time.perf_counter() - start
    print(f"    -> {df2.shape[0]:,} rows | {warm_no_cache:.3f}s")

    # With athena_cache_seconds enabled
    fetcher_cached = DataFetcher(backend="athena", fallback_backend=None, athena_cache_seconds=300)

    print("  3rd run (priming client cache, cache_seconds=300)...")
    start = time.perf_counter()
    df3 = fetcher_cached.sql(query, limit=None)
    prime_time = time.perf_counter() - start
    print(f"    -> {df3.shape[0]:,} rows | {prime_time:.3f}s")

    print("  4th run (client cache hit)...")
    start = time.perf_counter()
    df4 = fetcher_cached.sql(query, limit=None)
    cache_hit_time = time.perf_counter() - start
    print(f"    -> {df4.shape[0]:,} rows | {cache_hit_time:.3f}s")

    print("\n  Summary:")
    print(f"    Cold query:              {cold_time:.3f}s")
    print(f"    Warm (no client cache):  {warm_no_cache:.3f}s")
    print(f"    Cache primed:            {prime_time:.3f}s")
    print(f"    Cache hit:               {cache_hit_time:.3f}s")
    if cache_hit_time > 0:
        print(f"    Cache speedup:           {warm_no_cache / cache_hit_time:.1f}x")


# ---------------------------------------------------------------------------
# End-to-end: Athena vs SQL Warehouse
# ---------------------------------------------------------------------------


def benchmark_comparison():
    """Compare end-to-end query time between Athena and SQL Warehouse."""
    print("\n" + "=" * 70)
    print("END-TO-END: Athena vs SQL Warehouse")
    print("=" * 70)

    query = f"{QUERY} LIMIT 5000"

    athena = DataFetcher(backend="athena", fallback_backend=None)
    sqlwh = DataFetcher(backend="sqlwarehouse", fallback_backend=None)

    start = time.perf_counter()
    df_a = athena.sql(query, limit=None)
    athena_time = time.perf_counter() - start

    start = time.perf_counter()
    df_s = sqlwh.sql(query, limit=None)
    sqlwh_time = time.perf_counter() - start

    print(f"\n  Athena:        {athena_time:.3f}s ({df_a.shape[0]:,} rows)")
    print(f"  SQL Warehouse: {sqlwh_time:.3f}s ({df_s.shape[0]:,} rows)")
    faster = "Athena" if athena_time < sqlwh_time else "SQL Warehouse"
    ratio = max(athena_time, sqlwh_time) / min(athena_time, sqlwh_time)
    print(f"  Winner:        {faster} ({ratio:.1f}x faster)")


if __name__ == "__main__":
    benchmark_sqlwarehouse()
    benchmark_athena_cache()
    benchmark_comparison()
