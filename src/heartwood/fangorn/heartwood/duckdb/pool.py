"""Async DuckDB connection pool.

This module provides an AsyncDuckDBPool for executing DuckDB queries
asynchronously with connection pooling and S3 support.
"""

import asyncio
import os
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from threading import Lock
from typing import AsyncGenerator, TypeAlias

import duckdb
import pandas as pd
import pyarrow as pa
from duckdb import DuckDBPyConnection

from fangorn.heartwood.aws.scoped_credentials import ScopedCredentials
from fangorn.heartwood.aws.storage_config import StorageCredentialsConfig
from fangorn.heartwood.aws.workspace_credentials import (
    WorkspaceCredentialProvider,
    get_workspace_credential_provider,
)
from fangorn.heartwood.duckdb.extensions import (
    DEFAULT_EXTENSIONS,
    extension_connect_config,
    extension_directory,
)
from fangorn.heartwood.duckdb.sql import sql_quote
from fangorn.heartwood.duckdb.storage_secret import (
    SCOPED_CONNECT_CONFIG,
    deny_secret_sql,
    prepare_scoped_connection,
    workspace_secret_sql,
)
from fangorn.heartwood.exceptions import ScopedStorageUnavailableError
from fangorn.heartwood.logging import logger


@dataclass
class DuckDBDirs:
    """Directory paths for DuckDB configuration."""

    home: str
    extensions: str
    secrets: str
    temp: str


# Module-level cache for _setup_dirs results, keyed by (home_dir, extension
# directory). Prevents redundant directory creation and global duckdb.sql()
# calls when multiple pool instances share the same directories.
_setup_dirs_cache: dict[tuple[str, str], DuckDBDirs] = {}
_setup_dirs_lock = Lock()


@dataclass
class DuckDBConnection:
    """Wrapper for a DuckDB connection with metadata."""

    conn: DuckDBPyConnection
    created_at: float
    last_used: float
    in_use: bool
    id: str


@dataclass
class S3Config:
    """S3 configuration for DuckDB httpfs extension."""

    region: str | None
    endpoint: str | None
    use_ssl: bool
    ca_cert_file: str | None


class DuckDBResultTypes(StrEnum):
    """Result type options for DuckDB queries."""

    PANDAS = "pandas"
    ARROW = "arrow"
    ITEMS = "items"


ReturnTypes: TypeAlias = pd.DataFrame | pa.Table | list[dict[str, str]]


def _setup_dirs(home_dir: str = "/tmp") -> DuckDBDirs:  # nosec B108
    """Setup DuckDB directories for extensions, secrets, and temp files.

    Results are cached per home_dir so that directory creation and global
    duckdb.sql() calls only happen once per process even when multiple pools
    share the same home directory.

    The extension directory is the local cache (see
    ``fangorn.heartwood.duckdb.extensions``); ``LOAD`` reads it in place.

    Args:
        home_dir: Base directory for DuckDB files

    Returns:
        DuckDBDirs with paths to all directories
    """
    ext_dir = extension_directory(home_dir)
    with _setup_dirs_lock:
        if (home_dir, ext_dir) in _setup_dirs_cache:
            return _setup_dirs_cache[(home_dir, ext_dir)]

        secret_dir = str((Path(home_dir) / ".duckdb/stored_secrets"))
        tmp_directory = str((Path(home_dir) / ".duckdb/.tmp"))

        os.makedirs(ext_dir, exist_ok=True)
        os.makedirs(secret_dir, exist_ok=True)
        os.makedirs(tmp_directory, exist_ok=True)

        duckdb.sql(f"set home_directory='{home_dir}'")
        duckdb.sql(f"set extension_directory='{ext_dir}'")
        duckdb.sql(f"set secret_directory='{secret_dir}'")
        duckdb.sql(f"set temp_directory='{tmp_directory}'")

        dirs = DuckDBDirs(
            home=home_dir,
            extensions=ext_dir,
            secrets=secret_dir,
            temp=tmp_directory,
        )
        _setup_dirs_cache[(home_dir, ext_dir)] = dirs
        return dirs


