from __future__ import annotations

from typing import Any

import narwhals as nw

from pydatalake.sql._env import is_databricks


def _take_rows(native: Any, n: int) -> Any:
    """Return the first *n* rows of a native DataFrame-like object."""
    if hasattr(native, "head"):
        return native.head(n)
    if hasattr(native, "slice"):
        # PyArrow Table
        return native.slice(0, n)
    return native


def _unwrap_native(df: Any) -> Any:
    """Unwrap a narwhals DataFrame/LazyFrame to its native type.

    For LazyFrame (Spark), accesses the underlying native object directly
    since nw.to_native() may not return the original Spark DataFrame.
    """
    if isinstance(df, nw.LazyFrame):
        # Access the native object stored by narwhals
        inner = df.to_native()
        return inner
    if isinstance(df, nw.DataFrame):
        return df.to_native()
    return df


def to_pandas(df: Any) -> Any:
    """Convert any DataFrame type to pandas.

    Handles narwhals DataFrame, narwhals LazyFrame, pandas DataFrame, and Spark DataFrame.
    Use this before plotting or any operation that requires pandas.

    Parameters
    ----------
    df : narwhals.DataFrame, narwhals.LazyFrame, pandas.DataFrame, or pyspark.sql.DataFrame
        The DataFrame to convert

    Returns
    -------
    pandas.DataFrame
    """
    if isinstance(df, nw.LazyFrame):
        return df.collect().to_pandas()
    if isinstance(df, nw.DataFrame):
        return df.to_pandas()
    if hasattr(df, "toPandas"):
        return df.toPandas()
    return df


def show(df: Any, num_rows: int = 20) -> None:
    """Display a DataFrame in the best available format for the current environment.

    Handles narwhals DataFrame/LazyFrame, pandas, and Spark DataFrames. In Databricks,
    unwraps to the native Spark DF and calls the notebook's built-in ``display()``.
    In Jupyter/IPython, uses rich HTML rendering. In a terminal, prints a text table.

    Parameters
    ----------
    df : narwhals.DataFrame, narwhals.LazyFrame, pandas.DataFrame, or pyspark.sql.DataFrame
        The DataFrame to display
    num_rows : int, default=20
        Maximum number of rows to show (used for terminal and IPython output)
    """
    native = _unwrap_native(df)

    # Databricks: call the notebook's rich display() on the unwrapped native DF.
    # We look it up from IPython's user namespace — that's where DatabricksShell
    # injects it. builtins.display is IPython's generic one and must be avoided.
    if is_databricks():
        _get_databricks_display()(native)
        return

    truncated = _take_rows(native, num_rows)

    # IPython/Jupyter: use rich HTML rendering
    ipython = _get_ipython()
    if ipython is not None:
        from IPython.display import display as ipy_display

        # Convert PyArrow tables to pandas for rich HTML rendering
        if hasattr(truncated, "to_pandas") and not hasattr(truncated, "head"):
            truncated = truncated.to_pandas()
        ipy_display(truncated)
        return

    # Terminal fallback: print text representation
    if hasattr(truncated, "head"):
        # pandas DataFrame — to_string() renders data rows
        print(truncated.to_string())
    elif hasattr(truncated, "to_pandas"):
        # PyArrow Table — to_string() only shows schema, convert for display
        print(truncated.to_pandas().to_string())
    else:
        print(truncated)


def _get_databricks_display() -> Any:
    """Get the Databricks notebook display() from IPython's user namespace.

    ``ipy.user_ns["display"]`` is the DatabricksShell rich table display.
    Safe to use now that our public function is ``show``, not ``display``.
    """
    ipy = _get_ipython()
    if ipy is not None:
        fn = ipy.user_ns.get("display")
        if fn is not None:
            return fn
    raise RuntimeError("Could not find Databricks display()")


def _get_ipython() -> Any:
    """Return the active IPython instance, or None if not in IPython."""
    try:
        from IPython import get_ipython

        return get_ipython()
    except Exception:
        return None


def count(df: nw.LazyFrame | nw.DataFrame) -> int:
    """Return the number of rows in a DataFrame.

    Handles narwhals DataFrame/LazyFrame, pandas DataFrame, and Spark DataFrame.

    Parameters
    ----------
    df : narwhals.DataFrame, narwhals.LazyFrame, pandas.DataFrame, or pyspark.sql.DataFrame
        The DataFrame to count rows of

    Returns
    -------
    int
        Number of rows
    """
    if isinstance(df, nw.LazyFrame):
        return df.collect().shape[0]

    if isinstance(df, nw.DataFrame):
        return df.shape[0]

    # Spark DataFrame
    if hasattr(df, "count") and callable(df.count):
        return df.count()

    # pandas DataFrame
    if hasattr(df, "shape"):
        return df.shape[0]

    raise TypeError(f"Unsupported DataFrame type: {type(df).__name__}")
