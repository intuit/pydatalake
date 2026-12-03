"""SQL statement validation for read-only enforcement."""

import logging
import re

import sqlglot
from sqlglot import exp

from pydatalake.exceptions import MutationNotAllowedError

_logger = logging.getLogger(__name__)

_ALLOWED_AST_TYPES: set[type[exp.Expression]] = {
    exp.Select,
    exp.Describe,
    exp.Show,  # Defensive: SHOW usually parses as Command, but included for forward-compat
    exp.Use,
    exp.Set,
}

_ALLOWED_COMMAND_KEYWORDS: set[str] = {
    "SHOW",
    "EXPLAIN",
    "DESCRIBE",
    "SET",
    "USE",
}

_ALLOWED_KEYWORDS_FALLBACK: set[str] = _ALLOWED_COMMAND_KEYWORDS | {"SELECT", "WITH"}

# Mutation nodes that must never appear inside an otherwise read-only statement
# (e.g. a data-modifying CTE: "WITH c AS (DELETE ... RETURNING id) SELECT * FROM c").
# The top-level shape check only inspects the outermost node, so these are caught
# by a subtree walk.
_MUTATION_AST_TYPES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
)

_COMMENT_RE = re.compile(r"(--[^\n]*(?:\n|$)|/\*.*?\*/)", re.DOTALL)


def _first_keyword(query: str) -> str:
    """Extract the first non-comment keyword from a SQL string.

    Leading opening parentheses are skipped so a parenthesized query
    (e.g. ``(SELECT 1) UNION (SELECT 2)``) resolves to its inner keyword.
    """
    stripped = _COMMENT_RE.sub("", query).lstrip().lstrip("(").lstrip()
    if not stripped:
        return ""
    return stripped.split()[0].upper()


def _find_nested_mutation(stmt: exp.Expression) -> str | None:
    """Return the name of the first nested mutation node, or None if read-only.

    A statement can pass the top-level shape check yet still carry DDL/DML in a
    subtree — most notably a data-modifying CTE. Walk the whole tree to catch it.
    """
    for node in stmt.walk():
        if node is not stmt and isinstance(node, _MUTATION_AST_TYPES):
            return type(node).__name__.upper()
    return None


def validate_read_only(query: str) -> None:
    """Raise MutationNotAllowedError if query is not a read-only statement.

    Parameters
    ----------
    query : str
        The SQL query to validate.

    Raises
    ------
    MutationNotAllowedError
        If the query contains DDL, DML, or other non-read-only statements.
    """
    if not query.strip():
        raise MutationNotAllowedError("EMPTY")

    try:
        statements = sqlglot.parse(query)
    except sqlglot.errors.SqlglotError:
        _logger.debug("sqlglot parse failed, falling back to keyword check")
        keyword = _first_keyword(query)
        if not keyword or keyword not in _ALLOWED_KEYWORDS_FALLBACK:
            raise MutationNotAllowedError(keyword or "EMPTY") from None
        return

    for stmt in statements:
        if stmt is None:
            continue

        # SELECT / DESCRIBE / SHOW / USE / SET, and set operations (UNION / UNION ALL
        # / INTERSECT / EXCEPT) are read-only by shape. A mutation cannot be a direct
        # operand ("INSERT ... UNION ..." parses as Insert, not SetOperation), but it
        # can hide in a data-modifying CTE, so scan the subtree before allowing it.
        if type(stmt) in _ALLOWED_AST_TYPES or isinstance(stmt, exp.SetOperation):
            nested = _find_nested_mutation(stmt)
            if nested is not None:
                raise MutationNotAllowedError(nested)
            continue

        if isinstance(stmt, exp.Command):
            cmd_keyword = str(stmt.this).upper()
            if cmd_keyword in _ALLOWED_COMMAND_KEYWORDS:
                continue
            raise MutationNotAllowedError(cmd_keyword)

        stmt_type = type(stmt).__name__.upper()
        raise MutationNotAllowedError(stmt_type)
