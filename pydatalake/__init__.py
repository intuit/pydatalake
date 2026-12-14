"""PyDataLake - A Python package for accessing data lake resources."""

import logging

# Configure pydatalake logging to stdout at INFO level.
_logger = logging.getLogger("pydatalake")
_logger.setLevel(logging.INFO)
if not _logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s pydatalake: %(message)s"))
    _logger.addHandler(_handler)

# Suppress noisy AWS/urllib3 loggers that fire on every authenticated request.
_AWS_NOISY_LOGGERS = [
    "botocore.credentials",
    "botocore.utils",
    "botocore.hooks",
    "botocore.loaders",
    "botocore.parsers",
    "botocore.endpoint",
    "urllib3.connectionpool",
]
for _name in _AWS_NOISY_LOGGERS:
    logging.getLogger(_name).setLevel(logging.WARNING)

# Lazy attribute map: name → (module, attribute).
# __all__ is derived from this so the two can never drift apart.
_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "auth_databricks": ("pydatalake.dbx._oauth", "initiate_browser_auth"),
    "DataFetcher": ("pydatalake.core._fetcher", "DataFetcher"),
    "DataModifier": ("pydatalake.core._modifier", "DataModifier"),
    "DataWriter": ("pydatalake.core._writer", "DataWriter"),
    "show": ("pydatalake.core._dataframe", "show"),
    "to_pandas": ("pydatalake.core._dataframe", "to_pandas"),
    "count": ("pydatalake.core._dataframe", "count"),
    "download_artifact": ("pydatalake.core._artifact", "download_artifact"),
    "upload_artifact": ("pydatalake.core._artifact", "upload_artifact"),
    "read_parquet": ("pydatalake.core._s3_parquet", "read_parquet_s3"),
    "read_gsheet": ("pydatalake.gsheet", "read_gsheet"),
    "to_gsheet": ("pydatalake.gsheet", "to_gsheet"),
    "Broadcast": ("pydatalake.compat", "Broadcast"),
    "portable_udf": ("pydatalake.compat", "portable_udf"),
    "portable_apply": ("pydatalake.compat", "portable_apply"),
    "local_to_dbx": ("pydatalake.dbx._convert", "local_to_dbx"),
    "dbx_to_local": ("pydatalake.dbx._convert", "dbx_to_local"),
    "SqlDialect": ("pydatalake.backends.base", "SqlDialect"),
    "MutationNotAllowedError": ("pydatalake.exceptions", "MutationNotAllowedError"),
    "QueryRefusedError": ("pydatalake.exceptions", "QueryRefusedError"),
    "SensitiveDataAccessError": ("pydatalake.exceptions", "SensitiveDataAccessError"),
}

__all__ = ["__version__", *_LAZY_IMPORTS]


def load_ipython_extension(ipython) -> None:
    """Enable ``%load_ext pydatalake`` as an alias for the notebook magics.

    Delegates to :func:`pydatalake.magics.load_ipython_extension`. IPython (and
    the optional ``[notebook]`` extra) is imported lazily here so the base
    package keeps no IPython dependency. ``%load_ext pydatalake.magics`` also
    still works.
    """
    from pydatalake.magics import load_ipython_extension as _load

    _load(ipython)


def __getattr__(name: str) -> object:
    if name == "__version__":
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as _pkg_version

        from pydatalake._constants import PACKAGE_NAME

        try:
            val = _pkg_version(PACKAGE_NAME)
        except PackageNotFoundError:
            val = "0.0.0"
        globals()["__version__"] = val
        return val
    if name in _LAZY_IMPORTS:
        module_path, attr = _LAZY_IMPORTS[name]
        import importlib

        mod = importlib.import_module(module_path)
        val = getattr(mod, attr)
        # Cache on the module so __getattr__ is called only once per name
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Must stay last: the site module may import from this package.
from pydatalake import _site  # noqa: E402

_site.load()
