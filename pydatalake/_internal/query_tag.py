"""Prepend a SQL comment with non-identifying provenance metadata to every query.

The tag lands in ``raw_queries_v2.query_text`` and enables aggregate analytics
(e.g. "what fraction of queries are AI-assisted?") without exposing user
identity.  The ``executed_as_user_name`` column in ``raw_queries_v2`` is
intentionally encrypted — this module does NOT inject any PII.

Disable with the environment variable ``PYDATALAKE_NO_QUERY_TAG=1``.
"""

import logging
import os
import sys
from enum import StrEnum

_logger = logging.getLogger(__name__)


class Caller(StrEnum):
    """Who invoked pydatalake.

    ``HUMAN`` means an interactive TTY session. ``UNKNOWN`` covers every
    non-interactive caller we cannot positively identify — a notebook kernel,
    a cron job, a pipe, an agent we do not have a signature for. Consumers
    that gate on trust must treat ``UNKNOWN`` as untrusted: an unrecognised
    caller is far more likely to be an agent we have not catalogued than a
    human at a keyboard.
    """

    CLAUDE = "claude-code"
    CURSOR = "cursor"
    HUMAN = "human"
    UNKNOWN = "unknown"


def is_interactive() -> bool:
    """Return True when both stdin and stdout are attached to a TTY.

    A Jupyter kernel, a pipe, and a redirect all fail this check, which is
    intentional: those callers cannot be positively identified as a human.
    """
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def is_cursor() -> bool:
    """Return True when the Cursor agent's environment is present."""
    if os.getenv("CURSOR_AGENT"):
        return True

    if os.getenv("CURSOR_AGENT_SOCKET"):
        return True

    if os.getenv("CURSOR_SANDBOX"):
        return True

    return False


def is_claude() -> bool:
    """Return True when Claude Code's environment is present.

    Matches the ``CLAUDE_CODE*`` family rather than one hardcoded name: an
    earlier version looked for a bare ``CLAUDE_CODE`` that Claude Code never
    sets, so callers gating on this silently saw every session as human.
    """
    if os.getenv("CLAUDECODE"):
        return True

    if any(name.startswith("CLAUDE_CODE") for name in os.environ):
        return True

    return False


def detect_caller() -> Caller:
    """Best-effort identification of the caller.

    Agent signatures are checked before the TTY probe, because an agent may
    run in a terminal that passes ``isatty``.
    """
    if is_claude():
        caller = Caller.CLAUDE
    elif is_cursor():
        caller = Caller.CURSOR
    elif is_interactive():
        caller = Caller.HUMAN
    else:
        caller = Caller.UNKNOWN

    # Logged because this decision gates the cleartext-PII guard: when someone
    # asks why a query was (or was not) refused, this line is the answer.
    _logger.debug("Detected caller: %s", caller.value)
    return caller


def build_query_tag(*, backend: str = "", version: str = "") -> str:
    """Build the ``-- pydatalake ...`` comment line.

    Only non-identifying fields are included.  No usernames, emails, or
    other PII — the encrypted user columns in query history are the
    intentional attribution mechanism.

    Parameters
    ----------
    backend : str
        Name of the backend that will execute the query (e.g. ``"sqlwarehouse"``).
    version : str
        pydatalake version string.

    Returns
    -------
    str
        A single-line SQL comment like
        ``-- pydatalake v0.6.1 | caller: claude-code | backend: sqlwarehouse``
    """
    parts = ["pydatalake"]
    if version:
        parts[0] += f" v{version}"
    parts.append(f"caller: {detect_caller().value}")
    if backend:
        parts.append(f"backend: {backend}")
    return "-- " + " | ".join(parts)


def tag_query(query: str, *, backend: str = "", version: str = "") -> str:
    """Prepend the provenance comment to *query* unless opted out.

    Returns the query unchanged if ``PYDATALAKE_NO_QUERY_TAG=1`` is set.
    """
    if os.environ.get("PYDATALAKE_NO_QUERY_TAG") == "1":
        return query
    tag = build_query_tag(backend=backend, version=version)
    return f"{tag}\n{query}"