class AsyncDuckDBPool:
    """Async DuckDB connection pool with spatial and S3 extensions.

    This pool manages DuckDB connections configured for geospatial operations,
    including spatial functions (ST_*), H3 hexagonal indexing, and S3 parquet access.

    By default S3 reads use DuckDB's native credential_chain provider with
    auto-refresh (EKS Pod Identity, EC2 instance profile, local env vars).

    With scoped credentials on (``FANGORN_STORAGE_SCOPED_CREDENTIALS``), a
    connection has no S3 access of its own: each query passes the caller's
    ``workspace_id``, and the query runs with that workspace's read
    credentials (see ``fangorn.heartwood.duckdb.storage_secret``). A query without
    one cannot read S3 at all.

    Example:
        pool = AsyncDuckDBPool(memory_limit_gb=4)
        result = await pool.query(
            "SELECT h3_latlng_to_cell_string(38.9, -77.0, 9) as cell"
        )
        await pool.shutdown()
    """

    def __init__(
        self,
        memory_limit_gb: int = 4,
        pool_size: int = 2,
        thread_limit: int = 2,
        temp_dir_limit_gb: int = 10,
        query_timeout: int = 300,
        queue_wait_time: int = 60,
        extensions: list[str] | None = None,
        s3_region: str | None = None,
        s3_endpoint: str | None = None,
        s3_use_ssl: bool | None = None,
        s3_ca_cert_file: str | None = None,
        home_dir: str = "/tmp",  # nosec B108 - configurable default
        scoped_credentials: bool | None = None,
        credential_provider: WorkspaceCredentialProvider | None = None,
    ):
        """Initialize the DuckDB connection pool.

        Args:
            memory_limit_gb: DuckDB memory limit in GB (default: 4)
            pool_size: Number of connections in the pool (default: 2)
            thread_limit: Number of threads per connection (default: 2)
            temp_dir_limit_gb: Temp directory size limit in GB (default: 10)
            query_timeout: Query timeout in seconds (default: 300)
            queue_wait_time: Time to wait for available connection (default: 60)
            extensions: DuckDB extensions to load (default: spatial, httpfs, aws, h3)
            s3_region: AWS region for S3 access
            s3_endpoint: Custom S3 endpoint (for MinIO, etc.)
            s3_use_ssl: Use TLS for a custom endpoint. When unset, inferred from
                the endpoint scheme; bare custom endpoints remain plaintext for
                backward compatibility.
            s3_ca_cert_file: PEM CA bundle used to verify the custom endpoint.
            home_dir: Base directory for DuckDB files
            scoped_credentials: Read S3 with per-workspace credentials. When
                unset, follows ``FANGORN_STORAGE_SCOPED_CREDENTIALS``.
            credential_provider: Issues the workspace credentials; defaults
                to the process-wide provider.

        Raises:
            ScopedStorageUnavailableError: If scoped credentials are on but no
                credential provider is configured.
        """
        self.memory_limit = memory_limit_gb
        self.pool_size = pool_size
        self.thread_limit = thread_limit
        self.temp_dir_limit = temp_dir_limit_gb
        self.query_timeout = query_timeout
        self.queue_wait_time = queue_wait_time
        self.extensions = extensions or DEFAULT_EXTENSIONS

        self.pool: asyncio.Queue[DuckDBConnection] = asyncio.Queue(maxsize=pool_size)
        self.connections: dict[str, DuckDBConnection] = {}
        self.pool_lock = Lock()

        self.executor = ThreadPoolExecutor(
            max_workers=self.pool_size, thread_name_prefix="duckdb"
        )

        # Preserve the endpoint scheme long enough to infer TLS, then strip it
        # because DuckDB wants only host:port.
        if s3_endpoint:
            endpoint_lower = s3_endpoint.lower()
            if s3_use_ssl is None:
                s3_use_ssl = endpoint_lower.startswith("https://")
            if endpoint_lower.startswith("http://"):
                s3_endpoint = s3_endpoint[len("http://") :]
            elif endpoint_lower.startswith("https://"):
                s3_endpoint = s3_endpoint[len("https://") :]
        elif s3_use_ssl is None:
            s3_use_ssl = True

        self.s3_config = S3Config(
            region=s3_region,
            endpoint=s3_endpoint,
            use_ssl=s3_use_ssl,
            ca_cert_file=s3_ca_cert_file,
        )
        self.dirs = _setup_dirs(home_dir)

        if scoped_credentials is None:
            scoped_credentials = StorageCredentialsConfig().scoped_credentials
        self.scoped_credentials = scoped_credentials
        self._credential_provider = credential_provider
        if scoped_credentials and credential_provider is None:
            self._credential_provider = get_workspace_credential_provider()
            if self._credential_provider is None:
                raise ScopedStorageUnavailableError(
                    "Scoped DuckDB pool needs a workspace credential provider"
                )

        self._initialize_pool()

    def _setup_s3(self, conn: DuckDBPyConnection) -> None:
        """Configure the connection's own S3 access.

        Scoped: none. The ``s3_*`` fallbacks are blanked and the storage
        secret starts denied; each query loads its workspace's credentials.
        Otherwise: DuckDB's credential chain with auto-refresh.
        """
        if self.scoped_credentials:
            prepare_scoped_connection(conn, ca_cert_file=self.s3_config.ca_cert_file)
            return
        parts = [
            "CREATE OR REPLACE SECRET (TYPE s3, PROVIDER credential_chain, REFRESH auto"
        ]
        if self.s3_config.region:
            parts.append(f", REGION '{sql_quote(self.s3_config.region)}'")
        if self.s3_config.endpoint:
            use_ssl = str(self.s3_config.use_ssl).lower()
            parts.append(
                f", ENDPOINT '{sql_quote(self.s3_config.endpoint)}', "
                f"USE_SSL {use_ssl}, "
                "VERIFY_SSL true, URL_STYLE 'path'"
            )
        parts.append(");")
        try:
            if self.s3_config.ca_cert_file:
                ca_cert_file = sql_quote(self.s3_config.ca_cert_file)
                conn.sql(f"SET ca_cert_file='{ca_cert_file}'")
            conn.sql("".join(parts))
        except Exception as e:
            logger.debug(f"S3 credential_chain not available: {e}")

    def _load_extensions(self, conn: DuckDBPyConnection) -> None:
        """Load required extensions into the connection from the local cache.

        Extensions are never downloaded: the connection is opened with
        ``extension_connect_config`` (cache directory, autoinstall off).

        Raises:
            RuntimeError: If an extension is not in the local cache.
        """
        for ext in self.extensions:
            try:
                conn.sql(f"LOAD {ext};")
            except duckdb.Error as e:
                raise RuntimeError(
                    f"DuckDB extension {ext!r} is not in the local extension cache "
                    f"({self.dirs.extensions}). Extensions are baked into the image "
                    "at DUCKDB_EXTENSION_DIR; run where it is set, or populate it "
                    "with packages/infrastructure/scripts/fetch-build-inputs.sh "
                    '--platform <os>/<arch> --out "$DUCKDB_EXTENSION_DIR" '
                    "(docs/deployment/local-development.md)."
                ) from e
            logger.debug(f"Loaded DuckDB extension from cache: {ext}")

    def _connect(self) -> DuckDBPyConnection:
        """Create and configure a new DuckDB connection."""
        config = extension_connect_config(self.dirs.home)
        if self.scoped_credentials:
            config = {**config, **SCOPED_CONNECT_CONFIG}
        conn = duckdb.connect(":memory:", config=config)
        try:
            conn.sql(f"set home_directory='{self.dirs.home}'")
            conn.sql(f"set secret_directory='{self.dirs.secrets}'")
            conn.sql(f"set temp_directory='{self.dirs.temp}'")
            self._load_extensions(conn)
        except Exception:
            conn.close()
            raise

        conn.sql("set enable_progress_bar_print=false")
        conn.sql("set progress_bar_time=0")
        conn.sql(f"set threads={self.thread_limit}")
        conn.sql(f"set memory_limit = '{self.memory_limit}GB'")
        conn.sql(f"set max_temp_directory_size = '{self.temp_dir_limit}GB'")

        self._setup_s3(conn)

        # Enable Iceberg version guessing so DuckDB can read tables written
        # by PyIceberg without requiring version-hint.text shims.
        conn.sql("SET unsafe_enable_version_guessing = true")

        logger.debug(
            f"Configured DuckDB connection: threads={self.thread_limit}, "
            f"memory={self.memory_limit}GB"
        )

        return conn

    def _initialize_pool(self) -> None:
        logger.debug(f"Initializing DuckDB pool with {self.pool_size} connections")

        # A connection that cannot be configured (e.g. an extension missing from
        # the cache) fails construction: an empty pool would only surface later
        # as a queue-wait timeout on every query. The caller never receives the
        # half-built pool, so release what it holds before re-raising.
        try:
            for i in range(self.pool_size):
                conn = self._connect()
                conn_id = f"conn_{i}_{int(time.time())}"
                current_time = time.time()

                conn_info = DuckDBConnection(
                    conn=conn,
                    created_at=current_time,
                    last_used=current_time,
                    in_use=False,
                    id=conn_id,
                )

                with self.pool_lock:
                    self.connections[conn_id] = conn_info
                    self.pool.put_nowait(conn_info)
        except Exception:
            self._close_all()
            raise

    @asynccontextmanager
    async def get_conn(self) -> AsyncGenerator[DuckDBPyConnection, None]:
        """Get a connection from the pool."""
        conn_info = None
        try:
            conn_info = await asyncio.wait_for(
                self.pool.get(), timeout=self.queue_wait_time
            )

            with self.pool_lock:
                conn_info.in_use = True
                conn_info.last_used = time.time()

            yield conn_info.conn

        except asyncio.TimeoutError as e:
            raise TimeoutError("No available connections in pool") from e

        finally:
            if conn_info:
                with self.pool_lock:
                    conn_info.in_use = False
                    conn_info.last_used = time.time()

                await self.pool.put(conn_info)

    def _workspace_secret(self, credentials: ScopedCredentials) -> str:
        return workspace_secret_sql(
            credentials,
            region=self.s3_config.region,
            endpoint=self.s3_config.endpoint,
            use_ssl=self.s3_config.use_ssl,
        )

    def _run_scoped(
        self,
        conn: DuckDBPyConnection,
        credentials: ScopedCredentials | None,
        run: Callable[[], ReturnTypes],
    ) -> ReturnTypes:
        """Run ``run`` with the workspace's credentials loaded, then deny again.

        The connection is held exclusively for the call, so no other query
        sees the workspace's secret.
        """
        if credentials is None:
            return run()
        conn.execute(self._workspace_secret(credentials))
        try:
            return run()
        finally:
            conn.execute(deny_secret_sql())

    async def _run_on_connection(
        self,
        conn: DuckDBPyConnection,
        sync_fn: Callable[..., ReturnTypes],
        *args: object,
    ) -> ReturnTypes:
        """Run ``sync_fn(conn, *args)`` on the executor, bounded by the timeout.

        If the query times out or the caller is cancelled, the query is
        interrupted and its thread is awaited before this returns. The caller
        releases the connection only after that, so the next query never gets
        a connection that a finished-looking query is still using: with scoped
        credentials, its thread restores the deny secret before it ends.

        Raises:
            asyncio.TimeoutError: The query ran past ``query_timeout``.
        """
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(self.executor, sync_fn, conn, *args)
        try:
            return await asyncio.wait_for(
                asyncio.shield(future), timeout=self.query_timeout
            )
        except (asyncio.TimeoutError, asyncio.CancelledError):
            conn.interrupt()
            with suppress(Exception):
                await future
            raise

    async def _credentials_for(
        self, workspace_id: str | None
    ) -> ScopedCredentials | None:
        """The workspace's credentials, or None when the pool is unscoped.

        Raises:
            ScopedStorageUnavailableError: Scoped and no workspace was given.
        """
        if not self.scoped_credentials:
            return None
        if not workspace_id:
            raise ScopedStorageUnavailableError(
                "A scoped DuckDB query needs the caller's workspace"
            )
        assert self._credential_provider is not None  # nosec B101 - set in __init__
        return await self._credential_provider.get(workspace_id)

    def _query_sync(
        self,
        conn: DuckDBPyConnection,
        sql: str,
        params: dict | list | None = None,
        result_type: DuckDBResultTypes = DuckDBResultTypes.PANDAS,
        credentials: ScopedCredentials | None = None,
    ) -> ReturnTypes:
        return self._run_scoped(
            conn,
            credentials,
            lambda: self._execute_sync(conn, sql, params, result_type),
        )

    def _execute_sync(
        self,
        conn: DuckDBPyConnection,
        sql: str,
        params: dict | list | None,
        result_type: DuckDBResultTypes,
    ) -> ReturnTypes:
        if params:
            logger.trace(f"Executing query with params: {params}")
            result = conn.execute(sql, params)
        else:
            logger.trace("Executing query")
            result = conn.execute(sql)

        match result_type:
            case DuckDBResultTypes.PANDAS:
                return result.df()
            case DuckDBResultTypes.ARROW:
                arrow_result = result.arrow()
                if hasattr(arrow_result, "read_all"):
                    return arrow_result.read_all()
                return arrow_result
            case DuckDBResultTypes.ITEMS:
                return result.fetchall()

    async def query(
        self,
        sql: str,
        params: dict | list | None = None,
        result_type: DuckDBResultTypes = DuckDBResultTypes.PANDAS,
        *,
        workspace_id: str | None = None,
    ) -> ReturnTypes:
        """Execute a query asynchronously.

        Args:
            sql: SQL query string
            params: Query parameters for substitution (use $name syntax)
            result_type: Output format (pandas, arrow, or items)
            workspace_id: The caller's active workspace. Required when the
                pool is scoped: S3 reads then use that workspace's credentials.

        Returns:
            Query results in the specified format

        Raises:
            TimeoutError: If query exceeds timeout or no connection available
            ScopedStorageUnavailableError: Scoped, and no workspace credentials.
        """
        credentials = await self._credentials_for(workspace_id)
        try:
            async with self.get_conn() as conn:
                query_start = time.time()

                result = await self._run_on_connection(
                    conn, self._query_sync, sql, params, result_type, credentials
                )

                logger.info(
                    "DuckDB query completed",
                    seconds=round(time.time() - query_start, 3),
                    rows=len(result) if result is not None else 0,
                )

                return result

        except asyncio.TimeoutError:
            raise TimeoutError(f"Query timed out after {self.query_timeout} seconds")

    def _query_with_udf_sync(
        self,
        conn: DuckDBPyConnection,
        sql: str,
        udf_name: str,
        udf_fn: "Callable",
        udf_param_types: list[str],
        udf_return_type: str,
        params: dict | list | None = None,
        result_type: DuckDBResultTypes = DuckDBResultTypes.PANDAS,
        credentials: ScopedCredentials | None = None,
    ) -> ReturnTypes:
        """Register a UDF, execute the query, then remove the UDF."""
        try:
            conn.create_function(
                udf_name,
                udf_fn,
                udf_param_types,
                udf_return_type,
                type="arrow",
            )
            return self._query_sync(conn, sql, params, result_type, credentials)
        finally:
            try:
                conn.remove_function(udf_name)
            except Exception:  # nosec B110
                pass

    async def query_with_udf(
        self,
        sql: str,
        udf_name: str,
        udf_fn: "Callable",
        udf_param_types: list[str],
        udf_return_type: str,
        params: dict | list | None = None,
        result_type: DuckDBResultTypes = DuckDBResultTypes.PANDAS,
        *,
        workspace_id: str | None = None,
    ) -> ReturnTypes:
        """Execute a query with a temporary Arrow UDF registered for its duration.

        The UDF is registered on the connection before execution and removed
        afterward, even if the query fails.

        Args:
            sql: SQL query string that references the UDF.
            udf_name: Name to register the UDF under.
            udf_fn: Arrow UDF callable (receives PyArrow Arrays, returns PyArrow Array).
            udf_param_types: DuckDB type strings for each UDF parameter.
            udf_return_type: DuckDB type string for the UDF return value.
            params: Query parameters for substitution.
            result_type: Output format (pandas, arrow, or items).
            workspace_id: The caller's active workspace (see :meth:`query`).

        Returns:
            Query results in the specified format.
        """
        credentials = await self._credentials_for(workspace_id)
        try:
            async with self.get_conn() as conn:
                query_start = time.time()

                result = await self._run_on_connection(
                    conn,
                    self._query_with_udf_sync,
                    sql,
                    udf_name,
                    udf_fn,
                    udf_param_types,
                    udf_return_type,
                    params,
                    result_type,
                    credentials,
                )

                logger.info(
                    "DuckDB UDF query completed",
                    udf=udf_name,
                    seconds=round(time.time() - query_start, 3),
                    rows=len(result) if result is not None else 0,
                )

                return result

        except asyncio.TimeoutError:
            raise TimeoutError(
                f"UDF query timed out after {self.query_timeout} seconds"
            )

    async def shutdown(self) -> None:
        """Shutdown the connection pool and release resources."""
        logger.debug("Shutting down DuckDB connection pool")
        self._close_all()

    def _close_all(self) -> None:
        """Stop the executor, close every connection, and empty the queue."""
        self.executor.shutdown(wait=False, cancel_futures=True)

        with self.pool_lock:
            for conn_info in list(self.connections.values()):
                try:
                    conn_info.in_use = False
                    conn_info.conn.close()
                except Exception as e:
                    logger.exception(
                        f"Error closing connection {conn_info.id}: "
                        f"{traceback.format_exception(e)}"
                    )

            self.connections.clear()

            while not self.pool.empty():
                try:
                    self.pool.get_nowait()
                except asyncio.QueueEmpty:
                    break

        logger.debug("DuckDB connection pool shutdown complete")


