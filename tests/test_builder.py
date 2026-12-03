"""Tests for the SQL query builder."""

import pytest

from pydatalake.sql._builder import build_columns_query, build_table_query


class TestBuildTableQuery:
    """Test build_table_query function."""

    def test_select_all(self):
        """SELECT * with no filters."""
        assert build_table_query("schema.t") == "SELECT * FROM schema.t"

    def test_column_selection(self):
        """Explicit column list."""
        result = build_table_query("schema.t", columns=["id", "name"])
        assert result == "SELECT id, name FROM schema.t"

    def test_equality_filter(self):
        result = build_table_query("schema.t", status="active")
        assert result == "SELECT * FROM schema.t WHERE status = 'active'"

    def test_gt(self):
        result = build_table_query("schema.t", age__gt=25)
        assert result == "SELECT * FROM schema.t WHERE age > 25"

    def test_gte(self):
        result = build_table_query("schema.t", age__gte=25)
        assert result == "SELECT * FROM schema.t WHERE age >= 25"

    def test_lt(self):
        result = build_table_query("schema.t", age__lt=100)
        assert result == "SELECT * FROM schema.t WHERE age < 100"

    def test_lte(self):
        result = build_table_query("schema.t", age__lte=100)
        assert result == "SELECT * FROM schema.t WHERE age <= 100"

    def test_ne(self):
        result = build_table_query("schema.t", status__ne="x")
        assert result == "SELECT * FROM schema.t WHERE status <> 'x'"

    def test_in(self):
        result = build_table_query("schema.t", status__in=["a", "b"])
        assert result == "SELECT * FROM schema.t WHERE status IN ('a', 'b')"

    def test_not_in(self):
        result = build_table_query("schema.t", status__not_in=["c"])
        assert result == "SELECT * FROM schema.t WHERE NOT status IN ('c')"

    def test_like(self):
        result = build_table_query("schema.t", name__like="%john%")
        assert result == "SELECT * FROM schema.t WHERE name LIKE '%john%'"

    def test_is_null_true(self):
        result = build_table_query("schema.t", name__is_null=True)
        assert result == "SELECT * FROM schema.t WHERE name IS NULL"

    def test_is_null_false(self):
        result = build_table_query("schema.t", name__is_null=False)
        assert result == "SELECT * FROM schema.t WHERE NOT name IS NULL"

    def test_none_value_is_null(self):
        result = build_table_query("schema.t", name=None)
        assert result == "SELECT * FROM schema.t WHERE name IS NULL"

    def test_multiple_filters_and(self):
        result = build_table_query("schema.t", age__gte=25, age__lt=100)
        assert "age >= 25" in result
        assert "age < 100" in result
        assert " AND " in result

    def test_column_with_double_underscore_not_operator(self):
        """Column name containing __ that isn't a known operator treated as equality."""
        result = build_table_query("schema.t", col__name="foo")
        assert result == "SELECT * FROM schema.t WHERE col__name = 'foo'"

    def test_empty_table_raises(self):
        with pytest.raises(ValueError, match="table name must not be empty"):
            build_table_query("")

    def test_whitespace_table_raises(self):
        with pytest.raises(ValueError, match="table name must not be empty"):
            build_table_query("   ")

    def test_in_with_non_iterable_raises(self):
        with pytest.raises(ValueError, match="requires an iterable"):
            build_table_query("schema.t", status__in=42)

    def test_in_with_string_raises(self):
        with pytest.raises(ValueError, match="requires an iterable"):
            build_table_query("schema.t", status__in="abc")

    def test_not_in_with_non_iterable_raises(self):
        with pytest.raises(ValueError, match="requires an iterable"):
            build_table_query("schema.t", status__not_in=42)

    def test_columns_with_filters(self):
        result = build_table_query("schema.t", columns=["id"], status="active")
        assert result == "SELECT id FROM schema.t WHERE status = 'active'"

    def test_integer_equality(self):
        result = build_table_query("schema.t", count=5)
        assert result == "SELECT * FROM schema.t WHERE count = 5"


class TestBuildColumnsQuery:
    """Test build_columns_query function."""

    def test_basic_two_part_name(self):
        result = build_columns_query("my_schema.my_table")
        assert "information_schema.columns" in result
        assert "column_name" in result
        assert "'my_schema'" in result
        assert "'my_table'" in result
        assert "ordinal_position" in result

    def test_include_types(self):
        result = build_columns_query("my_schema.my_table", include_types=True)
        assert "data_type" in result
        assert "column_name" in result

    def test_no_types_by_default(self):
        result = build_columns_query("my_schema.my_table")
        assert "data_type" not in result

    def test_three_part_name(self):
        result = build_columns_query("my_catalog.my_schema.my_table")
        assert "'my_catalog'" in result
        assert "'my_schema'" in result
        assert "'my_table'" in result
        assert "table_catalog" in result

    def test_empty_raises(self):
        with pytest.raises(ValueError, match="table name must not be empty"):
            build_columns_query("")

    def test_whitespace_raises(self):
        with pytest.raises(ValueError, match="table name must not be empty"):
            build_columns_query("   ")

    def test_unqualified_name_raises(self):
        with pytest.raises(ValueError, match="fully qualified"):
            build_columns_query("my_table")
