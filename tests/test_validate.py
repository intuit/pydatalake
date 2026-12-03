"""Tests for SQL read-only validation."""

from unittest.mock import patch

import pytest
import sqlglot

from pydatalake.exceptions import MutationNotAllowedError
from pydatalake.sql._validate import validate_read_only


class TestMutationNotAllowedError:
    """Test custom exception."""

    def test_error_message_contains_statement_type(self):
        err = MutationNotAllowedError("CREATE")
        assert "CREATE" in str(err)

    def test_error_message_suggests_data_modifier(self):
        err = MutationNotAllowedError("DROP")
        assert "DataModifier" in str(err)

    def test_is_exception(self):
        assert issubclass(MutationNotAllowedError, Exception)


class TestValidateReadOnlyAllowed:
    """Test that read-only statements pass validation."""

    @pytest.mark.parametrize(
        "query",
        [
            "SELECT * FROM my_table",
            "select col1, col2 from db.table where x = 1",
            "SELECT 1",
            "WITH cte AS (SELECT 1) SELECT * FROM cte",
            "DESCRIBE my_table",
            "describe extended db.my_table",
            "SHOW TABLES",
            "SHOW DATABASES",
            "SHOW SCHEMAS",
            "SHOW CREATE TABLE my_table",
            "EXPLAIN SELECT * FROM my_table",
            "explain extended SELECT 1",
            "USE my_database",
            "SET spark.sql.shuffle.partitions=200",
            "SELECT * FROM exposed UNION ALL SELECT * FROM control",
            "SELECT a FROM t UNION SELECT b FROM u",
            "(SELECT 1) UNION ALL (SELECT 2)",
            "SELECT 1 INTERSECT SELECT 2",
            "SELECT 1 EXCEPT SELECT 2",
            "WITH x AS (SELECT 1) SELECT * FROM x UNION ALL SELECT 2 FROM y",
        ],
        ids=[
            "select-star",
            "select-lowercase",
            "select-literal",
            "cte-select",
            "describe",
            "describe-extended-lower",
            "show-tables",
            "show-databases",
            "show-schemas",
            "show-create-table",
            "explain",
            "explain-extended-lower",
            "use",
            "set",
            "union-all",
            "union",
            "union-all-parenthesized",
            "intersect",
            "except",
            "cte-union-all",
        ],
    )
    def test_allowed_statements(self, query):
        validate_read_only(query)  # should not raise


class TestValidateReadOnlyBlocked:
    """Test that mutation statements are blocked."""

    @pytest.mark.parametrize(
        "query,expected_type",
        [
            ("CREATE TABLE my_table (id INT)", "CREATE"),
            ("create table if not exists db.t (x int)", "CREATE"),
            ("ALTER TABLE my_table ADD COLUMN new_col INT", "ALTER"),
            ("DROP TABLE my_table", "DROP"),
            ("DROP TABLE IF EXISTS db.my_table", "DROP"),
            ("TRUNCATE TABLE my_table", "TRUNCATE"),
            ("INSERT INTO my_table VALUES (1, 'a')", "INSERT"),
            ("INSERT INTO my_table SELECT * FROM other", "INSERT"),
            ("UPDATE my_table SET col1 = 1", "UPDATE"),
            ("DELETE FROM my_table WHERE id = 1", "DELETE"),
            ("MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.x = s.x", "MERGE"),
            ("GRANT ALL ON my_table TO user1", "GRANT"),
            ("REVOKE ALL ON my_table FROM user1", "REVOKE"),
        ],
        ids=[
            "create",
            "create-if-not-exists-lower",
            "alter",
            "drop",
            "drop-if-exists",
            "truncate",
            "insert-values",
            "insert-select",
            "update",
            "delete",
            "merge",
            "grant",
            "revoke",
        ],
    )
    def test_blocked_statements(self, query, expected_type):
        with pytest.raises(MutationNotAllowedError, match=expected_type):
            validate_read_only(query)


