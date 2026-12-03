"""Verify timezone alignment between Databricks and Athena backends.

Runs the same date-truncation query on both SQL Warehouse (Pacific Time)
and Athena (UTC with AT_TIMEZONE fix) and compares results row-by-row.

The fix injects AT_TIMEZONE(col, 'America/Los_Angeles') during Spark→Trino
transpilation so Athena truncates dates at the same midnight boundary as
Databricks.  Without the fix, ~90K records/day shift across the date
boundary, producing silently wrong counts.

Usage:
    poetry run python scripts/verify_tz_fix.py
"""

import logging
import os
import sys
import uuid

from pydatalake import DataFetcher, to_pandas

logging.basicConfig(level=logging.WARNING)

TABLE = os.environ.get("PYDATALAKE_BENCHMARK_TABLE", "my_schema.my_table")
# Unique tag prevents Athena server-side result reuse from returning stale results.
_TAG = uuid.uuid4().hex[:8]
QUERY = f"""
SELECT /* tz_verify_{_TAG} */ date(first_completed_date) AS dt,
    customer_type_rollup, COUNT(*) AS units
FROM {TABLE}
WHERE date(first_completed_date) >= date_add(current_date, -364)
GROUP BY date(first_completed_date), customer_type_rollup
ORDER BY dt DESC, units DESC
"""
LIMIT = 10


def main() -> None:
    print("=" * 60)
    print("Timezone Alignment Verification")
    print("=" * 60)

    print(f"\nTable: {TABLE}")
    print(f"Limit: {LIMIT} rows\n")

    # SQL Warehouse (Databricks, Pacific Time)
    print("--- SQL Warehouse (Databricks) ---")
    f_dbx = DataFetcher(backend="sqlwarehouse", query_cache_seconds=None)
    df_dbx = f_dbx.sql(QUERY, limit=LIMIT)
    pdf_dbx = to_pandas(df_dbx)
    print(pdf_dbx.to_string(index=False))

    # Athena (UTC, with AT_TIMEZONE fix applied by transpiler)
    print("\n--- Athena (with AT_TIMEZONE fix) ---")
    f_ath = DataFetcher(
        backend="athena",
        query_cache_seconds=None,
        athena_cache_seconds=None,
        athena_result_reuse_minutes=None,
        fallback_backend=None,
    )
    df_ath = f_ath.sql(QUERY, limit=LIMIT)
    pdf_ath = to_pandas(df_ath)
    print(pdf_ath.to_string(index=False))

    # Compare
    print("\n--- Comparison ---")
    merged = pdf_dbx.merge(
        pdf_ath,
        on=["dt", "customer_type_rollup"],
        suffixes=("_dbx", "_ath"),
    )
    merged["match"] = merged["units_dbx"] == merged["units_ath"]
    print(merged.to_string(index=False))

    all_match = merged["match"].all()
    n_rows = len(merged)
    print(f"\n{'ALL' if all_match else 'NOT ALL'} {n_rows} rows match.")

    if not all_match:
        mismatched = merged[~merged["match"]]
        print(f"\nMismatched rows ({len(mismatched)}):")
        print(mismatched.to_string(index=False))
        sys.exit(1)

    print("\nTimezone fix verified successfully.")


if __name__ == "__main__":
    main()
