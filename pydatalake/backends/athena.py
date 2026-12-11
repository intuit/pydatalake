from __future__ import annotations

import asyncio
import copy
import logging
from typing import TYPE_CHECKING, Any

import narwhals as nw

if TYPE_CHECKING:
    import boto3

from pydatalake._constants import (
    DEFAULT_AWS_ACCOUNT_ID,
    DEFAULT_AWS_PROFILE,
    DEFAULT_AWS_ROLE,
    DEFAULT_DATA_SOURCE,
    DEFAULT_DATABASE,
    DEFAULT_REGION,
    DEFAULT_WORKGROUP,
)
from pydatalake._internal.connection_status import (
    ATHENA,
    ConnectionStatus,
    save_status,
)
from pydatalake._lazy import install_extras_hint, lazy_import
from pydatalake.auth import is_authenticated, session_profile, validate_credentials
from pydatalake.backends.base import Backend
from pydatalake.exceptions import AuthenticationError

pd = lazy_import("pandas")
boto3 = lazy_import("boto3")
wr = lazy_import("awswrangler")

_logger = logging.getLogger(__name__)


def _require(pkg_proxy: Any, pkg_name: str, extra: str = "athena") -> None:
    """Ensure *pkg_proxy* resolves, re-raising with an install hint.

    Parameters
    ----------
    pkg_proxy : _LazyModule
        A proxy returned by :func:`pydatalake._lazy.lazy_import`.
    pkg_name : str
        Human-readable package name used in the error message.
    extra : str, default "athena"
        The pyproject extra that installs *pkg_name*.

    Raises
    ------
    ImportError
        When the underlying module cannot be imported.
    """
    try:
        pkg_proxy._resolve()
    except ImportError as exc:
        raise ImportError(
            f"{pkg_name} is required for AthenaBackend but is not installed.\n"
            f"{install_extras_hint(extra, 'local')}"
        ) from exc


# Athena type → pandas nullable dtype for get_query_results API fallback.
_ATHENA_TYPE_MAP: dict[str, str] = {
    "bigint": "Int64",
    "integer": "Int32",
    "smallint": "Int16",
    "tinyint": "Int8",
    "double": "Float64",
    "float": "Float32",
    "real": "Float32",
    "decimal": "Float64",
    "boolean": "boolean",
}


def _cast_athena_types(
    df: pd.DataFrame,
    columns: list[str],
    types: list[str],
) -> pd.DataFrame:
    """Best-effort cast of string columns returned by ``get_query_results``."""
    for col, athena_type in zip(columns, types, strict=True):
        base_type = athena_type.split("(")[0].lower()
        if base_type in ("date", "timestamp"):
            try:
                df[col] = pd.to_datetime(df[col], errors="coerce")
            except (ValueError, TypeError):
                _logger.debug("Could not cast column %s to %s", col, athena_type)
        elif base_type == "boolean":
            try:
                df[col] = df[col].map({"true": True, "false": False}).astype("boolean")
            except (ValueError, TypeError):
                _logger.debug("Could not cast column %s to %s", col, athena_type)
        elif base_type in _ATHENA_TYPE_MAP:
            try:
                df[col] = pd.to_numeric(df[col], errors="coerce").astype(
                    _ATHENA_TYPE_MAP[base_type]
                )
            except (ValueError, TypeError):
                _logger.debug("Could not cast column %s to %s", col, athena_type)
    return df