class TestValidateReadOnlyRealQueries:
    """Test against real queries from the examples/ directory."""

    @pytest.mark.parametrize(
        "query",
        [
            # load_table.ipynb — basic select with WHERE
            """SELECT * FROM analytics.daily_features
                WHERE partition_date = '2025-04-01'""",
            # load_table.ipynb — select with LIMIT in query
            """SELECT * FROM analytics.daily_features
                WHERE partition_date = '2025-04-01' LIMIT 2000""",
            # env_demo_local.py — GROUP BY + ORDER BY aggregate
            """SELECT partition_date, count(*) AS row_count
            FROM analytics.daily_features
            WHERE partition_date >= '2025-04-01'
              AND partition_date <= '2025-04-07'
            GROUP BY partition_date
            ORDER BY partition_date""",
            # CTE with aggregate subquery
            """WITH daily AS (
                SELECT partition_date, count(*) AS cnt
                FROM analytics.daily_features
                WHERE partition_date >= '2025-04-01'
                GROUP BY partition_date
            )
            SELECT * FROM daily WHERE cnt > 1000""",
            # DESCRIBE on real table
            "DESCRIBE analytics.daily_features",
            # SHOW TABLES with schema
            "SHOW TABLES IN analytics",
            # EXPLAIN on real query
            "EXPLAIN SELECT * FROM analytics.daily_features",
        ],
        ids=[
            "example-select-where",
            "example-select-limit",
            "example-group-order",
            "example-cte-aggregate",
            "example-describe-table",
            "example-show-tables-in",
            "example-explain-select",
        ],
    )
    def test_real_queries_allowed(self, query):
        validate_read_only(query)  # should not raise

    @pytest.mark.parametrize(
        "query,expected_type",
        [
            # Realistic DDL/DML against real schemas
            (
                "CREATE TABLE analytics.test_table (id INT, name STRING)",
                "CREATE",
            ),
            (
                "CREATE TABLE IF NOT EXISTS analytics.test_table "
                "AS SELECT * FROM analytics.daily_features",
                "CREATE",
            ),
            (
                "DROP TABLE analytics.daily_features",
                "DROP",
            ),
            (
                "INSERT INTO analytics.test_table " "SELECT * FROM analytics.daily_features",
                "INSERT",
            ),
            (
                "DELETE FROM analytics.test_table WHERE partition_date < '2025-01-01'",
                "DELETE",
            ),
            # Multi-statement injection with real table name
            (
                "SELECT 1; DROP TABLE analytics.daily_features",
                "DROP",
            ),
            # Comment-disguised mutation
            (
                "-- just checking\nDROP TABLE analytics.test_table",
                "DROP",
            ),
            (
                "/* innocent */ CREATE TABLE analytics.t (id INT)",
                "CREATE",
            ),
        ],
        ids=[
            "real-create-table",
            "real-ctas",
            "real-drop-table",
            "real-insert-select",
            "real-delete-where",
            "real-multi-stmt-injection",
            "real-comment-disguised-drop",
            "real-block-comment-create",
        ],
    )
    def test_real_mutations_blocked(self, query, expected_type):
        with pytest.raises(MutationNotAllowedError, match=expected_type):
            validate_read_only(query)


