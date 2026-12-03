"""Tests for query utility functions."""

import pytest

from pydatalake.sql.query import apply_limit


class TestApplyLimit:
    def test_plain_limit(self):
        result = apply_limit("SELECT * FROM t", 100)
        assert result == "SELECT * FROM t LIMIT 100"

    def test_preserves_existing_limit(self):
        result = apply_limit("SELECT * FROM t LIMIT 50", 100)
        assert result == "SELECT * FROM t LIMIT 50"

    def test_random_sample(self):
        result = apply_limit("SELECT * FROM t", 100, random_sample=True)
        assert result == "SELECT * FROM (SELECT * FROM t) _t ORDER BY RAND() LIMIT 100"

    def test_random_sample_with_order_by(self):
        """Subquery preserves the original ORDER BY; outer query adds RAND()."""
        query = "SELECT * FROM t ORDER BY id"
        result = apply_limit(query, 50, random_sample=True)
        assert result == f"SELECT * FROM ({query}) _t ORDER BY RAND() LIMIT 50"

    def test_random_sample_structure(self):
        result = apply_limit("SELECT col FROM tbl WHERE x = 1", 10, random_sample=True)
        assert result.startswith("SELECT * FROM (")
        assert "ORDER BY RAND()" in result
        assert result.endswith("LIMIT 10")

    @pytest.mark.parametrize(
        "stmt",
        [
            "DESCRIBE my_table",
            "describe schema.table",
            "SHOW TABLES",
            "show tables in schema",
            "EXPLAIN SELECT 1",
            "USE catalog",
            "SET key=value",
            "-- comment\nDESCRIBE my_table",
        ],
    )
    def test_skips_metadata_statements(self, stmt: str) -> None:
        assert apply_limit(stmt, 100) == stmt
