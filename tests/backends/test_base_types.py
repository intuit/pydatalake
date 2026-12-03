from typing import get_args

from pydatalake.backends.base import BackendStr, SqlDialect


def test_bigquery_in_backend_str():
    assert "bigquery" in get_args(BackendStr)


def test_bigquery_in_sql_dialect():
    assert "bigquery" in get_args(SqlDialect)


def test_existing_backends_preserved():
    # Additive change: nothing removed.
    for name in ("sparkremote", "sqlwarehouse", "athena", "duckdb"):
        assert name in get_args(BackendStr)