class TestValidateReadOnlyEdgeCases:
    """Test edge cases: comments, multi-statement, mixed case, etc."""

    def test_comment_before_select(self):
        validate_read_only("-- this is a comment\nSELECT 1")  # should pass

    def test_block_comment_before_select(self):
        validate_read_only("/* comment */ SELECT 1")  # should pass

    def test_comment_before_drop(self):
        with pytest.raises(MutationNotAllowedError):
            validate_read_only("-- innocent comment\nDROP TABLE t")

    def test_multi_statement_select_then_drop(self):
        with pytest.raises(MutationNotAllowedError, match="DROP"):
            validate_read_only("SELECT 1; DROP TABLE t")

    def test_multi_statement_all_select(self):
        validate_read_only("SELECT 1; SELECT 2")  # should pass

    def test_trailing_semicolons(self):
        validate_read_only("SELECT 1;;")  # should pass (None entries skipped)

    def test_mixed_case(self):
        validate_read_only("SeLeCt * FrOm my_table")  # should pass

    def test_mixed_case_blocked(self):
        with pytest.raises(MutationNotAllowedError):
            validate_read_only("CrEaTe TaBlE t (id INT)")

    def test_empty_query(self):
        with pytest.raises(MutationNotAllowedError):
            validate_read_only("")

    def test_whitespace_only(self):
        with pytest.raises(MutationNotAllowedError):
            validate_read_only("   \n  ")

    def test_unparseable_mutation_not_allowed_through_command(self):
        """Ensure unknown/unparseable commands are blocked, not allowed via Command fallback."""
        with pytest.raises(MutationNotAllowedError):
            validate_read_only("OPTIMIZE my_table")

    def test_call_procedure_blocked(self):
        with pytest.raises(MutationNotAllowedError):
            validate_read_only("CALL my_procedure()")

    def test_mutation_with_union_operand_blocked(self):
        """A set operation cannot smuggle a mutation past the guard."""
        with pytest.raises(MutationNotAllowedError, match="INSERT"):
            validate_read_only("INSERT INTO t SELECT 1 UNION ALL SELECT 2")

    def test_ctas_with_union_blocked(self):
        with pytest.raises(MutationNotAllowedError, match="CREATE"):
            validate_read_only("CREATE TABLE t AS SELECT 1 UNION SELECT 2")

    def test_data_modifying_cte_blocked(self):
        """A DML CTE feeding a SELECT must be blocked, not waved through by shape."""
        with pytest.raises(MutationNotAllowedError, match="DELETE"):
            validate_read_only("WITH c AS (DELETE FROM t RETURNING id) SELECT id FROM c")

    def test_data_modifying_cte_under_union_blocked(self):
        """A DML CTE hidden under a set operation must not pass as read-only."""
        with pytest.raises(MutationNotAllowedError, match="DELETE"):
            validate_read_only(
                "WITH c AS (DELETE FROM t RETURNING id) " "SELECT id FROM c UNION ALL SELECT 1"
            )

    def test_insert_cte_under_union_blocked(self):
        with pytest.raises(MutationNotAllowedError, match="INSERT"):
            validate_read_only(
                "WITH c AS (INSERT INTO t VALUES (1) RETURNING id) "
                "SELECT id FROM c UNION SELECT 2"
            )


class TestValidateReadOnlySqlglotFallback:
    """Test keyword fallback when sqlglot fails to parse."""

    def test_fallback_allows_select(self):
        """When sqlglot cannot parse, keyword fallback allows SELECT."""
        with patch(
            "pydatalake.sql._validate.sqlglot.parse",
            side_effect=sqlglot.errors.SqlglotError("parse error"),
        ):
            validate_read_only("SELECT * FROM my_table")  # should not raise

    def test_fallback_allows_with(self):
        """When sqlglot cannot parse, keyword fallback allows WITH (CTEs)."""
        with patch(
            "pydatalake.sql._validate.sqlglot.parse",
            side_effect=sqlglot.errors.SqlglotError("parse error"),
        ):
            validate_read_only("WITH cte AS (SELECT 1) SELECT * FROM cte")

    def test_fallback_allows_parenthesized_union(self):
        """Fallback skips leading parens so a parenthesized union resolves to SELECT."""
        with patch(
            "pydatalake.sql._validate.sqlglot.parse",
            side_effect=sqlglot.errors.SqlglotError("parse error"),
        ):
            validate_read_only("(SELECT 1) UNION ALL (SELECT 2)")

    def test_fallback_blocks_drop(self):
        """When sqlglot cannot parse, keyword fallback blocks DROP."""
        with patch(
            "pydatalake.sql._validate.sqlglot.parse",
            side_effect=sqlglot.errors.SqlglotError("parse error"),
        ):
            with pytest.raises(MutationNotAllowedError, match="DROP"):
                validate_read_only("DROP TABLE t")

    def test_fallback_blocks_create(self):
        """When sqlglot cannot parse, keyword fallback blocks CREATE."""
        with patch(
            "pydatalake.sql._validate.sqlglot.parse",
            side_effect=sqlglot.errors.SqlglotError("parse error"),
        ):
            with pytest.raises(MutationNotAllowedError, match="CREATE"):
                validate_read_only("CREATE TABLE t (id INT)")
