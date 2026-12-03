"""Cross-environment compatibility helpers for PySpark and local execution.

Provides thin wrappers that let the same function code run in Databricks
(distributed via ``pandas_udf``) and locally (single-machine pandas).

Examples
--------
>>> from pydatalake.compat import Broadcast, portable_apply, portable_udf
>>>
>>> model_bc = Broadcast(my_model)
>>>
>>> @portable_udf(output_schema)
... def predict(*cols):
...     model = model_bc.value
...     X = pd.concat(cols, axis=1)
...     return model.predict(X)
>>>
>>> result = portable_apply(df, predict, input_cols=feature_cols, output_alias="preds")
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Sequence
from typing import Any

from pydatalake._lazy import lazy_import
from pydatalake.sql._env import is_databricks

_pd = lazy_import("pandas")


class Broadcast:
    """Broadcast variable wrapper.

    In Databricks, creates a real ``sc.broadcast()`` for distributed memory.
    Locally, stores the value directly — ``.value`` returns it unchanged.

    Parameters
    ----------
    obj : Any
        The object to broadcast.
    spark_context : optional
        An explicit SparkContext. If ``None`` and running in Databricks,
        the active SparkContext is used automatically.
    """

    def __init__(self, obj: Any, spark_context: Any = None) -> None:
        self._bc: Any = None
        self._raw = obj
        if is_databricks() or spark_context is not None:
            if spark_context is None:
                from pyspark.sql import SparkSession

                spark_context = SparkSession.builder.getOrCreate().sparkContext
            self._bc = spark_context.broadcast(obj)

    @property
    def value(self) -> Any:
        """Return the broadcast value."""
        return self._bc.value if self._bc is not None else self._raw


class _PortableUDFWrapper:
    """Thin marker wrapper for a locally-callable portable UDF."""

    def __init__(self, func: Callable, schema: Any) -> None:
        self._func = func
        self._schema = schema
        functools.update_wrapper(self, func)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._func(*args, **kwargs)


def portable_udf(schema: Any) -> Callable:
    """Decorate a function as a portable pandas UDF.

    In Databricks the function is wrapped with ``pyspark.sql.functions.pandas_udf``
    for distributed execution.  Locally the function remains directly callable
    on pandas Series/DataFrames.

    Parameters
    ----------
    schema : pyspark.sql.types.StructType or str
        The output schema, forwarded to ``pandas_udf`` in Spark.

    Returns
    -------
    Callable
        Decorator that wraps the target function.
    """

    def decorator(func: Callable) -> Callable:
        if is_databricks():
            from pyspark.sql import functions as F

            return F.pandas_udf(schema)(func)  # type: ignore[call-overload]
        return _PortableUDFWrapper(func, schema)

    return decorator


def portable_apply(
    df: Any,
    udf_func: Callable,
    *,
    input_cols: Sequence[str],
    output_alias: str,
    index_cols: Sequence[str] | None = None,
) -> Any:
    """Apply a :func:`portable_udf` to a DataFrame in both environments.

    In Databricks, uses ``df.select(udf_func(*cols).alias(...))``.
    Locally, converts to pandas, calls the function, and returns a
    narwhals DataFrame.

    Parameters
    ----------
    df : DataFrame
        A narwhals, pandas, or Spark DataFrame.
    udf_func : Callable
        A function decorated with :func:`portable_udf`, or any callable
        accepting ``pd.Series`` arguments and returning a ``pd.DataFrame``.
    input_cols : Sequence[str]
        Column names to pass as arguments to the UDF.
    output_alias : str
        Name for the output column (Spark struct alias / local column name).
    index_cols : Sequence[str] or None
        Columns to carry through alongside the UDF output.  If ``None``,
        only the UDF output is returned.

    Returns
    -------
    DataFrame
        A narwhals DataFrame (local) or Spark DataFrame (Databricks).
    """
    if is_databricks():
        from pyspark.sql import functions as F

        cols = [F.col(c) for c in input_cols]
        select_cols = [F.col(c) for c in (index_cols or [])]
        select_cols.append(udf_func(*cols).alias(output_alias))
        return df.select(*select_cols)

    import narwhals as nw

    from pydatalake.core._dataframe import to_pandas

    pdf = to_pandas(df)
    input_series = [pdf[c] for c in input_cols]
    result = udf_func(*input_series)

    # Wrap UDF output under output_alias
    if isinstance(result, _pd.DataFrame):
        alias_col = result.apply(dict, axis=1)
    else:
        alias_col = result

    if index_cols:
        out = pdf[list(index_cols)].copy()
        out[output_alias] = alias_col
    else:
        out = _pd.DataFrame({output_alias: alias_col})

    return nw.from_native(out)
