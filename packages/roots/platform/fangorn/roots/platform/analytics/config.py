"""Configuration for the Roots Analytics worker."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings


class AnalyticsWorkerConfig(MCPServerSettings):
    """Analytics worker configuration.

    Inherits from MCPServerSettings for base MCP server configuration.

    Environment Variables:
        ROOTS_ANALYTICS_HOST: Server host (default: 0.0.0.0)
        ROOTS_ANALYTICS_PORT: Server port (default: 8000)
        ROOTS_ANALYTICS_SERVER_NAME: MCP server name
        ROOTS_ANALYTICS_S3_BUCKET: S3 bucket for data storage (required)
        ROOTS_ANALYTICS_S3_PREFIX: S3 prefix for datasets (default: xylem)
        ROOTS_ANALYTICS_WARDEN_URL: Warden URL for auth (required)
        ROOTS_ANALYTICS_DUCKDB_MEMORY_LIMIT_GB: DuckDB memory limit (default: 8)
        ROOTS_ANALYTICS_DUCKDB_POOL_SIZE: DuckDB pool size (default: 2)
        ROOTS_ANALYTICS_DUCKDB_THREAD_LIMIT: DuckDB threads per connection (default: 4)
        ROOTS_ANALYTICS_DUCKDB_S3_REGION: S3 region for DuckDB
        ROOTS_ANALYTICS_DUCKDB_S3_ENDPOINT: S3 endpoint for DuckDB (MinIO)
        ROOTS_ANALYTICS_DUCKDB_S3_USE_SSL: Use TLS for the custom S3 endpoint
        SSL_CERT_FILE: PEM CA bundle for DuckDB endpoint verification
        ROOTS_ANALYTICS_PERSIST_THRESHOLD: Row count threshold for S3 persistence
        ROOTS_ANALYTICS_SUMMARIZE_TOP_VALUES_MAX_DISTINCT: Max distinct values a column
            may have for summarize() to enumerate its vocabulary (default: 50)
        ROOTS_ANALYTICS_SUMMARIZE_TOP_VALUES_LIMIT: Values summarize() lists for a
            qualifying low-cardinality column (default: 15)
        ROOTS_ANALYTICS_MAX_INLINE_RESULT_BYTES: Ceiling on a result RunSQLQuery
            hands back inline before returning a handle only (inherited; default
            4 MiB — see MCPServerSettings for the budget it derives from)
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_ANALYTICS_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    server_name: str = Field(
        default="roots-platform-analytics",
        description="MCP server name for registration",
    )

    s3_bucket: str = Field(description="S3 bucket for reading datasets")
    s3_prefix: str = Field(
        default="xylem",
        description="S3 prefix for datasets",
    )

    warden_url: str = Field(
        description="Warden service URL for platform authentication (required)",
    )

    duckdb_memory_limit_gb: int = Field(
        default=8,
        ge=1,
        description="DuckDB memory limit in GB",
    )
    duckdb_pool_size: int = Field(
        default=2,
        ge=1,
        description="DuckDB connection pool size",
    )
    duckdb_thread_limit: int = Field(
        default=4,
        ge=1,
        description="DuckDB threads per connection",
    )
    duckdb_s3_region: str | None = Field(
        default=None,
        description="S3 region for DuckDB parquet reads",
    )
    duckdb_s3_endpoint: str | None = Field(
        default=None,
        description="S3 endpoint for DuckDB (for MinIO)",
    )
    duckdb_s3_use_ssl: bool | None = Field(
        default=None,
        description="Use TLS for the custom S3 endpoint (inferred from URL if unset)",
    )

    summarize_top_values_max_distinct: int = Field(
        default=50,
        ge=1,
        description=(
            "summarize() enumerates a non-numeric column's actual values only when "
            "it has at most this many distinct ones — above it the column is a "
            "name/id, not a vocabulary worth listing."
        ),
    )
    summarize_top_values_limit: int = Field(
        default=15,
        ge=1,
        description="Most common values summarize() lists for a qualifying column.",
    )
