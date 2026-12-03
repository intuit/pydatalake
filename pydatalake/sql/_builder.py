"""Build SELECT queries from table name, columns, and Django-style filters."""

from collections.abc import Iterable

from sqlglot import exp

_OPERATOR_MAP: dict[str, type[exp.Expression]] = {
    "gt": exp.GT,
    "gte": exp.GTE,
    "lt": exp.LT,
    "lte": exp.LTE,
    "ne": exp.NEQ,
}

_KNOWN_SUFFIXES = {*_OPERATOR_MAP, "in", "not_in", "like", "is_null"}


def _parse_filter(key: str, value: object) -> exp.Expression:
    """Convert a single Django-style kwarg into a sqlglot WHERE condition."""
    # Split on last "__" to find operator suffix
    parts = key.rsplit("__", 1)
    if len(parts) == 2 and parts[1] in _KNOWN_SUFFIXES:
        column, suffix = parts
    else:
        column, suffix = key, None

    col = exp.column(column)

    # None value → IS NULL (regardless of suffix)
    if value is None and suffix is None:
        return col.is_(exp.Null())

    if suffix is None:
        # Equality
        return col.eq(exp.convert(value))

    if suffix in _OPERATOR_MAP:
        expr_cls = _OPERATOR_MAP[suffix]
        return expr_cls(this=col, expression=exp.convert(value))

    if suffix in ("in", "not_in"):
        if isinstance(value, str) or not isinstance(value, Iterable):
            raise ValueError(f"Filter '{key}' requires an iterable, got {type(value).__name__}")
        isin = col.isin(*[exp.convert(v) for v in value])
        return exp.Not(this=isin) if suffix == "not_in" else isin

    if suffix == "like":
        return col.like(exp.convert(value))

    if suffix == "is_null":
        return col.is_(exp.Null()) if value else col.is_(exp.Null()).not_()

    raise ValueError(f"Unknown filter operator: '{suffix}'")


def build_table_query(
    table: str,
    columns: list[str] | None = None,
    **filters: object,
) -> str:
    """Build a SELECT query from a table name, optional columns, and Django-style filters.

    Parameters
    ----------
    table : str
        Fully-qualified table name (e.g. ``"schema.my_table"``).
    columns : list[str] or None
        Columns to select. ``None`` selects all (``*``).
    **filters
        Django-style keyword filters. Supported suffixes:
        ``__gt``, ``__gte``, ``__lt``, ``__lte``, ``__ne``,
        ``__in``, ``__not_in``, ``__like``, ``__is_null``.
        A ``None`` value produces ``IS NULL``.

    Returns
    -------
    str
        A dialect-neutral SQL SELECT statement.

    Raises
    ------
    ValueError
        If *table* is empty, an ``__in``/``__not_in`` value is not iterable,
        or an unknown operator suffix is used.

    Examples
    --------
    >>> build_table_query("my_schema.events", columns=["id", "name"], status="active")
    "SELECT id, name FROM my_schema.events WHERE status = 'active'"
    """
    if not table or not table.strip():
        raise ValueError("table name must not be empty")

    select_cols: list[exp.Expression] = (
        [exp.column(c) for c in columns] if columns else [exp.Star()]
    )

    query = exp.select(*select_cols).from_(table)

    for key, value in filters.items():
        query = query.where(_parse_filter(key, value))

    return query.sql()


def build_columns_query(table: str, include_types: bool = False) -> str:
    """Build a query to fetch column names from ``information_schema.columns``.

    Parameters
    ----------
    table : str
        Fully-qualified table name (e.g. ``"schema.my_table"`` or
        ``"catalog.schema.my_table"``).
    include_types : bool, default False
        When ``True``, also select the ``data_type`` column.

    Returns
    -------
    str
        A dialect-neutral SQL SELECT statement.

    Raises
    ------
    ValueError
        If *table* is empty or does not contain at least a schema and table
        component (e.g. bare ``"my_table"`` is rejected).

    Examples
    --------
    >>> build_columns_query("my_schema.events")
    "SELECT column_name FROM information_schema.columns WHERE ..."
    """
    if not table or not table.strip():
        raise ValueError("table name must not be empty")

    parsed = exp.to_table(table)
    table_name = parsed.name
    schema_name = parsed.db

    if not schema_name:
        raise ValueError(
            f"Table must be fully qualified as schema.table (got {table!r}). "
            "Example: analytics.my_table"
        )

    select_cols = [exp.column("column_name")]
    if include_types:
        select_cols.append(exp.column("data_type"))

    query = (
        exp.select(*select_cols)
        .from_("information_schema.columns")
        .where(exp.column("table_schema").eq(exp.convert(schema_name)))
        .where(exp.column("table_name").eq(exp.convert(table_name)))
    )

    catalog_name = parsed.catalog
    if catalog_name:
        query = query.where(exp.column("table_catalog").eq(exp.convert(catalog_name)))

    query = query.order_by("ordinal_position")

    return query.sql()
