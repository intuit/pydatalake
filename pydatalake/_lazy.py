"""Lazy import proxy for deferred module and attribute loading.

Use ``lazy_import`` at module level to avoid loading heavy dependencies
(pandas, sqlglot, narwhals, …) until they are actually needed::

    from pydatalake._lazy import lazy_import

    # Defer a whole module:
    pd = lazy_import("pandas")

    # Defer a single name — reads like a normal import:
    DataFetcher = lazy_import("pydatalake.core._fetcher", "DataFetcher")
    to_pandas   = lazy_import("pydatalake.core._dataframe", "to_pandas")

The real import happens transparently on first use::

    df = pd.DataFrame({"a": [1, 2, 3]})   # pandas loaded here
    fetcher = DataFetcher()                 # core._fetcher loaded here
"""

from __future__ import annotations

import importlib
import types
from typing import Any

from pydatalake import _constants


class _LazyModule:
    """Transparent proxy that defers ``importlib.import_module()`` until first use."""

    __slots__ = ("_module_name", "_module")

    def __init__(self, module_name: str) -> None:
        object.__setattr__(self, "_module_name", module_name)
        object.__setattr__(self, "_module", None)

    def _resolve(self) -> types.ModuleType:
        mod = object.__getattribute__(self, "_module")
        if mod is None:
            name = object.__getattribute__(self, "_module_name")
            mod = importlib.import_module(name)
            object.__setattr__(self, "_module", mod)
        return mod

    def __getattr__(self, name: str):
        return getattr(self._resolve(), name)

    def __repr__(self) -> str:
        name = object.__getattribute__(self, "_module_name")
        mod = object.__getattribute__(self, "_module")
        status = "loaded" if mod is not None else "lazy"
        return f"<{status} module {name!r}>"


class _LazyAttr:
    """Proxy for a single attribute from a lazily-loaded module.

    Behaves like the attribute itself — callable, iterable, etc. — but
    defers the module import until first use.  The attribute is always
    looked up fresh from the module so that ``unittest.mock.patch``
    on the source module works transparently.
    """

    __slots__ = ("_module_name", "_attr_name", "_module")

    def __init__(self, module_name: str, attr_name: str) -> None:
        object.__setattr__(self, "_module_name", module_name)
        object.__setattr__(self, "_attr_name", attr_name)
        object.__setattr__(self, "_module", None)

    def _resolve(self) -> Any:
        mod = object.__getattribute__(self, "_module")
        if mod is None:
            mod_name = object.__getattribute__(self, "_module_name")
            mod = importlib.import_module(mod_name)
            object.__setattr__(self, "_module", mod)
        attr_name = object.__getattribute__(self, "_attr_name")
        return getattr(mod, attr_name)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._resolve()(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resolve(), name)

    def __repr__(self) -> str:
        mod_name = object.__getattribute__(self, "_module_name")
        attr = object.__getattribute__(self, "_attr_name")
        mod = object.__getattribute__(self, "_module")
        status = "loaded" if mod is not None else "lazy"
        return f"<{status} {mod_name}.{attr}>"


def lazy_import(module_name: str, attr: str | None = None) -> Any:
    """Defer an import until the returned object is actually used.

    Parameters
    ----------
    module_name : str
        Fully-qualified module name (e.g. ``"pandas"``).
    attr : str, optional
        A single attribute to import from the module
        (e.g. ``"DataFetcher"``).  When given, the returned proxy
        acts like that attribute directly — callable, subscriptable, etc.

    Returns
    -------
    module proxy or attribute proxy
        A transparent stand-in whose first use triggers the real import.
    """
    if attr is not None:
        return _LazyAttr(module_name, attr)
    return _LazyModule(module_name)


def install_extras_hint(*extras: str) -> str:
    """Return a multiline pip install hint for one or more extras."""
    commands = [f'  pip install "{_constants.PACKAGE_NAME}[{extra}]"' for extra in extras]
    return "Install one of these extras:\n" + "\n".join(commands)
