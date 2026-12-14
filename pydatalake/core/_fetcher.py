from __future__ import annotations

import asyncio
import logging
import warnings
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import narwhals as nw

if TYPE_CHECKING:
    from collections.abc import Mapping

    import boto3

from pydatalake import _site
from pydatalake._constants import (
    DEFAULT_ATHENA_CACHE_SECONDS,
    DEFAULT_ATHENA_RESULT_REUSE_MINUTES,
    DEFAULT_AWS_ACCOUNT_ID,
    DEFAULT_AWS_PROFILE,
    DEFAULT_AWS_ROLE,
    DEFAULT_BIGQUERY_LOCATION,
    DEFAULT_BIGQUERY_PROJECT,
    DEFAULT_DATA_SOURCE,
    DEFAULT_DATABASE,
    DEFAULT_QUERY_CACHE_SECONDS,
    DEFAULT_REGION,
    DEFAULT_WORKGROUP,
    PACKAGE_NAME,
)
from pydatalake._internal.query_tag import tag_query
from pydatalake.backends._registry import make_backend, supported_backends
from pydatalake.backends.base import Backend, BackendStr, SqlDialect
from pydatalake.dbx._config import get as _dbx_cfg_get
from pydatalake.dbx._config import get_athena_config as _get_athena_config
from pydatalake.dbx._config import get_bigquery_config as _get_bigquery_config
from pydatalake.exceptions import AuthenticationError, DirectS3AccessDeniedError
from pydatalake.sql._builder import build_table_query
from pydatalake.sql._env import is_databricks
from pydatalake.sql._pii import assert_pii_allowed
from pydatalake.sql._transpile import transpile_query
from pydatalake.sql._validate import validate_read_only
from pydatalake.sql.query import apply_limit


class _Unset(Enum):
    """Sentinel for distinguishing 'not provided' from ``None``."""

    UNSET = "UNSET"


_UNSET = _Unset.UNSET

_logger = logging.getLogger(__name__)


def _resolve(explicit: str | _Unset | None, config_val: str | None, default: str) -> str:
    """Resolve a parameter: explicit param > config file > constant default."""
    if explicit is not _UNSET and explicit is not None:
        return explicit
    if config_val is not None:
        return config_val
    return default


def _is_access_denied_error(exc: Exception) -> bool:
    """Check if an exception is an access denied / permission error."""
    if isinstance(exc, DirectS3AccessDeniedError):
        return True
    # botocore.exceptions.ClientError with AccessDenied codes
    error_class = type(exc).__name__
    if error_class == "ClientError":
        error_code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        return error_code in (
            "AccessDeniedException",
            "AccessDenied",
            "UnauthorizedAccess",
        )
    # awswrangler and Athena can wrap errors in various ways
    msg = str(exc).lower()
    return "access denied" in msg or "not authorized" in msg or "permission_denied" in msg


