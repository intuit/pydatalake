"""Optional site customization, like Python's ``sitecustomize``.

If a module named ``pydatalake_site`` is installed, it is imported with the
package, and ``pydatalake_site.cli`` is imported with the CLI.
"""

import importlib

SITE_MODULE = "pydatalake_site"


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
