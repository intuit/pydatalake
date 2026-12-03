"""DataModifier — DataFetcher subclass that allows DDL/DML queries."""

from pydatalake.core._fetcher import DataFetcher
from pydatalake.sql._pii import assert_pii_allowed


class DataModifier(DataFetcher):
    """Execute DDL/DML queries against the datalake.

    Unlike :class:`DataFetcher`, this class allows mutation statements
    (CREATE, ALTER, DROP, INSERT, UPDATE, DELETE, etc.).

    Use with caution — this bypasses the read-only safety checks that
    prevent accidental data modification.

    Examples
    --------
    >>> from pydatalake import DataModifier
    >>> modifier = DataModifier(backend="sqlwarehouse")
    >>> modifier.sql("CREATE TABLE my_schema.my_table (id INT, name STRING)")
    """

    def _validate_query(self, query: str) -> None:
        """Skip read-only validation, but keep the cleartext-PII guard.

        Mutation statements are the point of this class, so the read-only
        check is dropped. The PII guard is not: a statement such as
        ``CREATE TABLE t AS SELECT decrypt_ssn(ssn) ...`` would persist
        decrypted values to a table that outlives the session, which is a
        worse outcome than reading them once.
        """
        assert_pii_allowed(query)