class DataFetcher:
    """
    A class for fetching data from AWS Athena or Spark SQL.

    Auto-detects the environment (local vs Databricks) and uses the appropriate
    backend. Returns narwhals DataFrames for cross-environment compatibility.

    When running locally, if a query fails due to access/permission errors and
    ``fallback_backend`` is set, the query is automatically retried on the
    specified fallback backend.

    All Athena/AWS parameters (``database`` through ``aws_role``) are resolved
    in order: explicit param > ``[athena]`` section in ``~/.pydatalake.toml`` >
    built-in default from ``pydatalake._constants``.

    Parameters
    ----------
    database : str, optional
        The database to query (Athena only). Resolved via config; built-in
        default is ``"analytics"``.
    data_source : str, optional
        The data source identifier (Athena only). Built-in default: ``"AwsDataCatalog"``.
    workgroup : str, optional
        The Athena workgroup (Athena only). Built-in default: ``"primary"``.
    aws_profile : str, optional
        The AWS profile for authentication (Athena only). Built-in default:
        ``"default"``, which uses the standard AWS credential chain.
    region : str, optional
        The AWS region (Athena only). Built-in default: ``"us-west-2"``.
    auto_auth : bool, default=True
        Whether to automatically authenticate if credentials are invalid (Athena only)
    aws_account_id : str, optional
        The AWS account ID to authenticate against (Athena only). Built-in
        default: ``"000000000000"``.
    aws_role : str, optional
        The IAM role to assume during authentication (Athena only). Built-in
        default: ``"my_analyst_role"``.
    session : boto3.Session, optional
        A caller-built boto3 session for headless Athena auth (Athena only). When
        supplied, it is used verbatim and the credential check (STS
        probe + login) is skipped entirely — the caller owns credential
        management (instance role, assume-role, vault-backed refresh, etc.). Pair
        with ``auto_auth=False`` for background jobs. Mutually exclusive with an
        explicit ``aws_profile`` (raises ``ValueError``).
    backend : Backend or "athena" or "bigquery" or "duckdb" or "sparkremote" or \
"sqlwarehouse", default="sqlwarehouse"
        An explicit backend to use.
        In a Databricks environment:
            this parameter is always ignored — native SparkBackend is used regardless.
        Outside Databricks:
            pass ``"athena"`` to use AthenaBackend, ``"bigquery"`` to query Google
            BigQuery, reading project/location from ``[bigquery]`` config
            or the ``bigquery_project``/``bigquery_location`` params, ``"sparkremote"``
            to route queries to a remote Databricks cluster (reads cluster_id/profile/host
            from config or dbx_* params), ``"sqlwarehouse"`` to use a Databricks SQL
            warehouse via ``databricks-sql-connector`` (reads server_hostname/http_path
            from ``[databricks_sql]`` config section), ``"duckdb"`` to read S3 directly
            via DuckDB, or a Backend instance to use it as-is.
    sql_dialect : str, default="spark"
        The SQL dialect the user is writing queries in (e.g. "spark", "trino").
        If set, queries are transpiled to the backend's target dialect before execution.
        If None, no transpilation is performed.
    fallback_backend : Backend or BackendStr, optional (default="sqlwarehouse")
        BackendStr include ("sparkremote", "athena", "sqlwarehouse")
        A fallback backend to use when the primary backend returns access/permission
        errors. Pass a backend string, a ``Backend`` instance, or ``None`` to disable.
        Must not resolve to the same type as the primary backend.
    dbx_cluster_id : str, optional
        Cluster ID for the ``sparkremote`` backend. Overrides env var and
        config file.
    dbx_profile : str, optional
        Databricks CLI profile for the ``sparkremote`` backend. Overrides
        config file.
    dbx_host : str, optional
        Databricks workspace host URL for the ``sparkremote`` backend.
        Passed to ``WorkspaceClient(host=...)``.
    athena_cache_seconds : int or None, default=300
        Enables awswrangler's ``athena_cache_settings`` to reuse cached
        query results within the given TTL (in seconds). Only applies to
        the Athena backend. Pass ``None`` to disable.
    athena_result_reuse_minutes : int or None, default=60
        Enables Athena server-side result reuse. Athena returns results
        from a previous identical execution if they are younger than the
        specified number of minutes. Only applies to the Athena backend.
        Complementary to ``athena_cache_seconds`` (client-side). Pass
        ``None`` to disable.
    query_cache_seconds : int or None, default=300
        Enables a disk-based parquet cache for repeated queries. Results
        are cached keyed by query hash. Only active locally (skipped in
        Databricks). Pass ``None`` to disable. Call :meth:`clear_cache`
        to force fresh results.
    query_cache_dir : str or None, default=None
        Directory for the query cache. Defaults to
        ``$TMPDIR/pydatalake_cache`` (typically ``/tmp/pydatalake_cache``).
    sql_server_hostname : str, optional
        Databricks workspace hostname for the SQL warehouse backend.
        Resolved via config; built-in default is the exploration-prd
        workspace.
    sql_http_path : str, optional
        HTTP path for the SQL warehouse backend. Resolved via config;
        built-in default points to the shared analysts warehouse.
    bigquery_project : str, optional
        GCP project ID for the BigQuery backend. Resolved explicit param >
        ``[bigquery]`` config > built-in default (``"my-gcp-project"``).
    bigquery_location : str, optional
        BigQuery dataset location (e.g. ``"US"``). Resolved explicit param >
        ``[bigquery]`` config > built-in default (``"US"``).
    **site_options
        Options registered by a site module (see the site customization guide).
        Stored in ``site_options``; any other keyword raises ``TypeError``.

    Examples
    --------
    Synchronous usage:

    >>> fetcher = DataFetcher()
    >>> df = fetcher.sql("SELECT * FROM my_table")

    No-SQL table query with filters:

    >>> df = fetcher.table("my_schema.events", columns=["id", "ts"], status="active")

    With SQL transpilation (Spark SQL running locally via Athena):

    >>> fetcher = DataFetcher(sql_dialect="spark")
    >>> df = fetcher.sql("SELECT date_format(ts, 'yyyy-MM-dd') FROM t")

    Asynchronous usage:

    >>> import asyncio
    >>>
    >>> async def main():
    ...     fetcher = DataFetcher()
    ...     df = await fetcher.sql_async("SELECT * FROM my_table")
    ...     return df
    >>>
    >>> df = asyncio.run(main())
    """

    # Class-level default, for instances built without ``__init__``.
    site_options: Mapping[str, Any] = MappingProxyType({})

    def __init__(
        self,
        database: str | _Unset | None = _UNSET,
        data_source: str | _Unset | None = _UNSET,
        workgroup: str | _Unset | None = _UNSET,
        aws_profile: str | _Unset | None = _UNSET,
        region: str | _Unset | None = _UNSET,
        auto_auth: bool = True,
        aws_account_id: str | _Unset | None = _UNSET,
        aws_role: str | _Unset | None = _UNSET,
        backend: Backend | BackendStr = "sqlwarehouse",
        sql_dialect: SqlDialect = "spark",
        fallback_backend: Backend | BackendStr | None = "athena",
        athena_cache_seconds: int | None = DEFAULT_ATHENA_CACHE_SECONDS,
        athena_result_reuse_minutes: int | None = DEFAULT_ATHENA_RESULT_REUSE_MINUTES,
        query_cache_seconds: int | None = DEFAULT_QUERY_CACHE_SECONDS,
        query_cache_dir: str | None = None,
        dbx_cluster_id: str | None = None,
        dbx_profile: str | None = None,
        dbx_host: str | None = None,
        sql_server_hostname: str | None = None,
        sql_http_path: str | None = None,
        bigquery_project: str | None = None,
        bigquery_location: str | None = None,
        *,
        session: boto3.session.Session | None = None,
        **site_options: Any,
    ):
        unknown = site_options.keys() - _site.fetcher_options.keys()
        if unknown:
            raise TypeError(
                f"{type(self).__name__}() got an unexpected keyword argument "
                f"{sorted(unknown)[0]!r}"
            )
        self.site_options = {**_site.fetcher_options, **site_options}

        # Resolve Athena/AWS params: explicit > config file > constant default.
        # Skip config file read in Databricks where Athena params are unused.
        athena_cfg = {} if is_databricks() else _get_athena_config()

        # Databricks-only teams never write an [athena] config section;
        # disable the default athena fallback so it doesn't fail at query time.
        if not athena_cfg.get("aws_account_id") and fallback_backend == "athena":
            _logger.debug("No athena config found — disabling athena fallback")
            fallback_backend = None

        # BigQuery is a separate (GCP) data universe — never fall back to the
        # AWS/Databricks lake. Disable the default athena fallback when bigquery is the
        # chosen primary backend, whether passed as the "bigquery" string or as
        # a Backend instance (identified by its ``name``).
        primary_is_bigquery = backend == "bigquery" or getattr(backend, "name", None) == "bigquery"
        if primary_is_bigquery and fallback_backend == "athena":
            _logger.debug("bigquery backend selected — disabling cross-cloud fallback")
            fallback_backend = None

        self.database = _resolve(database, athena_cfg.get("database"), DEFAULT_DATABASE)
        self.data_source = _resolve(data_source, athena_cfg.get("data_source"), DEFAULT_DATA_SOURCE)
        self.workgroup = _resolve(workgroup, athena_cfg.get("workgroup"), DEFAULT_WORKGROUP)
        # A caller-supplied session owns credentials; an explicit aws_profile would
        # be silently ignored, so reject the ambiguous combination. Check the raw
        # argument (sentinel-aware) so the default profile never trips the guard.
        if session is not None and aws_profile is not _UNSET and aws_profile is not None:
            raise ValueError(
                "Pass either `session` or an explicit `aws_profile`, not both — "
                "an injected session manages its own credentials."
            )
        self.session = session
        self.aws_profile = _resolve(aws_profile, athena_cfg.get("aws_profile"), DEFAULT_AWS_PROFILE)
        self.region = _resolve(region, athena_cfg.get("region"), DEFAULT_REGION)
        self.auto_auth = auto_auth
        self.aws_account_id = _resolve(
            aws_account_id, athena_cfg.get("aws_account_id"), DEFAULT_AWS_ACCOUNT_ID
        )
        self.aws_role = _resolve(aws_role, athena_cfg.get("aws_role"), DEFAULT_AWS_ROLE)
        self.sql_dialect = sql_dialect
        self._fallback_backend_spec = fallback_backend
        self._athena_cache_seconds = athena_cache_seconds
        self._athena_result_reuse_minutes = athena_result_reuse_minutes
        self._query_cache_seconds = query_cache_seconds
        if query_cache_dir is None:
            from pydatalake.core._cache import DEFAULT_CACHE_DIR

            self._query_cache_dir = DEFAULT_CACHE_DIR
        else:
            self._query_cache_dir = query_cache_dir
        self._dbx_cluster_id = dbx_cluster_id
        self._dbx_profile = dbx_profile
        self._dbx_host = dbx_host
        self._sql_server_hostname = sql_server_hostname
        self._sql_http_path = sql_http_path
        bq_cfg = {} if is_databricks() else _get_bigquery_config()
        self._bigquery_project = _resolve(
            bigquery_project, bq_cfg.get("project"), DEFAULT_BIGQUERY_PROJECT
        )
        self._bigquery_location = (
            bigquery_location
            if bigquery_location is not None
            else bq_cfg.get("location", DEFAULT_BIGQUERY_LOCATION)
        )
        self._is_databricks = is_databricks()

        self._backend: Backend = self._init_backend(backend)

        self._fallback_backend: Backend | None = None

        # Package version for query provenance tag
        try:
            from importlib.metadata import version as _pkg_version

            self._version = _pkg_version(PACKAGE_NAME)
        except Exception:
            self._version = ""

        # Execution metadata (set after each query)
        self._last_backend_name: str | None = None
        self._last_cache_hit: bool = False

        # Validate fallback_backend
        if fallback_backend is not None and not self._is_databricks:
            if isinstance(fallback_backend, str):
                if fallback_backend not in supported_backends():
                    raise ValueError(
                        f"Unknown fallback_backend string: {fallback_backend!r}. "
                        f"Supported: {', '.join(sorted(supported_backends()))}"
                    )
                # Resolve primary backend's effective string name
                if isinstance(backend, str):
                    primary_str = backend
                else:
                    primary_str = None  # custom Backend instance — compare by identity
                if primary_str is not None and fallback_backend == primary_str:
                    _logger.warning(
                        "fallback_backend cannot be the same instance as backend. Skipping fallback"
                    )
                    fallback_backend = None
                    self._fallback_backend_spec = None

            elif isinstance(fallback_backend, Backend):
                if fallback_backend is self._backend:
                    raise ValueError("fallback_backend cannot be the same instance as backend")

            if fallback_backend == "sparkremote":
                if not (dbx_cluster_id or _dbx_cfg_get("cluster_id")):
                    _logger.warning(
                        "fallback_backend='sparkremote' but no cluster_id configured. "
                        "Fallback will fail if the primary backend returns access errors. "
                        "Configure with: pydatalake config -c <cluster-id>"
                    )

    def _init_backend(self, backend: Backend | BackendStr) -> Backend:
        """Resolve the *backend* argument to a concrete ``Backend`` instance.

        Databricks runtime always uses :class:`SparkBackend` regardless of
        *backend*.  Outside Databricks, a string is dispatched through
        :func:`pydatalake.backends._registry.make_backend`; a :class:`Backend`
        instance is returned as-is.
        """
        if self._is_databricks:
            from pydatalake.backends.spark import SparkBackend

            return SparkBackend()
        if isinstance(backend, str):
            return make_backend(backend, self)
        return backend

    def _get_fallback_backend(self) -> Backend:
        """Lazily initialize the fallback backend from the stored spec."""
        if self._fallback_backend is None:
            spec = self._fallback_backend_spec
            if isinstance(spec, Backend):
                self._fallback_backend = spec
            elif isinstance(spec, str):
                self._fallback_backend = make_backend(spec, self)
            else:
                raise RuntimeError(f"Cannot initialize fallback backend from spec: {spec!r}")
        return self._fallback_backend

    def _is_retriable_error(self, exc: Exception) -> bool:
        """Return True if exc should trigger a fallback retry."""
        return isinstance(exc, AuthenticationError) or _is_access_denied_error(exc)

    def _should_fallback(self) -> bool:
        """Check if fallback is enabled."""
        return self._fallback_backend_spec is not None

    @property
    def last_backend_name(self) -> str | None:
        """Name of the backend that served the most recent query."""
        return self._last_backend_name

    @property
    def last_cache_hit(self) -> bool:
        """Whether the most recent query was served from disk cache."""
        return self._last_cache_hit

    def _validate_query(self, query: str) -> None:
        """Validate query before execution. Override in subclasses to change validation."""
        validate_read_only(query)
        assert_pii_allowed(query)

    def _prepare_query(
        self,
        query: str,
        limit: int | None,
        *,
        random_sample: bool = False,
        target_dialect: SqlDialect | None = None,
        validate: bool = True,
    ) -> str:
        """Validate, apply limit or random sampling (local only) and optional transpilation.

        When *target_dialect* is ``None`` the primary backend's dialect is used;
        pass the fallback backend's dialect to re-prepare for fallback.
        """
        if validate:
            self._validate_query(query)
            dialect = self.sql_dialect or self._backend.target_dialect
            _site.validate_query(query, dialect, self)
        if random_sample and limit is None:
            raise ValueError("random_sample=True requires a limit (got limit=None)")
        if limit is not None and not self._is_databricks:
            query = apply_limit(query, limit, random_sample=random_sample)
        if target_dialect is None:
            target_dialect = self._backend.target_dialect
        if self.sql_dialect and self.sql_dialect != target_dialect:
            query = transpile_query(query, self.sql_dialect, target_dialect)
        return query

    # ------------------------------------------------------------------
    # Internal execution helpers (shared fallback logic)
    # ------------------------------------------------------------------

    def _use_query_cache(self, random_sample: bool) -> bool:
        """Return True if disk-based query caching should be used."""
        return bool(self._query_cache_seconds) and not random_sample and not self._is_databricks

    def _check_cache(self, prepared: str, use_cache: bool) -> nw.DataFrame | nw.LazyFrame | None:
        """Return a cached result if available, otherwise ``None``."""
        if not use_cache:
            return None
        from pydatalake.core._cache import cache_get

        cached = cache_get(prepared, self._query_cache_seconds, self._query_cache_dir)
        if cached is not None:
            self._last_cache_hit = True
            self._last_backend_name = "cache"
            return nw.from_native(cached)
        return None

    def _cache_store(self, prepared: str, result: nw.DataFrame | nw.LazyFrame) -> None:
        """Attempt to write a query result to the disk cache."""
        from pydatalake.core._cache import cache_set

        try:
            import pyarrow as pa

            native = result.to_native()
            if isinstance(native, pa.Table):
                cache_set(prepared, native, self._query_cache_dir)
            elif hasattr(native, "to_arrow"):
                cache_set(prepared, native.to_arrow(), self._query_cache_dir)
            else:
                pdf = (
                    result.collect().to_pandas()
                    if isinstance(result, nw.LazyFrame)
                    else result.to_pandas()
                )
                cache_set(prepared, pa.Table.from_pandas(pdf), self._query_cache_dir)
        except Exception:
            _logger.debug("Query cache store failed", exc_info=True)

    def _setup_execution(
        self,
        query: str,
        limit: int | None,
        random_sample: bool,
        pandas_kwargs: dict | None,
        kwargs: dict,
    ) -> tuple[str, str, bool, nw.DataFrame | nw.LazyFrame | None]:
        """Shared prelude for sync/async fallback execution.

        Returns ``(prepared, tagged, use_cache, cached_or_none)``. When
        *cached_or_none* is not ``None`` the caller must short-circuit and
        return it directly.
        """
        if pandas_kwargs is not None:
            kwargs["pandas_kwargs"] = pandas_kwargs
        self._last_cache_hit = False
        prepared = self._prepare_query(query, limit, random_sample=random_sample)
        use_cache = self._use_query_cache(random_sample)

        cached = self._check_cache(prepared, use_cache)
        if cached is not None:
            _logger.info("Cache hit — skipping execution")
            return prepared, "", use_cache, cached

        _ver = getattr(self, "_version", "")
        tagged = tag_query(prepared, backend=self._backend.name, version=_ver)
        _logger.info("Executing on %s…", self._backend.name)
        return prepared, tagged, use_cache, None

    def _prepare_fallback(
        self,
        exc: Exception,
        query: str,
        limit: int | None,
        random_sample: bool,
    ) -> tuple[Backend, str] | None:
        """Return ``(fb, fallback_tagged)`` if fallback should run, else ``None``."""
        if not (self._should_fallback() and self._is_retriable_error(exc)):
            return None
        _logger.warning("Primary backend unavailable, falling back: %s", exc)
        fb = self._get_fallback_backend()
        _logger.info("Falling back to %s…", fb.name)
        fallback_query = self._prepare_query(
            query,
            limit,
            random_sample=random_sample,
            target_dialect=fb.target_dialect,
            validate=False,
        )
        _ver = getattr(self, "_version", "")
        fallback_tagged = tag_query(fallback_query, backend=fb.name, version=_ver)
        return fb, fallback_tagged

    @staticmethod
    def _annotate_and_reraise(exc: Exception, fallback_exc: Exception) -> None:
        """Attach fallback failure as a note and re-raise the original *exc*."""
        _logger.error("Fallback backend failed: %s", fallback_exc)
        exc.__notes__ = getattr(exc, "__notes__", []) + [
            f"Fallback backend also failed — {fallback_exc}",
        ]
        raise exc

    def _warn_fallback(self, primary_name: str, fb_name: str, exc: Exception) -> None:
        warnings.warn(
            f"Query fell back from {primary_name!r} to {fb_name!r} due to: {exc}",
            stacklevel=4,
        )

    def _maybe_cache(
        self, prepared: str, result: nw.DataFrame | nw.LazyFrame, use_cache: bool
    ) -> None:
        if use_cache:
            _logger.info("Caching result…")
            self._cache_store(prepared, result)

    def _execute_with_fallback(
        self,
        query: str,
        limit: int | None,
        *,
        random_sample: bool = False,
        pandas_kwargs: dict | None = None,
        **kwargs,
    ) -> nw.DataFrame | nw.LazyFrame:
        """Prepare, execute, and optionally fall back on access-denied errors."""
        prepared, tagged, use_cache, cached = self._setup_execution(
            query, limit, random_sample, pandas_kwargs, kwargs
        )
        if cached is not None:
            return cached

        try:
            result = self._backend.execute(tagged, **kwargs)
            self._last_backend_name = self._backend.name
        except Exception as exc:
            fallback = self._prepare_fallback(exc, query, limit, random_sample)
            if fallback is None:
                raise
            fb, fallback_tagged = fallback
            try:
                result = fb.execute(fallback_tagged, **kwargs)
                self._last_backend_name = fb.name
            except Exception as fallback_exc:
                self._annotate_and_reraise(exc, fallback_exc)
            self._warn_fallback(self._backend.name, fb.name, exc)

        self._maybe_cache(prepared, result, use_cache)
        return result

    async def _execute_with_fallback_async(
        self,
        query: str,
        limit: int | None,
        *,
        random_sample: bool = False,
        pandas_kwargs: dict | None = None,
        **kwargs,
    ) -> nw.DataFrame | nw.LazyFrame:
        """Async variant of :meth:`_execute_with_fallback`."""
        prepared, tagged, use_cache, cached = self._setup_execution(
            query, limit, random_sample, pandas_kwargs, kwargs
        )
        if cached is not None:
            return cached

        try:
            result = await self._backend.execute_async(tagged, **kwargs)
            self._last_backend_name = self._backend.name
        except Exception as exc:
            fallback = self._prepare_fallback(exc, query, limit, random_sample)
            if fallback is None:
                raise
            fb, fallback_tagged = fallback
            try:
                result = await fb.execute_async(fallback_tagged, **kwargs)
                self._last_backend_name = fb.name
            except Exception as fallback_exc:
                self._annotate_and_reraise(exc, fallback_exc)
            self._warn_fallback(self._backend.name, fb.name, exc)

        self._maybe_cache(prepared, result, use_cache)
        return result

    # ------------------------------------------------------------------
    # Public query API
    # ------------------------------------------------------------------

    def sql(
        self,
        query: str,
        limit: int | None = 10000,
        *,
        random_sample: bool = False,
        pandas_kwargs: dict | None = None,
        **kwargs,
    ) -> nw.DataFrame | nw.LazyFrame:
        """Execute a SQL query and return a narwhals DataFrame or LazyFrame.

        Parameters
        ----------
        query : str
            The SQL query to execute.
        limit : int or None, default=10000
            Maximum number of rows to return. Applied only locally (Athena).
            Ignored in Databricks. Pass ``None`` to disable limiting everywhere.
        random_sample : bool, default=False
            When ``True``, return a random sample of ``limit`` rows instead of
            the first ``limit`` rows. Requires ``limit`` to be set. Applied
            only locally (same scope as ``limit``).
        pandas_kwargs : dict or None, default=None
            Keyword arguments forwarded to ``pandas.read_csv`` when reading
            Athena CSV results (``ctas_approach=False``). Useful for
            ``encoding``, ``dtype``, ``na_values``, etc. When provided, the
            Athena backend runs the query via ``start_query_execution`` and
            reads the S3 result with ``awswrangler.s3.read_csv``. Ignored by
            non-Athena backends.
        **kwargs
            Additional keyword arguments passed to the backend.

        Returns
        -------
        narwhals.DataFrame or narwhals.LazyFrame
            Query results.
        """
        return self._execute_with_fallback(
            query, limit, random_sample=random_sample, pandas_kwargs=pandas_kwargs, **kwargs
        )

    async def sql_async(
        self,
        query: str,
        limit: int | None = 10000,
        *,
        random_sample: bool = False,
        pandas_kwargs: dict | None = None,
        **kwargs,
    ) -> nw.DataFrame | nw.LazyFrame:
        """Execute a SQL query asynchronously.

        Parameters
        ----------
        query : str
            The SQL query to execute.
        limit : int or None, default=10000
            Maximum number of rows to return. Applied only locally (Athena).
            Ignored in Databricks. Pass ``None`` to disable limiting everywhere.
        random_sample : bool, default=False
            When ``True``, return a random sample of ``limit`` rows instead of
            the first ``limit`` rows. Requires ``limit`` to be set. Applied
            only locally (same scope as ``limit``).
        pandas_kwargs : dict or None, default=None
            Keyword arguments forwarded to ``pandas.read_csv`` when reading
            Athena CSV results (``ctas_approach=False``). Useful for
            ``encoding``, ``dtype``, ``na_values``, etc. When provided, the
            Athena backend runs the query via ``start_query_execution`` and
            reads the S3 result with ``awswrangler.s3.read_csv``. Ignored by
            non-Athena backends.
        **kwargs
            Additional keyword arguments passed to the backend.

        Returns
        -------
        narwhals.DataFrame or narwhals.LazyFrame
            Query results.
        """
        return await self._execute_with_fallback_async(
            query, limit, random_sample=random_sample, pandas_kwargs=pandas_kwargs, **kwargs
        )

    def table(
        self,
        table: str,
        *,
        columns: list[str] | None = None,
        limit: int | None = 10000,
        random_sample: bool = False,
        pandas_kwargs: dict | None = None,
        **filters,
    ) -> nw.DataFrame | nw.LazyFrame:
        """Query a table without writing SQL.

        Builds a ``SELECT`` statement from *table*, *columns*, and Django-style
        keyword *filters*, then executes it.

        Parameters
        ----------
        table : str
            Fully-qualified table name (e.g. ``"schema.my_table"``).
        columns : list[str] or None
            Columns to select. ``None`` selects all (``*``).
        limit : int or None, default=10000
            Maximum number of rows to return.
        random_sample : bool, default=False
            When ``True``, return a random sample of ``limit`` rows instead of
            the first ``limit`` rows. Requires ``limit`` to be set. Applied
            only locally (same scope as ``limit``).
        pandas_kwargs : dict or None, default=None
            Keyword arguments forwarded to ``pandas.read_csv`` when reading
            Athena CSV results. See :meth:`sql` for details.
        **filters
            Django-style keyword filters.  Supported suffixes:
            ``__gt``, ``__gte``, ``__lt``, ``__lte``, ``__ne``,
            ``__in``, ``__not_in``, ``__like``, ``__is_null``.
            A bare ``None`` value produces ``IS NULL``.

        Returns
        -------
        narwhals.DataFrame or narwhals.LazyFrame
            Query results.
        """
        query = build_table_query(table, columns=columns, **filters)
        return self._execute_with_fallback(
            query, limit, random_sample=random_sample, pandas_kwargs=pandas_kwargs
        )

    async def table_async(
        self,
        table: str,
        *,
        columns: list[str] | None = None,
        limit: int | None = 10000,
        random_sample: bool = False,
        pandas_kwargs: dict | None = None,
        **filters,
    ) -> nw.DataFrame | nw.LazyFrame:
        """Async variant of :meth:`table`.

        Parameters
        ----------
        table : str
            Fully-qualified table name (e.g. ``"schema.my_table"``).
        columns : list[str] or None
            Columns to select. ``None`` selects all (``*``).
        limit : int or None, default=10000
            Maximum number of rows to return.
        random_sample : bool, default=False
            When ``True``, return a random sample of ``limit`` rows instead of
            the first ``limit`` rows. Requires ``limit`` to be set.
        pandas_kwargs : dict or None, default=None
            Keyword arguments forwarded to ``pandas.read_csv`` when reading
            Athena CSV results. See :meth:`sql` for details.
        **filters
            Django-style keyword filters.

        Returns
        -------
        narwhals.DataFrame or narwhals.LazyFrame
            Query results.
        """
        query = build_table_query(table, columns=columns, **filters)
        return await self._execute_with_fallback_async(
            query, limit, random_sample=random_sample, pandas_kwargs=pandas_kwargs
        )

    # ------------------------------------------------------------------
    # Raw S3 parquet (no catalog required)
    # ------------------------------------------------------------------

    def read_parquet(
        self,
        s3_uri: str,
        *,
        columns: list[str] | None = None,
        where: str | None = None,
        limit: int | None = 10000,
    ) -> nw.DataFrame:
        """Read parquet file(s) directly from S3.

        Delegates to the configured backend.  Only the ``duckdb`` backend
        implements this — the ``athena``, ``sqlwarehouse``, and
        ``sparkremote`` backends all need a Hive/Glue catalog entry and
        will raise :class:`NotImplementedError`.

        Construct the fetcher with ``DataFetcher(backend="duckdb")`` to
        enable this method, or use the standalone
        :func:`pydatalake.read_parquet` for one-off reads.

        Parameters
        ----------
        s3_uri : str
            S3 URI or glob (e.g. ``"s3://bucket/path/*.parquet"``).
        columns : list[str] or None, default=None
            Columns to project.  ``None`` selects all.
        where : str or None, default=None
            Optional ``WHERE`` clause body (without the keyword).
        limit : int or None, default=10000
            Row limit.  Pass ``None`` to disable.

        Returns
        -------
        narwhals.DataFrame
            Query result.

        Raises
        ------
        NotImplementedError
            If the configured backend does not support raw S3 parquet
            reads.
        """
        return self._backend.read_parquet(s3_uri, columns=columns, where=where, limit=limit)

    async def read_parquet_async(
        self,
        s3_uri: str,
        *,
        columns: list[str] | None = None,
        where: str | None = None,
        limit: int | None = 10000,
    ) -> nw.DataFrame:
        """Async variant of :meth:`read_parquet`."""
        return await asyncio.to_thread(
            self.read_parquet,
            s3_uri,
            columns=columns,
            where=where,
            limit=limit,
        )

    # ------------------------------------------------------------------
    # Column introspection
    # ------------------------------------------------------------------

    def columns(
        self,
        table: str,
        *,
        include_types: bool = False,
    ) -> list[str] | list[tuple[str, str]]:
        """Return column names (and optionally types) for a table.

        Each backend uses its native metadata query (e.g.
        ``information_schema`` for Trino, ``DESCRIBE TABLE`` for Spark).
        If the primary backend returns zero rows, the fallback backend is
        tried automatically.

        Parameters
        ----------
        table : str
            Fully-qualified table name (e.g. ``"schema.my_table"``).
        include_types : bool, default False
            When ``True``, return ``(name, type)`` tuples instead of bare names.

        Returns
        -------
        list[str] or list[tuple[str, str]]
            Column names, or ``(name, data_type)`` pairs when *include_types*
            is ``True``.
        """
        try:
            result = self._backend.columns(table)
            self._last_backend_name = self._backend.name
        except Exception as exc:
            if self._should_fallback() and self._is_retriable_error(exc):
                _logger.warning("Primary backend columns() failed, falling back: %s", exc)
                result = []
            else:
                raise

        if not result and self._should_fallback():
            fb = self._get_fallback_backend()
            result = fb.columns(table)
            self._last_backend_name = fb.name

        if include_types:
            return result
        return [name for name, _ in result]

    async def columns_async(
        self,
        table: str,
        *,
        include_types: bool = False,
    ) -> list[str] | list[tuple[str, str]]:
        """Async variant of :meth:`columns`."""
        return await asyncio.to_thread(self.columns, table, include_types=include_types)

    def partition_columns(self, table: str) -> list[str]:
        """Return partition column names for a table.

        Each backend uses its native metadata API (e.g. Glue metadata for
        Athena/DuckDB, ``DESCRIBE TABLE`` for Spark-dialect backends).
        If the primary backend fails with a retriable error, the fallback
        backend is tried automatically.

        Parameters
        ----------
        table : str
            Fully-qualified table name (e.g. ``"schema.my_table"``).

        Returns
        -------
        list[str]
            Partition column names in table definition order.
        """
        try:
            result = self._backend.partition_columns(table)
            self._last_backend_name = self._backend.name
        except Exception as exc:
            if self._should_fallback() and self._is_retriable_error(exc):
                _logger.warning("Primary backend partition_columns() failed, falling back: %s", exc)
                fb = self._get_fallback_backend()
                result = fb.partition_columns(table)
                self._last_backend_name = fb.name
            else:
                raise

        return result

    async def partition_columns_async(self, table: str) -> list[str]:
        """Async variant of :meth:`partition_columns`."""
        return await asyncio.to_thread(self.partition_columns, table)

    def list_databases(self) -> list[str]:
        """Return available database (schema) names.

        Backend-dependent and currently implemented only for the ``bigquery``
        backend, where databases map to BigQuery datasets in the configured
        project. If the primary backend fails with a retriable error, the
        fallback backend is tried automatically.

        Returns
        -------
        list[str]
            Database/dataset names.

        Raises
        ------
        NotImplementedError
            If the active backend does not support listing databases.
        AuthenticationError
            If the backend cannot authenticate (e.g. BigQuery ADC missing or
            access denied) and no fallback succeeds.
        """
        try:
            result = self._backend.list_databases()
            self._last_backend_name = self._backend.name
        except Exception as exc:
            if self._should_fallback() and self._is_retriable_error(exc):
                _logger.warning("Primary backend list_databases() failed, falling back: %s", exc)
                fb = self._get_fallback_backend()
                result = fb.list_databases()
                self._last_backend_name = fb.name
            else:
                raise
        return result

    async def list_databases_async(self) -> list[str]:
        """Async variant of :meth:`list_databases`."""
        return await asyncio.to_thread(self.list_databases)

    def list_tables(self, database: str) -> list[str]:
        """Return table names within *database*.

        Backend-dependent and currently implemented only for the ``bigquery``
        backend, where *database* is a BigQuery dataset. If the primary backend
        fails with a retriable error, the fallback backend is tried
        automatically.

        Parameters
        ----------
        database : str
            Database (dataset/schema) name to list tables from.

        Returns
        -------
        list[str]
            Table names within *database*.

        Raises
        ------
        NotImplementedError
            If the active backend does not support listing tables.
        AuthenticationError
            If the backend cannot authenticate (e.g. BigQuery ADC missing or
            access denied) and no fallback succeeds.
        """
        try:
            result = self._backend.list_tables(database)
            self._last_backend_name = self._backend.name
        except Exception as exc:
            if self._should_fallback() and self._is_retriable_error(exc):
                _logger.warning("Primary backend list_tables() failed, falling back: %s", exc)
                fb = self._get_fallback_backend()
                result = fb.list_tables(database)
                self._last_backend_name = fb.name
            else:
                raise
        return result

    async def list_tables_async(self, database: str) -> list[str]:
        """Async variant of :meth:`list_tables`."""
        return await asyncio.to_thread(self.list_tables, database)

    def describe(self, table: str) -> nw.DataFrame | nw.LazyFrame:
        """Return the full raw schema of a table as a DataFrame.

        Unlike :meth:`columns`, this returns every metadata column the backend
        provides (e.g. Databricks: ``col_name``, ``data_type``, ``comment``;
        Athena: ``col_name``, ``data_type``).

        Parameters
        ----------
        table : str
            Fully-qualified table name (e.g. ``"schema.my_table"``).

        Returns
        -------
        narwhals.DataFrame or narwhals.LazyFrame
            Schema result from the backend.
        """
        return self.sql(f"DESCRIBE {table}", limit=None)

    # ------------------------------------------------------------------
    # Deprecated API
    # ------------------------------------------------------------------

    def fetch(
        self,
        query: str,
        limit: int | None = 10000,
        *,
        random_sample: bool = False,
        pandas_kwargs: dict | None = None,
        **kwargs,
    ) -> nw.DataFrame | nw.LazyFrame:
        """Execute a SQL query and return a narwhals DataFrame or LazyFrame.

        .. deprecated::
            Use :meth:`sql` instead.

        Parameters
        ----------
        query : str
            The SQL query to execute.
        limit : int or None, default=10000
            Maximum number of rows to return.
        random_sample : bool, default=False
            When ``True``, return a random sample of ``limit`` rows.
        pandas_kwargs : dict or None, default=None
            See :meth:`sql`.
        **kwargs
            Additional keyword arguments passed to the backend.

        Returns
        -------
        narwhals.DataFrame or narwhals.LazyFrame
            Query results.
        """
        warnings.warn(
            "fetch() is deprecated, use sql() instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.sql(
            query, limit=limit, random_sample=random_sample, pandas_kwargs=pandas_kwargs, **kwargs
        )

    async def fetch_async(
        self,
        query: str,
        limit: int | None = 10000,
        *,
        random_sample: bool = False,
        pandas_kwargs: dict | None = None,
        **kwargs,
    ) -> nw.DataFrame | nw.LazyFrame:
        """Execute a SQL query asynchronously.

        .. deprecated::
            Use :meth:`sql_async` instead.

        Parameters
        ----------
        query : str
            The SQL query to execute.
        limit : int or None, default=10000
            Maximum number of rows to return.
        random_sample : bool, default=False
            When ``True``, return a random sample of ``limit`` rows.
        pandas_kwargs : dict or None, default=None
            See :meth:`sql`.
        **kwargs
            Additional keyword arguments passed to the backend.

        Returns
        -------
        narwhals.DataFrame or narwhals.LazyFrame
            Query results.
        """
        warnings.warn(
            "fetch_async() is deprecated, use sql_async() instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        return await self.sql_async(
            query, limit=limit, random_sample=random_sample, pandas_kwargs=pandas_kwargs, **kwargs
        )

    def clear_cache(self) -> None:
        """Remove all cached query results from disk."""
        from pydatalake.core._cache import cache_clear

        cache_clear(self._query_cache_dir)

    def authenticate(self) -> None:
        """
        Manually trigger authentication for the configured backend.

        Raises
        ------
        AuthenticationError
            If authentication fails
        """
        self._backend.authenticate()
