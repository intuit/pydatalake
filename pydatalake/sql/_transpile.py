from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pydatalake._constants import DEFAULT_SOURCE_TIMEZONE
from pydatalake._lazy import lazy_import
from pydatalake.backends.base import SqlDialect

if TYPE_CHECKING:
    from sqlglot import expressions as exp  # noqa: F401

sqlglot = lazy_import("sqlglot")
if not TYPE_CHECKING:
    exp = lazy_import("sqlglot.expressions")

_logger = logging.getLogger(__name__)


def _is_date_producing(node: exp.Expression) -> bool:
    """Return True if *node* already produces a DATE value."""
    if isinstance(node, (exp.Cast, exp.TryCast)):
        target = node.args.get("to")
        return bool(target and target.this == exp.DataType.Type.DATE)
    return isinstance(node, exp.TsOrDsToDate)


def _should_skip_tz_wrap(inner: exp.Expression) -> bool:
    """Return True if *inner* should NOT be wrapped with ``AT TIME ZONE``."""
    if isinstance(inner, exp.AtTimeZone):
        return True
    if isinstance(inner, exp.Anonymous) and inner.name.upper() == "AT_TIMEZONE":
        return True
    if isinstance(inner, exp.Literal):
        return True
    if isinstance(inner, (exp.CurrentDate, exp.CurrentTimestamp)):
        return True
    if _is_date_producing(inner):
        return True
    return False


def _inject_athena_timezone(
    tree: exp.Expression,
    timezone: str = DEFAULT_SOURCE_TIMEZONE,
) -> exp.Expression:
    """Wrap timestamp arguments of date-truncation nodes with ``AT TIME ZONE``.

    When Spark SQL is transpiled to Trino for Athena execution, functions like
    ``date()``, ``CAST(... AS DATE)``, and ``DATE_TRUNC()`` lose the implicit
    Pacific-Time context that Databricks provides.  This function walks the AST
    and injects ``AT_TIMEZONE(col, '<tz>')`` so Athena truncates at the same
    midnight boundary as Databricks.
    """

    def _wrap_tz(inner: exp.Expression) -> exp.AtTimeZone:
        return exp.AtTimeZone(this=inner, zone=exp.Literal.string(timezone))

    def _transform(node: exp.Expression) -> exp.Expression:
        # CAST(x AS DATE) / TRY_CAST(x AS DATE)
        if isinstance(node, (exp.Cast, exp.TryCast)):
            target_type = node.args.get("to")
            if target_type and target_type.this == exp.DataType.Type.DATE:
                inner = node.this
                if not _should_skip_tz_wrap(inner):
                    node.set("this", _wrap_tz(inner))
            return node

        # to_date(x) — parsed as TsOrDsToDate in Spark dialect
        if isinstance(node, exp.TsOrDsToDate):
            inner = node.this
            if not _should_skip_tz_wrap(inner):
                node.set("this", _wrap_tz(inner))
            return node

        # DATE_TRUNC('day', x)
        if isinstance(node, exp.TimestampTrunc):
            inner = node.this
            if not _should_skip_tz_wrap(inner):
                node.set("this", _wrap_tz(inner))
            return node

        return node

    return tree.transform(_transform)


def transpile_query(query: str, source_dialect: SqlDialect, target_dialect: SqlDialect) -> str:
    """Transpile a SQL query from one dialect to another using sqlglot.

    Parameters
    ----------
    query : str
        The SQL query to transpile
    source_dialect : str
        The dialect the query is written in (e.g. "spark", "trino")
    target_dialect : str
        The dialect to transpile to (e.g. "spark", "trino")

    Returns
    -------
    str
        The transpiled SQL query
    """
    if source_dialect == target_dialect:
        return query

    try:
        if source_dialect == "spark" and target_dialect == "trino":
            tree = sqlglot.parse_one(query, read=source_dialect)
            tree = _inject_athena_timezone(tree)
            transpiled = tree.sql(dialect=target_dialect)
        else:
            results = sqlglot.transpile(query, read=source_dialect, write=target_dialect)
            transpiled = results[0]

        _logger.debug(
            "Transpiled query from %s to %s: %s", source_dialect, target_dialect, transpiled
        )
        return transpiled
    except sqlglot.errors.SqlglotError as e:
        _logger.warning("sqlglot transpilation warning: %s. Returning original query.", e)
        return query
