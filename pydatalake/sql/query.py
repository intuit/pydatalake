from pydatalake.sql._validate import _ALLOWED_COMMAND_KEYWORDS, _first_keyword


def apply_limit(query: str, limit: int, *, random_sample: bool = False) -> str:
    """
    Apply a row limit to a SQL query.

    When *random_sample* is ``False`` (the default), a plain ``LIMIT`` clause
    is appended (unless one already exists).  When ``True``, the query is
    wrapped in a subquery with ``ORDER BY RAND() LIMIT {limit}`` to return
    a uniform random sample.

    Command statements (``DESCRIBE``, ``SHOW``, ``EXPLAIN``, ``USE``, ``SET``)
    do not accept a ``LIMIT`` clause and are returned unchanged.

    Parameters
    ----------
    query : str
        The SQL query to limit.
    limit : int
        The maximum number of rows to return.
    random_sample : bool, default=False
        If ``True``, return a random sample instead of the first *limit* rows.

    Returns
    -------
    str
        The modified query string.

    Examples
    --------
    >>> apply_limit("SELECT * FROM t", 100)
    'SELECT * FROM t LIMIT 100'
    >>> apply_limit("SELECT * FROM t", 100, random_sample=True)
    'SELECT * FROM (SELECT * FROM t) _t ORDER BY RAND() LIMIT 100'
    >>> apply_limit("DESCRIBE my_table", 100)
    'DESCRIBE my_table'
    """
    if random_sample:
        return f"SELECT * FROM ({query}) _t ORDER BY RAND() LIMIT {limit}"
    if "limit" not in query.lower():
        if _first_keyword(query) in _ALLOWED_COMMAND_KEYWORDS:
            return query
        return " ".join([query, f"LIMIT {limit}"])
    return query