class AthenaBackend(Backend):
    """Backend for executing queries via AWS Athena using awswrangler."""

    name = "athena"
    target_dialect = "trino"

    def __init__(
        self,
        database: str = DEFAULT_DATABASE,
        data_source: str = DEFAULT_DATA_SOURCE,
        workgroup: str = DEFAULT_WORKGROUP,
        aws_profile: str = DEFAULT_AWS_PROFILE,
        region: str = DEFAULT_REGION,
        auto_auth: bool = True,
        aws_account_id: str = DEFAULT_AWS_ACCOUNT_ID,
        aws_role: str = DEFAULT_AWS_ROLE,
        athena_cache_seconds: int | None = None,
        athena_result_reuse_minutes: int | None = None,
        session: boto3.session.Session | None = None,
    ):
        self.database = database
        self.data_source = data_source
        self.workgroup = workgroup
        self.aws_profile = aws_profile
        self.region = region
        self.auto_auth = auto_auth
        self.aws_account_id = aws_account_id
        self.aws_role = aws_role
        self._cache_settings: dict | None = (
            {
                "max_cache_seconds": athena_cache_seconds,
                "max_cache_query_inspections": 50,
            }
            if athena_cache_seconds
            else None
        )
        self._result_reuse_config: dict | None = (
            {
                "ResultReuseByAgeConfiguration": {
                    "Enabled": True,
                    "MaxAgeInMinutes": athena_result_reuse_minutes,
                }
            }
            if athena_result_reuse_minutes
            else None
        )

        _logger.info(
            "AthenaBackend config: database=%s, data_source=%s, workgroup=%s, "
            "aws_profile=%s, region=%s, aws_account_id=%s, aws_role=%s",
            database,
            data_source,
            workgroup,
            aws_profile,
            region,
            aws_account_id,
            aws_role,
        )

        # A caller-supplied session owns its own credentials: use it verbatim and
        # treat auth as externally managed. Only build a session (and require
        # boto3) when none was supplied.
        self._credentials_externally_managed = session is not None
        self.session: boto3.session.Session
        if self._credentials_externally_managed:
            self.session = session
        else:
            _require(boto3, "boto3")
            self.session = boto3.Session(
                region_name=self.region, profile_name=session_profile(self.aws_profile)
            )
        self._cse_kms: bool | None = None

    def _call_validate_credentials(self) -> None:
        try:
            validate_credentials(
                aws_account_id=self.aws_account_id,
                aws_role=self.aws_role,
                aws_profile=self.aws_profile,
            )
            _logger.info("Authentication successful!")
        except Exception as e:
            raise AuthenticationError(f"Failed to authenticate: {e}") from e

    def _check_authentication(self) -> None:
        # Caller-supplied session owns its own credentials — never probe by
        # profile or run a credential refresh on its behalf.
        if self._credentials_externally_managed:
            save_status(ATHENA, ConnectionStatus.connected)
            return
        if not is_authenticated(self.aws_profile):
            if self.auto_auth:
                _logger.info("AWS authentication required. Attempting to authenticate...")
                try:
                    self._call_validate_credentials()
                except AuthenticationError:
                    save_status(ATHENA, ConnectionStatus.failed)
                    raise
            else:
                save_status(ATHENA, ConnectionStatus.failed)
                profile = session_profile(self.aws_profile)
                target = f" for AWS profile '{profile}'" if profile else " with AWS"
                raise AuthenticationError(
                    f"Not authenticated{target}. "
                    "Please run validate_credentials() or set auto_auth=True"
                )
        save_status(ATHENA, ConnectionStatus.connected)

    def _prepare_execute_kwargs(self, boto3_session: Any, kwargs: dict) -> Any:
        """Resolve per-call defaults from instance config."""
        session = self.session if boto3_session is None else boto3_session
        if self._cache_settings and "athena_cache_settings" not in kwargs:
            kwargs["athena_cache_settings"] = self._cache_settings.copy()
        if self._result_reuse_config and "result_reuse_configuration" not in kwargs:
            kwargs["result_reuse_configuration"] = copy.deepcopy(self._result_reuse_config)
        return session

    def _uses_cse_kms(self) -> bool:
        """Return ``True`` if the workgroup encrypts results with CSE_KMS.

        The result is cached for the lifetime of the backend instance.
        Falls back to ``False`` on any error (e.g. missing IAM permissions)
        so that existing non-CSE accounts are never affected.
        """
        if self._cse_kms is not None:
            return self._cse_kms
        try:
            client = self.session.client("athena")
            resp = client.get_work_group(WorkGroup=self.workgroup)
            enc_option = (
                resp.get("WorkGroup", {})
                .get("Configuration", {})
                .get("ResultConfiguration", {})
                .get("EncryptionConfiguration", {})
                .get("EncryptionOption", "")
            )
            self._cse_kms = enc_option == "CSE_KMS"
        except Exception:
            _logger.debug(
                "Could not determine encryption for workgroup %s, assuming non-CSE_KMS",
                self.workgroup,
                exc_info=True,
            )
            self._cse_kms = False
        if self._cse_kms:
            _logger.info(
                "Workgroup %s uses CSE_KMS; queries will use get_query_results API",
                self.workgroup,
            )
        return self._cse_kms

    def _build_exec_kwargs(self, query: str, session: Any, kwargs: dict) -> dict[str, Any]:
        """Build the shared kwargs dict for ``start_query_execution``."""
        exec_kwargs: dict[str, Any] = {
            "sql": query,
            "database": self.database,
            "data_source": self.data_source,
            "workgroup": self.workgroup,
            "boto3_session": session,
            "wait": True,
        }
        for key in (
            "athena_cache_settings",
            "result_reuse_configuration",
            "athena_query_wait_polling_delay",
        ):
            if key in kwargs:
                exec_kwargs[key] = kwargs[key]
        return exec_kwargs

    def _read_via_s3(
        self,
        query: str,
        session: Any,
        pandas_kwargs: dict,
        **kwargs,
    ) -> nw.DataFrame:
        """Run query via ``start_query_execution`` and read the CSV result
        from S3 with custom ``pandas_kwargs`` (forwarded to ``pd.read_csv``).

        This bypasses ``wr.athena.read_sql_query`` which does not forward
        ``pandas_kwargs`` to the underlying CSV reader.
        """
        exec_kwargs = self._build_exec_kwargs(query, session, kwargs)
        response = wr.athena.start_query_execution(**exec_kwargs)
        output_location = response["ResultConfiguration"]["OutputLocation"]
        df = wr.s3.read_csv(path=[output_location], boto3_session=session, **pandas_kwargs)
        return nw.from_native(df)

    def _read_via_api(
        self,
        query: str,
        session: Any,
        **kwargs,
    ) -> nw.DataFrame:
        """Run query and read decrypted results via ``get_query_results``.

        Used when the workgroup encrypts results with CSE_KMS, which
        ``awswrangler`` cannot decrypt from S3.  The Athena API returns
        results already decrypted, paginated at 1 000 rows per page.
        """
        exec_kwargs = self._build_exec_kwargs(query, session, kwargs)
        response = wr.athena.start_query_execution(**exec_kwargs)
        query_execution_id = response["QueryExecutionId"]

        client = session.client("athena")
        rows: list[list[str | None]] = []
        columns: list[str] = []
        column_types: list[str] = []
        next_token: str | None = None
        is_first_page = True

        while True:
            api_kwargs: dict[str, Any] = {"QueryExecutionId": query_execution_id}
            if next_token:
                api_kwargs["NextToken"] = next_token
            page = client.get_query_results(**api_kwargs)

            result_set = page["ResultSet"]
            if is_first_page:
                col_info = result_set["ResultSetMetadata"]["ColumnInfo"]
                columns = [c["Name"] for c in col_info]
                column_types = [c["Type"] for c in col_info]
                # First page's first row is the column header — skip it.
                data_rows = result_set["Rows"][1:]
                is_first_page = False
            else:
                data_rows = result_set["Rows"]

            for row in data_rows:
                rows.append([d.get("VarCharValue") for d in row["Data"]])

            next_token = page.get("NextToken")
            if not next_token:
                break

        df = pd.DataFrame(rows, columns=columns)
        df = _cast_athena_types(df, columns, column_types)
        return nw.from_native(df)

    def execute(self, query: str, boto3_session: Any = None, **kwargs) -> nw.DataFrame:
        _require(wr, "awswrangler")
        self._check_authentication()
        _logger.info("Executing query: %s", query)

        pandas_kw = kwargs.pop("pandas_kwargs", None)
        boto3_session = self._prepare_execute_kwargs(boto3_session, kwargs)

        if self._uses_cse_kms():
            return self._read_via_api(query, boto3_session, **kwargs)

        if pandas_kw is not None:
            return self._read_via_s3(query, boto3_session, pandas_kw, **kwargs)

        ctas_approach = kwargs.pop("ctas_approach", False)
        df = wr.athena.read_sql_query(
            sql=query,
            database=self.database,
            data_source=self.data_source,
            workgroup=self.workgroup,
            boto3_session=boto3_session,
            ctas_approach=ctas_approach,
            **kwargs,
        )
        return nw.from_native(df)

    async def execute_async(self, query: str, boto3_session: Any = None, **kwargs) -> nw.DataFrame:
        _require(wr, "awswrangler")
        self._check_authentication()
        _logger.info("Executing query: %s", query)

        pandas_kw = kwargs.pop("pandas_kwargs", None)
        boto3_session = self._prepare_execute_kwargs(boto3_session, kwargs)

        if self._uses_cse_kms():
            return await asyncio.to_thread(self._read_via_api, query, boto3_session, **kwargs)

        if pandas_kw is not None:
            return await asyncio.to_thread(
                self._read_via_s3, query, boto3_session, pandas_kw, **kwargs
            )

        ctas_approach = kwargs.pop("ctas_approach", False)
        df = await asyncio.to_thread(
            wr.athena.read_sql_query,
            sql=query,
            database=self.database,
            data_source=self.data_source,
            workgroup=self.workgroup,
            boto3_session=boto3_session,
            ctas_approach=ctas_approach,
            **kwargs,
        )
        return nw.from_native(df)

    def columns(self, table: str) -> list[tuple[str, str]]:
        from pydatalake.core._dataframe import to_pandas
        from pydatalake.sql._builder import build_columns_query

        query = build_columns_query(table, include_types=True)
        result = self.execute(query)
        df = to_pandas(result)
        return list(zip(df["column_name"], df["data_type"], strict=True))

    def partition_columns(self, table: str) -> list[str]:
        """Return partition column names from Glue table metadata."""
        from sqlglot import exp

        parsed = exp.to_table(table)
        database = parsed.db
        table_name = parsed.name
        if not database:
            raise ValueError(
                f"Table must be fully qualified as schema.table (got {table!r}). "
                "Example: analytics.my_table"
            )

        self._check_authentication()
        glue = self.session.client("glue")
        resp = glue.get_table(DatabaseName=database, Name=table_name)
        partition_keys = resp["Table"].get("PartitionKeys", [])
        return [pk["Name"] for pk in partition_keys]

    def authenticate(self) -> None:
        self._call_validate_credentials()
