"""Detection of SQL calls to UDFs that return cleartext sensitive data.

Many lakes keep sensitive columns encrypted at rest and expose a decryption UDF
(``decrypt_ssn``, ``detokenize``, ...) to entitled callers. Queries calling such
a UDF are refused for non-interactive callers, so decrypted PII cannot reach an
AI agent's transcript.

No UDFs are guarded by default -- the set is deployment-specific. Register your
own by setting the ``PYDATALAKE_SENSITIVE_UDFS`` environment variable to a
comma-separated list of function names::

    export PYDATALAKE_SENSITIVE_UDFS=decrypt_ssn,detokenize_pii

Names are matched case-insensitively on the bare function name, so a qualified
call such as ``sc.decrypt_ssn(...)`` is caught too.
"""

import logging
import os
import re

import sqlglot
from sqlglot import exp

from pydatalake._internal.query_tag import Caller, detect_caller
from pydatalake.exceptions import SensitiveDataAccessError

_logger = logging.getLogger(__name__)

# UDFs whose return value is cleartext sensitive data. Lowercase; matched on the
# bare function name so a qualified call (``sc.decrypt_ssn(...)``) also matches.
SENSITIVE_UDFS_ENV = "PYDATALAKE_SENSITIVE_UDFS"


def sensitive_udfs() -> frozenset[str]:
    """Return the configured sensitive-UDF names, lowercased.

    Read from the ``PYDATALAKE_SENSITIVE_UDFS`` environment variable as a
    comma-separated list. Empty by default: with nothing configured the guard
    is inert, which is the right default for a deployment that does not expose
    decryption UDFs at all.

    Read on every call rather than cached at import, so setting the variable
    later in a process (a notebook, a test) takes effect immediately.
    """
    raw = os.environ.get(SENSITIVE_UDFS_ENV, "")
    return frozenset(name.strip().lower() for name in raw.split(",") if name.strip())


# Escape hatch for entitled humans, including notebook users (a Jupyter kernel's
# stdout is not a TTY). Deliberately absent from the error message so an agent is
# not handed the bypass recipe.
_ALLOW_PII_ENV = "PYDATALAKE_ALLOW_PII"

_COMMENT_RE = re.compile(r"(--[^\n]*(?:\n|$)|/\*.*?\*/)", re.DOTALL)


def _substring_scan(query: str) -> set[str]:
    """Return sensitive UDF names appearing in comment-stripped *query* text.

    Fallback for SQL sqlglot cannot parse. Deliberately fails closed: a false
    positive (the name inside a string literal) is preferable to a silent hole.
    """
    stripped = _COMMENT_RE.sub("", query).lower()
    return {udf for udf in sensitive_udfs() if udf in stripped}


def find_sensitive_udfs(query: str) -> set[str]:
    """Return the names of sensitive UDFs called in *query*.

    Parameters
    ----------
    query : str
        The SQL query to inspect.

    Returns
    -------
    set[str]
        Lowercased UDF names found, empty if none.
    """
    # A call must spell the name; skip the parse otherwise.
    names = sensitive_udfs()
    lowered = query.lower()
    if not any(udf in lowered for udf in names):
        return set()
    try:
        parsed = sqlglot.parse_one(query)
    except sqlglot.errors.SqlglotError:
        _logger.debug("sqlglot parse failed, falling back to substring scan")
        return _substring_scan(query)

    # Defensive: sqlglot.parse_one raises rather than returning None today, so
    # this is unreachable. Kept because the alternative failure mode inside a
    # safety check is an AttributeError on the line below.
    if parsed is None:
        return set()

    called = {node.name.lower() for node in parsed.find_all(exp.Anonymous)}
    return called & names


def is_trusted_caller() -> bool:
    """Return True when the caller may read cleartext sensitive data.

    Only :attr:`~pydatalake._internal.query_tag.Caller.HUMAN` — an interactive
    TTY session with no agent signature — is trusted by default. Every other
    caller is refused, including ``UNKNOWN``: a caller we cannot identify is
    more likely an agent we have no signature for than a human at a keyboard,
    and this control fails closed.

    Two consequences worth knowing:

    - A human in Claude Code's or Cursor's integrated terminal reads as an
      agent, because the agent signature is checked before the TTY probe.
    - A notebook kernel, a cron job, and a piped script are all ``UNKNOWN``
      and therefore refused, since none can be shown to be a human.

    Both are deliberate. The ``PYDATALAKE_ALLOW_PII`` override exists for the
    entitled humans those cases catch.

    Returns
    -------
    bool
        True if cleartext access is permitted.
    """
    if os.getenv(_ALLOW_PII_ENV) == "1":
        return True
    return detect_caller() == Caller.HUMAN


def assert_pii_allowed(query: str) -> None:
    """Raise if *query* exposes cleartext sensitive data to an untrusted caller.

    Parameters
    ----------
    query : str
        The SQL query to check.

    Raises
    ------
    SensitiveDataAccessError
        If the query calls a sensitive UDF and the caller is not trusted.
    """
    if is_trusted_caller():
        return

    found = find_sensitive_udfs(query)
    if found:
        _logger.warning("Refusing query with sensitive UDF(s): %s", sorted(found))
        raise SensitiveDataAccessError(found)
