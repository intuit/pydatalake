"""Tests for SQL transpilation."""

from pydatalake._constants import DEFAULT_SOURCE_TIMEZONE
from pydatalake.sql._transpile import transpile_query

TZ = DEFAULT_SOURCE_TIMEZONE


class TestTranspileQuery:
    def test_noop_same_dialect(self):
        query = "SELECT * FROM t"
        assert transpile_query(query, "trino", "trino") == query
        assert transpile_query(query, "spark", "spark") == query

    def test_spark_to_trino_explode(self):
        query = "SELECT tag FROM events LATERAL VIEW EXPLODE(tags) t AS tag"
        result = transpile_query(query, "spark", "trino")
        assert "UNNEST" in result.upper()
        assert "LATERAL VIEW" not in result.upper()

    def test_trino_to_spark_unnest(self):
        query = "SELECT tag FROM events CROSS JOIN UNNEST(tags) AS t(tag)"
        result = transpile_query(query, "trino", "spark")
        result_upper = result.upper()
        assert "EXPLODE" in result_upper or "LATERAL VIEW" in result_upper

    def test_spark_to_trino_date_format(self):
        query = "SELECT date_format(ts, 'yyyy-MM-dd') FROM t"
        result = transpile_query(query, "spark", "trino")
        # sqlglot should convert Spark date format patterns to Trino/Presto patterns
        assert "date_format" in result.lower() or "DATE_FORMAT" in result

    def test_trino_to_spark_varchar(self):
        query = "SELECT CAST(x AS VARCHAR) FROM t"
        result = transpile_query(query, "trino", "spark")
        # Spark uses STRING instead of VARCHAR
        result_upper = result.upper()
        assert "STRING" in result_upper or "VARCHAR" in result_upper

    def test_simple_select_passes_through(self):
        query = "SELECT a, b, c FROM my_table WHERE x > 1"
        # Simple queries should work in both directions
        result_s2t = transpile_query(query, "spark", "trino")
        result_t2s = transpile_query(query, "trino", "spark")
        assert "my_table" in result_s2t
        assert "my_table" in result_t2s


class TestTimezoneInjection:
    """Tests for AT TIME ZONE injection when transpiling Spark → Trino."""

    def test_date_function_gets_timezone(self):
        result = transpile_query("SELECT date(ts) FROM t", "spark", "trino")
        assert "AT_TIMEZONE" in result.upper()
        assert TZ in result

    def test_cast_as_date_gets_timezone(self):
        result = transpile_query("SELECT CAST(ts AS DATE) FROM t", "spark", "trino")
        upper = result.upper()
        assert "AT_TIMEZONE" in upper

    def test_to_date_gets_timezone(self):
        result = transpile_query("SELECT to_date(ts) FROM t", "spark", "trino")
        upper = result.upper()
        assert "AT_TIMEZONE" in upper

    def test_date_trunc_day_gets_timezone(self):
        result = transpile_query("SELECT DATE_TRUNC('day', ts) FROM t", "spark", "trino")
        upper = result.upper()
        assert "AT_TIMEZONE" in upper

    def test_date_trunc_month_gets_timezone(self):
        result = transpile_query("SELECT DATE_TRUNC('month', ts) FROM t", "spark", "trino")
        upper = result.upper()
        assert "AT_TIMEZONE" in upper

    def test_literal_date_not_wrapped(self):
        result = transpile_query("SELECT CAST('2026-01-01' AS DATE) FROM t", "spark", "trino")
        assert "AT_TIMEZONE" not in result.upper()

    def test_already_tz_wrapped_not_double_wrapped(self):
        query = "SELECT CAST(ts AT TIME ZONE 'UTC' AS DATE) FROM t"
        result = transpile_query(query, "spark", "trino")
        # Should contain exactly one AT_TIMEZONE, not two
        assert result.upper().count("AT_TIMEZONE") == 1

    def test_non_date_cast_not_affected(self):
        result = transpile_query("SELECT CAST(x AS INT) FROM t", "spark", "trino")
        assert "AT_TIMEZONE" not in result.upper()

    def test_same_dialect_no_injection(self):
        query = "SELECT date(ts) FROM t"
        result = transpile_query(query, "spark", "spark")
        assert result == query

    def test_trino_to_spark_no_injection(self):
        result = transpile_query("SELECT CAST(ts AS DATE) FROM t", "trino", "spark")
        assert "AT_TIMEZONE" not in result.upper()
        assert "AT TIME ZONE" not in result.upper()

    def test_date_function_wrapped_in_all_clauses(self):
        """date() in SELECT, WHERE, and GROUP BY should each be wrapped."""
        query = (
            "SELECT date(first_completed_date) AS dt, customer_type_rollup, COUNT(*) AS units "
            "FROM analytics.events "
            "WHERE date(first_completed_date) >= date_add(current_date, -364) "
            "GROUP BY date(first_completed_date), customer_type_rollup"
        )
        result = transpile_query(query, "spark", "trino")
        upper = result.upper()
        # All three date(first_completed_date) references should be wrapped
        assert upper.count("AT_TIMEZONE") >= 3

    def test_mixed_casts_only_date_affected(self):
        query = "SELECT CAST(x AS INT), CAST(ts AS DATE), CAST(y AS STRING) FROM t"
        result = transpile_query(query, "spark", "trino")
        upper = result.upper()
        assert upper.count("AT_TIMEZONE") == 1

    def test_where_clause_date_filter(self):
        query = "SELECT * FROM t WHERE date(ts) = '2026-04-01'"
        result = transpile_query(query, "spark", "trino")
        assert "AT_TIMEZONE" in result.upper()

    def test_nested_date_trunc_cast_no_double_wrap(self):
        """DATE_TRUNC wrapping CAST(ts AS DATE) should not double-wrap."""
        query = "SELECT DATE_TRUNC('day', CAST(ts AS DATE)) FROM t"
        result = transpile_query(query, "spark", "trino")
        assert result.upper().count("AT_TIMEZONE") == 1

    def test_nested_date_trunc_to_date_no_double_wrap(self):
        """DATE_TRUNC wrapping to_date(ts) should not double-wrap."""
        query = "SELECT DATE_TRUNC('month', to_date(ts)) FROM t"
        result = transpile_query(query, "spark", "trino")
        assert result.upper().count("AT_TIMEZONE") == 1
