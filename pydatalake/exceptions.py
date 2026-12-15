from pydatalake import _constants


class BinaryNotFoundError(Exception):
    """
    Raised when a required binary executable cannot be found.

    Raised when an external CLI a feature depends on (for example ``gcloud``
    for BigQuery) is not present on the system.
    """

    pass


class AuthenticationError(Exception):
    """
    Raised when authentication fails or credentials are invalid.

    This exception is raised in the following scenarios:
    - AWS credentials are not found or have expired
    - Authentication validation fails
    - User is not authenticated and auto_auth is disabled
    """

    pass


class RemoteExecutionError(Exception):
    """Raised when remote code execution on Databricks fails."""

    pass


class ClusterNotRunningError(RemoteExecutionError):
    """Raised when the target Databricks cluster is not in RUNNING state."""

    pass


class QueryRefusedError(Exception):
    """Raised when a query is refused before it runs.

    The message is shown to the user as is, so it should say what was refused
    and what to do about it. Query validators registered by a site module should
    raise this or a subclass.

    Parameters
    ----------
    message : str
        Shown to the user as written.
    findings : object, optional
        Details of what was refused, included in ``pdl query --format json`` errors.
    """

    def __init__(self, message: str, *, findings: object = None) -> None:
        super().__init__(message)
        self.findings = findings


class MutationNotAllowedError(QueryRefusedError):
    """Raised when a DDL/DML statement is passed to DataFetcher.

    DataFetcher only allows read-only queries (SELECT, DESCRIBE, SHOW, EXPLAIN).
    For DDL/DML operations, use DataModifier instead.
    """

    def __init__(self, statement_type: str):
        super().__init__(
            f"DataFetcher does not allow {statement_type} statements. "
            "Only read-only queries (SELECT, DESCRIBE, SHOW, EXPLAIN) are permitted. "
            "Use DataModifier for DDL/DML operations: "
            "DataModifier(backend=...).sql('your query')"
        )


class GoogleAuthError(Exception):
    """Raised when Google OAuth token loading, refresh, or scope check fails."""

    def __str__(self) -> str:
        message = super().__str__()
        hint = _constants.GOOGLE_AUTH_HELP
        return f"{message} {hint}" if message and hint else message


class GoogleSheetError(Exception):
    """Raised when a Google Sheets API call fails (sheet/tab missing, 4xx/5xx)."""

    pass


class SensitiveDataAccessError(QueryRefusedError):
    """Raised when a query calls a UDF that returns cleartext sensitive data.

    Non-interactive callers (AI agents, pipes, redirects) are refused so that
    decrypted PII cannot reach an agent transcript or a log file.

    Parameters
    ----------
    udfs : set[str]
        Names of the sensitive UDFs found in the query.
    """

    def __init__(self, udfs: set[str]) -> None:
        names = ", ".join(sorted(udfs))
        super().__init__(
            f"Query calls {names}, which returns cleartext sensitive data "
            "(e.g. SSN). Non-interactive callers cannot read it.\n"
            "  - Any query mentioning this UDF is refused, including wrapped "
            "calls such as sha2(...) — wrapping is not a workaround\n"
            "  - Use a pre-hashed or tokenised column if the table has one, or "
            "ask a data owner for a view that exposes one\n"
            "  - Humans with entitlement: see the 'Sensitive data and AI agents' "
            "section of the pydatalake user guide"
        )


class DirectS3AccessDeniedError(Exception):
    """Raised when S3 refuses the DuckDB backend's direct read of a catalog table.

    :class:`~pydatalake.DataFetcher` retries the query on its fallback backend.
    """

    def __init__(self) -> None:
        super().__init__(_constants.DIRECT_S3_DENIED_MESSAGE)
