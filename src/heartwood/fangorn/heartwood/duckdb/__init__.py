"""DuckDB connection pool and utilities for Fangorn platform.

This module provides a shared AsyncDuckDBPool for all Fangorn services
that need DuckDB query capabilities (xylem, roots-platform-analytics, roots-geospatial-geoprocessing).

Example:
    from fangorn.heartwood.duckdb import AsyncDuckDBPool, DuckDBPoolConfig

    config = DuckDBPoolConfig(memory_limit_gb=4, pool_size=2)
    pool = AsyncDuckDBPool(
        memory_limit_gb=config.memory_limit_gb,
        pool_size=config.pool_size,
        s3_region=config.s3_region,
        s3_endpoint=config.s3_endpoint,
    )

    result = await pool.query("SELECT * FROM read_parquet('s3://bucket/file.parquet')")
    await pool.shutdown()
"""

from fangorn.heartwood.duckdb.config import DuckDBPoolConfig
from fangorn.heartwood.duckdb.extensions import (
    DEFAULT_EXTENSIONS,
    extension_connect_config,
)
from fangorn.heartwood.duckdb.pool import (
    AsyncDuckDBPool,
    DuckDBQueryBuilder,
    DuckDBResultTypes,
    ReturnTypes,
)
from fangorn.heartwood.duckdb.queries import (
    CTEQueryService,
    DatasetLike,
    build_cte_body_expr,
    build_read_expr,
    get_hive_partition_keys,
)
from fangorn.heartwood.duckdb.sql import sql_quote, sql_quote_identifier

__all__ = [
    "DEFAULT_EXTENSIONS",
    "AsyncDuckDBPool",
    "CTEQueryService",
    "DatasetLike",
    "DuckDBPoolConfig",
    "DuckDBQueryBuilder",
    "DuckDBResultTypes",
    "ReturnTypes",
    "build_cte_body_expr",
    "build_read_expr",
    "extension_connect_config",
    "get_hive_partition_keys",
    "sql_quote",
    "sql_quote_identifier",
]
