"""Configuration for the Roots KServe inference MCP server."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.mcp import MCPServerSettings


class KServeConfig(MCPServerSettings):
    """KServe inference server configuration.

    Environment Variables:
        ROOTS_KSERVE_HOST: Server host (default: 0.0.0.0)
        ROOTS_KSERVE_PORT: Server port (default: 8000)
        ROOTS_KSERVE_SERVER_NAME: MCP server name
        ROOTS_KSERVE_S3_BUCKET: S3 bucket for data (required)
        ROOTS_KSERVE_S3_PREFIX: S3 prefix for datasets (default: xylem)
        ROOTS_KSERVE_WARDEN_URL: Warden URL for auth (required)
        ROOTS_KSERVE_NAMESPACE: K8s namespace for InferenceServices
        ROOTS_KSERVE_REQUEST_TIMEOUT: Prediction request timeout in seconds
        ROOTS_KSERVE_DUCKDB_MEMORY_LIMIT_GB: DuckDB memory limit
        ROOTS_KSERVE_DUCKDB_POOL_SIZE: DuckDB pool size
        ROOTS_KSERVE_DUCKDB_S3_REGION: S3 region for DuckDB
        ROOTS_KSERVE_DUCKDB_S3_ENDPOINT: S3 endpoint for DuckDB (MinIO)
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_KSERVE_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    server_name: str = Field(
        default="roots-mlops-kserve",
        description="MCP server name for registration",
    )

    s3_bucket: str = Field(description="S3 bucket for reading/writing datasets")
    s3_prefix: str = Field(default="xylem", description="S3 prefix for datasets")

    warden_url: str = Field(
        description="Warden service URL for platform authentication",
    )

    namespace: str = Field(
        default="fangorn-mlops",
        description="Kubernetes namespace for KServe InferenceServices",
    )
    request_timeout: float = Field(
        default=TIMEOUTS.llm_invocation,
        ge=5.0,
        description="Prediction request timeout in seconds",
    )

    # DuckDB (for reading input datasets)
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
    duckdb_s3_region: str | None = Field(
        default=None,
        description="S3 region for DuckDB parquet reads",
    )
    duckdb_s3_endpoint: str | None = Field(
        default=None,
        description="S3 endpoint for DuckDB (for MinIO)",
    )
