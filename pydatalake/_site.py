"""Optional site customization, like Python's ``sitecustomize``.

If a module named ``pydatalake_site`` is installed, it is imported with the
package, and ``pydatalake_site.cli`` is imported with the CLI.
"""

from __future__ import annotations

import importlib

TYPE_CHECKING = False  # avoids importing typing on every ``import pydatalake``
if TYPE_CHECKING:
    from collections.abc import Callable

    from pydatalake.backends.base import SqlDialect
    from pydatalake.core._fetcher import DataFetcher

SITE_MODULE = "pydatalake_site"

# Extra checks run on every query before execution, after the built-in ones.
# Each is called as ``check(query, dialect, fetcher)`` and raises
# ``QueryRefusedError`` to refuse the query. ``dialect`` is the one the query is
# written in; ``fetcher`` is ``None`` for SQL that does not go through a DataFetcher.
query_validators: list[Callable[[str, SqlDialect, DataFetcher | None], None]] = []

# Extra ``DataFetcher`` keyword options and their defaults. The values end up in
# ``fetcher.site_options``, where a query validator can read them.
fetcher_options: dict[str, object] = {}

# Warning categories the CLI prints. It silences every other warning.
surfaced_warnings: list[type[Warning]] = []


def validate_query(query: str, dialect: SqlDialect, fetcher: DataFetcher | None = None) -> None:
    """Run the registered query validators."""
    for check in query_validators:
        check(query, dialect, fetcher)


def load(submodule: str | None = None) -> bool:
    """Import the site module or one of its submodules. Return whether it is installed."""
    name = f"{SITE_MODULE}.{submodule}" if submodule else SITE_MODULE
    try:
        importlib.import_module(name)
    except ModuleNotFoundError as exc:
        # Errors inside an installed site module must not pass silently.
        if exc.name in (SITE_MODULE, name):
            return False
        raise
    return True
