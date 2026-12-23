"""Backend for executing queries via DuckDB reading S3 directly.

Resolves table references to S3 paths via the AWS Glue catalog, rewrites
SQL to use ``read_parquet()`` or ``delta_scan()``, and executes locally
with DuckDB.  Only requires AWS credentials (no Athena workgroup, no
Databricks auth).

Partitioned parquet tables are queried by targeting the latest partition
and reading a handful of files.  Unpartitioned parquet tables raise
``NotImplementedError`` because the S3 glob is prohibitively slow.
Delta tables work via ``delta_scan()`` which uses the transaction log
for efficient file listing.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
from typing import TYPE_CHECKING, Any

import narwhals as nw
import sqlglot
from sqlglot import exp

from pydatalake import _site
from pydatalake._constants import (
    DEFAULT_AWS_ACCOUNT_ID,
    DEFAULT_AWS_PROFILE,
    DEFAULT_AWS_ROLE,
    DEFAULT_DATABASE,
    DEFAULT_REGION,
)
from pydatalake._lazy import install_extras_hint, lazy_import
from pydatalake.auth import session_profile
from pydatalake.backends._duckdb_conn import open_duckdb_s3_connection
from pydatalake.backends.base import Backend
from pydatalake.exceptions import AuthenticationError, DirectS3AccessDeniedError

if TYPE_CHECKING:
    import duckdb as _duckdb_mod

duckdb = lazy_import("duckdb")
boto3 = lazy_import("boto3")

_logger = logging.getLogger(__name__)

# Maximum parquet files to feed DuckDB for a single query.
_MAX_FILES = 10

# DuckDB httpfs reports "(HTTP 403)"; the delta extension wraps it as "403 Forbidden".
_HTTP_403_RE = re.compile(r"\bHTTP 403\b|\b403 Forbidden\b", re.IGNORECASE)


@dataclasses.dataclass(frozen=True)
class _TableMeta:
    """Cached metadata for a resolved Glue table."""

    location: str
    storage_format: str  # "parquet", "delta", or "iceberg"
    partition_keys: list[str]


def _describe_mismatch(partition: dict, meta: _TableMeta) -> str:
    """Describe a Glue partition whose values do not line up with the partition keys."""
    return f"values {partition['Values']} do not match partition keys {meta.partition_keys}"


class DuckDBBackend(Backend):
    """Backend that queries S3 tables directly via DuckDB.

    Resolves table names through the AWS Glue catalog and rewrites SQL
    so that DuckDB reads Parquet/Delta files from S3.

    Parameters
    ----------
    aws_profile : str
        AWS profile for boto3 session (Glue + S3 access).
    region : str
        AWS region for Glue and S3.
    database : str
        Default Glue database for unqualified table references.
    auto_auth : bool, default True
        Automatically re-check AWS credentials when they expire.
    aws_account_id : str
        AWS account ID used for re-authentication.
    aws_role : str
        IAM role used for re-authentication.
    memory_limit : str or None
        DuckDB memory limit (e.g. ``"4GB"``).  ``None`` uses the default.
    threads : int or None
        DuckDB thread count.  ``None`` uses the default.
    """

    name = "duckdb"
    target_dialect = "duckdb"

    def __init__(
        self,
        aws_profile: str = DEFAULT_AWS_PROFILE,
        region: str = DEFAULT_REGION,
        database: str = DEFAULT_DATABASE,
        auto_auth: bool = True,
        aws_account_id: str = DEFAULT_AWS_ACCOUNT_ID,
        aws_role: str = DEFAULT_AWS_ROLE,
        memory_limit: str | None = None,
        threads: int | None = None,
    ):
        try:
            duckdb.__version__  # noqa: B018 — trigger lazy import to verify availability
        except ImportError:
            raise ImportError(
                "duckdb is required for the DuckDB backend but is not installed.\n"
                f"{install_extras_hint('duckdb', 'local')}"
            ) from None
        try:
            boto3.Session  # noqa: B018 — trigger lazy import to verify availability
        except ImportError:
            raise ImportError(
                "boto3 is required for the DuckDB backend (Glue + S3 access).\n"
                f"{install_extras_hint('duckdb', 'local')}"
            ) from None

        self._aws_profile = aws_profile
        self._region = region
        self._database = database
        self._auto_auth = auto_auth
        self._aws_account_id = aws_account_id
        self._aws_role = aws_role
        self._memory_limit = memory_limit
        self._threads = threads

        self._session = boto3.Session(profile_name=session_profile(aws_profile), region_name=region)
        self._conn: _duckdb_mod.DuckDBPyConnection | None = None
        self._delta_loaded: bool = False
        self._table_meta_cache: dict[str, _TableMeta] = {}
        self._partition_cache: dict[str, list[dict]] = {}
        self._file_cache: dict[str, list[str]] = {}
        self._glue_client: Any = None
        self._s3_client: Any = None

        _logger.info(
            "DuckDBBackend config: database=%s, aws_profile=%s, region=%s",
            database,
            aws_profile,
            region,
        )

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def _get_connection(self) -> _duckdb_mod.DuckDBPyConnection:
        """Lazily create a DuckDB connection with S3 credentials."""
        if self._conn is not None:
            return self._conn

        self._conn = open_duckdb_s3_connection(
            self._session,
            self._region,
            memory_limit=self._memory_limit,
            threads=self._threads,
        )
        return self._conn

    # ------------------------------------------------------------------
    # Glue catalog resolution
    # ------------------------------------------------------------------

    def _glue(self) -> Any:
        if self._glue_client is None:
            self._glue_client = self._session.client("glue")
        return self._glue_client

    def _s3(self) -> Any:
        if self._s3_client is None:
            self._s3_client = self._session.client("s3")
        return self._s3_client

    @staticmethod
    def _is_expired_token_error(exc: Exception) -> bool:
        """Return True if the exception indicates expired AWS credentials."""
        msg = str(exc)
        msg_lower = msg.lower()
        return "ExpiredToken" in msg or ("expired" in msg_lower and "token" in msg_lower)

    @staticmethod
    def _is_s3_access_denied(exc: Exception) -> bool:
        """Return True if *exc* is S3 refusing a read.

        Glue's ``AccessDeniedException`` is excluded: Athena would hit it too.
        """
        if type(exc).__name__ == "ClientError":
            return getattr(exc, "response", {}).get("Error", {}).get("Code") == "AccessDenied"
        return getattr(exc, "status_code", None) == 403 or bool(_HTTP_403_RE.search(str(exc)))

    def _refresh_credentials(self) -> None:
        """Re-verify AWS credentials and refresh all AWS clients and the DuckDB connection."""
        from pydatalake.auth import validate_credentials

        try:
            validate_credentials(
                aws_account_id=self._aws_account_id,
                aws_role=self._aws_role,
                aws_profile=self._aws_profile,
            )
        except Exception as e:
            raise AuthenticationError(f"Failed to re-authenticate: {e}") from e

        # Refresh boto3 session and drop cached clients so they pick up fresh credentials
        self._session = boto3.Session(
            profile_name=session_profile(self._aws_profile), region_name=self._region
        )
        self._glue_client = None
        self._s3_client = None
        # Drop the DuckDB connection so it is rebuilt with fresh S3 credentials
        self.close()
        self._table_meta_cache.clear()
        self._partition_cache.clear()
        self._file_cache.clear()
        _logger.info("AWS credentials refreshed, DuckDB connection will be re-established.")

    def _resolve_table_meta(self, database: str, table: str) -> _TableMeta:
        """Resolve table metadata from Glue.  Cached per ``database.table``."""
        key = f"{database}.{table}"
        if key in self._table_meta_cache:
            return self._table_meta_cache[key]

        resp = self._glue().get_table(DatabaseName=database, Name=table)
        tbl = resp["Table"]
        # Views and some Iceberg tables have no location.
        location = tbl.get("StorageDescriptor", {}).get("Location", "").rstrip("/")
        fmt = self._detect_format(tbl)
        partition_keys = [p["Name"] for p in tbl.get("PartitionKeys", [])]

        meta = _TableMeta(location=location, storage_format=fmt, partition_keys=partition_keys)
        self._table_meta_cache[key] = meta
        _logger.info("Resolved %s (%s)", key, fmt)
        return meta

    @staticmethod
    def _detect_format(glue_table: dict) -> str:
        """Detect storage format from Glue table metadata."""
        params = glue_table.get("Parameters", {})
        provider = params.get("spark.sql.sources.provider", "").lower()
        if provider == "delta":
            return "delta"
        input_fmt = glue_table.get("StorageDescriptor", {}).get("InputFormat", "")
        if "delta" in input_fmt.lower():
            return "delta"
        if params.get("table_type", "").lower() == "iceberg":
            return "iceberg"
        return "parquet"

    @staticmethod
    def _extract_partition_filters(
        parsed: exp.Expression,
        meta: _TableMeta,
        table_alias: str = "",
    ) -> tuple[dict[str, str], bool]:
        """Extract equality filters on partition keys from the WHERE clause.

        Returns ``(filters, has_where)`` where *filters* maps partition
        key names to their literal values and *has_where* indicates
        whether a WHERE clause exists at all.

        Only simple equality is supported.  Range filters, ``IN`` lists,
        ``LIKE`` patterns, etc. are ignored.

        Parameters
        ----------
        parsed
            The enclosing SELECT scope for the table being resolved.
            Typically the ``exp.Select`` that directly contains the table
            reference (found by walking up from the ``exp.Table`` node).
        meta
            Table metadata containing partition key names.
        table_alias
            Optional alias for the table (e.g. ``"t"``).  When set, only
            columns qualified with this alias (``t.partition_date``) or
            unqualified columns are matched.
        """
        where = parsed.find(exp.Where)
        if where is None:
            return {}, False

        pk_lower = {k.lower(): k for k in meta.partition_keys}
        filters: dict[str, str] = {}

        for eq_node in where.find_all(exp.EQ):
            col_node: exp.Column | None = None
            lit_node: exp.Literal | None = None

            if isinstance(eq_node.left, exp.Column) and isinstance(eq_node.right, exp.Literal):
                col_node, lit_node = eq_node.left, eq_node.right
            elif isinstance(eq_node.right, exp.Column) and isinstance(eq_node.left, exp.Literal):
                col_node, lit_node = eq_node.right, eq_node.left

            if col_node is None or lit_node is None:
                continue

            # Alias-aware matching: accept unqualified or matching alias
            if col_node.table and table_alias and col_node.table != table_alias:
                continue

            col_name_lower = col_node.name.lower()
            if col_name_lower in pk_lower:
                original_key = pk_lower[col_name_lower]
                filters[original_key] = lit_node.this

        return filters, True

    @staticmethod
    def _extract_partition_filters_scoped(
        table: exp.Table,
        parsed: exp.Expression,
        meta: _TableMeta,
        table_alias: str = "",
    ) -> tuple[dict[str, str], bool]:
        """Walk up from *table* to find partition filters in the nearest useful scope.

        Tries the enclosing ``SELECT`` first (handles CTEs with inline
        ``WHERE``).  If that yields nothing, continues walking up through
        ``CTE`` / ``Subquery`` boundaries — picking up each boundary's
        alias so that outer ``WHERE`` predicates like
        ``cte.partition_date = '...'`` are matched.  Stops at the first
        scope that contains partition filters.
        """
        alias = table_alias
        any_where = False
        node = table.parent

        while node:
            if isinstance(node, exp.Select):
                filters, has_where = DuckDBBackend._extract_partition_filters(node, meta, alias)
                any_where = any_where or has_where
                if filters:
                    return filters, True
            elif isinstance(node, (exp.CTE, exp.Subquery)):
                alias = node.alias or alias
            node = node.parent

        # Fell through — no partition filter found anywhere in the tree.
        return {}, any_where

    @staticmethod
    def _filter_partitions(
        partitions: list[dict],
        meta: _TableMeta,
        filters: dict[str, str],
        table: str,
    ) -> list[dict]:
        """Filter Glue partitions by matching partition key=value pairs.

        A partition whose value count differs from the table's partition keys
        cannot be matched to a filter, so it is skipped with a warning.
        """
        matched = []
        malformed = []
        for p in partitions:
            if len(p["Values"]) != len(meta.partition_keys):
                malformed.append(p)
                continue
            values = dict(zip(meta.partition_keys, p["Values"], strict=True))
            if all(values.get(k, "").lower() == v.lower() for k, v in filters.items()):
                matched.append(p)
        if malformed:
            _logger.warning(
                "Skipped %d malformed partition(s) of %s, e.g. %s",
                len(malformed),
                table,
                _describe_mismatch(malformed[0], meta),
            )
        return matched

    def _get_all_partitions(self, database: str, table: str) -> list[dict]:
        """Paginate through all Glue partitions for a table.  Cached per table."""
        key = f"{database}.{table}"
        if key in self._partition_cache:
            return self._partition_cache[key]

        glue = self._glue()
        all_partitions: list[dict] = []
        next_token: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "DatabaseName": database,
                "TableName": table,
                "MaxResults": 1000,
            }
            if next_token:
                kwargs["NextToken"] = next_token
            resp = glue.get_partitions(**kwargs)
            all_partitions.extend(resp.get("Partitions", []))
            next_token = resp.get("NextToken")
            if not next_token:
                break
        self._partition_cache[key] = all_partitions
        return all_partitions

    def _resolve_files_for_table(
        self,
        database: str,
        table: str,
        meta: _TableMeta,
        partition_filters: dict[str, str] | None = None,
    ) -> list[str]:
        """Resolve parquet file URIs for a partition of a table.

        When *partition_filters* is provided, filters the partition list
        client-side to find the matching partition.  Otherwise falls back
        to the latest partition.
        """
        cache_key = f"{database}.{table}"
        if partition_filters:
            cache_key += ":" + "&".join(f"{k}={v}" for k, v in sorted(partition_filters.items()))
        if cache_key in self._file_cache:
            return self._file_cache[cache_key]

        all_partitions = self._get_all_partitions(database, table)
        if not all_partitions:
            raise RuntimeError(f"No partitions found for {database}.{table}")

        if partition_filters:
            partitions = self._filter_partitions(
                all_partitions, meta, partition_filters, f"{database}.{table}"
            )
            if not partitions:
                sample_vals = sorted([p["Values"] for p in all_partitions], reverse=True)[:5]
                hint = ", ".join(str(v) for v in sample_vals)
                raise RuntimeError(
                    f"No partitions found for {database}.{table} "
                    f"matching {partition_filters}. "
                    f"Recent partition values: {hint}"
                )
        else:
            partitions = all_partitions

        # Sort descending to get latest (or best match)
        partitions.sort(key=lambda p: p["Values"], reverse=True)
        latest = partitions[0]
        if len(latest["Values"]) != len(meta.partition_keys):
            raise RuntimeError(
                f"Malformed latest partition of {database}.{table}: "
                f"{_describe_mismatch(latest, meta)}. "
                "Filter on a partition key to read another partition."
            )

        # Build candidate S3 prefixes:
        # 1. Constructed from base location + key=value (handles stale sub-partitions)
        # 2. Parent of Glue location (handles case mismatches with extra sub-dirs)
        # 3. Glue partition's own Location
        constructed_parts = [
            f"{k}={v}" for k, v in zip(meta.partition_keys, latest["Values"], strict=True)
        ]
        constructed_prefix = meta.location + "/" + "/".join(constructed_parts)

        glue_loc = latest["StorageDescriptor"]["Location"].rstrip("/")
        candidates = [constructed_prefix]

        glue_suffix = glue_loc.removeprefix(meta.location + "/")
        glue_parts = glue_suffix.split("/")
        if len(glue_parts) > len(meta.partition_keys):
            parent = meta.location + "/" + "/".join(glue_parts[: len(meta.partition_keys)])
            candidates.append(parent)

        candidates.append(glue_loc)

        for candidate in candidates:
            files = self._list_parquet_files(candidate)
            if files:
                self._file_cache[cache_key] = files
                return files

        raise RuntimeError(
            f"No parquet files found for {database}.{table} "
            f"(tried {len(candidates)} candidate prefixes)"
        )

    def _list_parquet_files(self, s3_location: str, max_files: int = _MAX_FILES) -> list[str]:
        """List up to *max_files* parquet files under an S3 prefix (recursive)."""
        path = s3_location.removeprefix("s3://")
        bucket, prefix = path.split("/", 1)
        if not prefix.endswith("/"):
            prefix += "/"

        s3 = self._s3()
        paginator = s3.get_paginator("list_objects_v2")
        files: list[str] = []
        for page in paginator.paginate(
            Bucket=bucket, Prefix=prefix, PaginationConfig={"MaxItems": max_files * 5}
        ):
            for obj in page.get("Contents", []):
                if obj["Key"].endswith(".parquet"):
                    files.append(f"s3://{bucket}/{obj['Key']}")
                    if len(files) >= max_files:
                        return files
        return files

    # ------------------------------------------------------------------
    # SQL rewriting
    # ------------------------------------------------------------------

    def _rewrite_sql(self, query: str) -> str:
        """Rewrite table references in SQL to ``read_parquet()`` or ``delta_scan()``."""
        return self._rewrite_lake_tables(query)[0]

    def _rewrite_lake_tables(self, query: str) -> tuple[str, list[str]]:
        """Rewrite catalog table references and return the tables that were replaced.

        Parses the query with sqlglot, finds all ``exp.Table`` nodes,
        resolves each via Glue, and replaces with the appropriate DuckDB
        table function.
        """
        tables: dict[str, None] = {}  # ordered, distinct
        parsed = sqlglot.parse_one(query, dialect="duckdb")

        # Collect CTE names so we don't try to resolve them as real tables
        cte_names = set()
        for cte in parsed.find_all(exp.CTE):
            if cte.alias:
                cte_names.add(cte.alias)

        for table in list(parsed.find_all(exp.Table)):
            database = table.db
            table_name = table.name

            if not database:
                if not table_name or table_name in cte_names:
                    continue
                # Use default database for unqualified table references
                database = self._database

            meta = self._resolve_table_meta(database, table_name)
            alias = table.alias

            if meta.storage_format == "iceberg":
                # Reading the data files directly would ignore snapshots and deletes.
                raise NotImplementedError(
                    f"DuckDB backend does not support Iceberg tables "
                    f"({database}.{table_name}). Use the 'athena' backend instead."
                )
            if meta.storage_format == "delta":
                replacement = self._make_delta_scan(meta)
            elif meta.partition_keys:
                partition_filters, has_where = self._extract_partition_filters_scoped(
                    table, parsed, meta, alias
                )
                if not partition_filters and has_where:
                    keys = ", ".join(meta.partition_keys)
                    raise ValueError(
                        f"DuckDB backend requires a partition filter for "
                        f"{database}.{table_name} (partitioned by: {keys}). "
                        f"Add an equality filter like: WHERE {meta.partition_keys[0]} = '<value>'"
                    )
                if not partition_filters:
                    self._warn_no_partition_filter(meta, database, table_name)
                files = self._resolve_files_for_table(
                    database, table_name, meta, partition_filters=partition_filters or None
                )
                replacement = self._make_read_parquet(files)
            else:
                raise NotImplementedError(
                    f"DuckDB backend does not support unpartitioned parquet tables "
                    f"({database}.{table_name}). Use 'sqlwarehouse' or 'athena' backend instead."
                )

            if alias:
                replacement = replacement.as_(alias)
            table.replace(replacement)
            tables[f"{database}.{table_name}"] = None

        result = parsed.sql(dialect="duckdb")
        _logger.debug("Rewritten SQL: %s", result)
        return result, list(tables)

    @staticmethod
    def _warn_no_partition_filter(
        meta: _TableMeta,
        database: str,
        table_name: str,
    ) -> None:
        """Emit a warning that the query will default to the latest partition."""
        keys = ", ".join(meta.partition_keys)
        _logger.warning(
            "DuckDB backend reads only the latest partition of %s.%s "
            "(partitioned by: %s). Add a WHERE filter on the partition key "
            "to target a specific partition.",
            database,
            table_name,
            keys,
        )

    @staticmethod
    def _make_delta_scan(meta: _TableMeta) -> exp.Anonymous:
        """Build a ``delta_scan('s3://...')`` expression."""
        return exp.Anonymous(
            this="delta_scan",
            expressions=[exp.Literal.string(meta.location)],
        )

    @staticmethod
    def _make_read_parquet(files: list[str]) -> exp.Anonymous:
        """Build a ``read_parquet([...], union_by_name=true)`` expression."""
        file_array = exp.Array(expressions=[exp.Literal.string(f) for f in files])
        return exp.Anonymous(
            this="read_parquet",
            expressions=[
                file_array,
                exp.Kwarg(
                    this=exp.Column(this="union_by_name"),
                    expression=exp.true(),
                ),
            ],
        )

    # ------------------------------------------------------------------
    # Backend contract
    # ------------------------------------------------------------------

    def execute(self, query: str, **kwargs) -> nw.DataFrame:
        try:
            return self._execute_inner(query)
        except Exception as exc:
            if self._is_expired_token_error(exc):
                if self._auto_auth:
                    _logger.warning("AWS credentials expired. Re-authenticating...")
                    self._refresh_credentials()
                    return self._execute_inner(query)
                raise AuthenticationError(
                    "AWS credentials have expired. "
                    "Run 'pydatalake auth --backend athena' to re-authenticate."
                ) from exc
            raise

    def _execute_inner(self, query: str) -> nw.DataFrame:
        try:
            rewritten, tables = self._rewrite_lake_tables(query)
        except Exception as exc:
            # A failure during the rewrite is always on a catalog table.
            if self._is_s3_access_denied(exc):
                raise DirectS3AccessDeniedError() from exc
            raise
        # Outside the try blocks, so a hook's error is never taken for an S3 denial.
        for table in tables:
            for hook in _site.direct_read_hooks:
                hook(table, self)
        conn = self._get_connection()

        if not self._delta_loaded and "delta_scan" in rewritten.lower():
            conn.install_extension("delta")
            conn.load_extension("delta")
            self._delta_loaded = True

        _logger.info("Executing query: %s", query)
        try:
            arrow_table = conn.execute(rewritten).to_arrow_table()
        except Exception as exc:
            # The query may also read the caller's own S3 paths.
            if tables and self._is_s3_access_denied(exc):
                raise DirectS3AccessDeniedError() from exc
            raise
        return nw.from_native(arrow_table)

    async def execute_async(self, query: str, **kwargs) -> nw.DataFrame:
        return await asyncio.to_thread(self.execute, query, **kwargs)

    def read_parquet(
        self,
        s3_uri: str,
        *,
        columns: list[str] | None = None,
        where: str | None = None,
        limit: int | None = 10000,
    ) -> nw.DataFrame:
        """Read parquet file(s) directly from S3 via this backend's connection.

        Reuses the cached DuckDB connection from :meth:`execute`, so
        repeated calls do not pay the connection-setup cost.
        """
        from pydatalake.core._s3_parquet import run_read_parquet

        return run_read_parquet(
            self._get_connection(),
            s3_uri,
            columns=columns,
            where=where,
            limit=limit,
        )

    def columns(self, table: str) -> list[tuple[str, str]]:
        """Return column metadata from Glue (no DuckDB query needed)."""
        database, table_name = self._parse_qualified_table(table)
        resp = self._glue().get_table(DatabaseName=database, Name=table_name)
        tbl = resp["Table"]

        cols = [(col["Name"], col["Type"]) for col in tbl["StorageDescriptor"]["Columns"]]
        # Include partition keys
        for pk in tbl.get("PartitionKeys", []):
            cols.append((pk["Name"], pk["Type"]))
        return cols

    def partition_columns(self, table: str) -> list[str]:
        """Return partition column names from Glue (no DuckDB query needed)."""
        database, table_name = self._parse_qualified_table(table)
        meta = self._resolve_table_meta(database, table_name)
        return list(meta.partition_keys)

    @staticmethod
    def _parse_qualified_table(table: str) -> tuple[str, str]:
        """Parse and validate a fully-qualified ``database.table`` name."""
        parsed = exp.to_table(table)
        database = parsed.db
        table_name = parsed.name
        if not database:
            raise ValueError(
                f"Table must be fully qualified as schema.table (got {table!r}). "
                "Example: analytics.my_table"
            )
        return database, table_name

    def authenticate(self) -> None:
        """Verify AWS credentials are valid."""
        sts = self._session.client("sts")
        sts.get_caller_identity()
        _logger.debug("AWS credentials valid for profile=%s", self._aws_profile)

    def close(self) -> None:
        """Close the DuckDB connection."""
        if self._conn is not None:
            self._conn.close()
            self._conn = None
            self._delta_loaded = False
