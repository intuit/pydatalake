"""Databricks host-URL normalization (no heavy imports).

Kept dependency-free and separate from :mod:`pydatalake.dbx._oauth` (which
pulls in ``webbrowser`` / ``http.server`` at import time) so the query hot path
— which imports :mod:`pydatalake.dbx._auth` for token resolution and auth-error
classification — does not drag in the interactive-OAuth machinery.
"""

from __future__ import annotations


def _token_cache_host_key(host: str) -> str:
    """Normalize *host* to the ``https://<host>`` key shape used by the token cache.

    The Databricks CLI keys tokens by full URL with an ``https://`` scheme and no
    trailing slash. Reused by the token-cache writer and every reader so lookups
    match. Any existing ``http://`` or ``https://`` scheme is stripped before
    ``https://`` is (re-)applied, so an ``http://`` host does not become an
    invalid ``https://http://…`` URL.

    Parameters
    ----------
    host : str
        Databricks workspace URL or bare hostname.

    Returns
    -------
    str
        The scheme-qualified, trailing-slash-free ``https://<host>`` key.
    """
    host_key = host.strip().rstrip("/")
    host_key = host_key.removeprefix("https://").removeprefix("http://")
    return f"https://{host_key}"