class DuckDBQueryBuilder:
    """Builder for constructing DuckDB queries with filters.

    Example:
        builder = DuckDBQueryBuilder("my_table")
        builder.select(["id", "name", "geometry"])
        builder.equals("status", "active")
        builder.limit(100)
        query, params = builder.query, builder.params
    """

    def __init__(self, table: str):
        """Initialize the query builder.

        Args:
            table: Table name or parquet file path to query
        """
        self.table = table
        self.params: dict = {}
        self.select_stmt: str | None = None
        self.order_stmt: str | None = None
        self.limit_stmt: str | None = None
        self.clauses: list[str] = []

    def select(self, columns: list[str] | str = "*") -> None:
        """Set the SELECT clause.

        Args:
            columns: Column names to select, or "*" for all
        """
        if isinstance(columns, str):
            columns = [columns]

        columns = list(dict.fromkeys(columns))

        # Geometry is emitted as WKT text, not the native GEOMETRY type
        if "geometry" in columns:
            columns.remove("geometry")
            columns.append("ST_AsText(geometry) as geometry")
            if "*" in columns:
                columns.remove("*")
                columns.append("* EXCLUDE (geometry)")

        dont_quote = (
            "*",
            "ST_AsText(geometry) as geometry",
            "* EXCLUDE (geometry)",
        )  # nosec B110
        quoted_columns = list(
            dict.fromkeys([f'"{c}"' if c not in dont_quote else c for c in columns])
        )
        self.select_stmt = f"SELECT {','.join(quoted_columns)} FROM {self.table}"  # nosec B608 -- table from internal config, columns quoted

    def count(self) -> None:
        """Set the SELECT clause to count rows."""
        self.select_stmt = f"SELECT COUNT(*) as count FROM {self.table}"  # nosec B608 -- table from internal config

    def equals(self, column: str, value: str) -> None:
        """Add an equality filter.

        Args:
            column: Column name
            value: Value to match
        """
        self.clauses.append(f'"{column}" = ${column}')
        self.params[column] = value

    def like(self, column: str, value: str) -> None:
        """Add a LIKE filter (case-insensitive).

        Args:
            column: Column name
            value: Pattern to match (wildcards added automatically)
        """
        self.clauses.append(f'CAST("{column}" as STRING) ILIKE $"{column}"')
        self.params[column] = f"%{value}%"

    def limit(self, limit: int, offset: int | None = None) -> None:
        """Set the LIMIT clause.

        Args:
            limit: Maximum rows to return
            offset: Number of rows to skip
        """
        self.limit_stmt = " LIMIT $limit"
        self.params["limit"] = limit
        if offset:
            self.limit_stmt += " OFFSET $offset"
            self.params["offset"] = offset

    def order(self, column: str, direction: str) -> None:
        """Set the ORDER BY clause.

        Args:
            column: Column to sort by
            direction: Sort direction (ASC or DESC)
        """
        self.order_stmt = f' ORDER BY "{column}" {direction}'

    @property
    def query(self) -> str:
        """Build and return the complete query string."""
        if not self.select_stmt:
            raise ValueError("No select clause defined")

        query = self.select_stmt
        if self.clauses:
            query += " WHERE " + " AND ".join(self.clauses)
        if self.order_stmt:
            query += self.order_stmt
        if self.limit_stmt:
            query += self.limit_stmt

        return query
