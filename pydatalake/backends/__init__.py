from pydatalake.backends.base import Backend, NarwhalsFrame, SqlDialect

_LAZY_BACKENDS: dict[str, tuple[str, str]] = {
    "AthenaBackend": ("pydatalake.backends.athena", "AthenaBackend"),
    "SparkBackend": ("pydatalake.backends.spark", "SparkBackend"),
    "DatabricksRemoteBackend": ("pydatalake.backends.dbxremote", "DatabricksRemoteBackend"),
    "DatabricksSQLBackend": ("pydatalake.backends.dbxsql", "DatabricksSQLBackend"),
    "DuckDBBackend": ("pydatalake.backends.duckdb", "DuckDBBackend"),
}

__all__ = ["Backend", "NarwhalsFrame", "SqlDialect", *_LAZY_BACKENDS]


def __getattr__(name: str):
    if name in _LAZY_BACKENDS:
        import importlib

        module_path, attr = _LAZY_BACKENDS[name]
        mod = importlib.import_module(module_path)
        val = getattr(mod, attr)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
