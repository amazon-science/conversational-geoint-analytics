"""Configuration for the Roots Spatial Analytics worker."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings


class SpatialAnalyticsWorkerConfig(MCPServerSettings):
    """Spatial analytics worker configuration.

    Environment Variables:
        ROOTS_SPATIAL_ANALYTICS_HOST: Server host (default: 0.0.0.0)
        ROOTS_SPATIAL_ANALYTICS_PORT: Server port (default: 8000)
        ROOTS_SPATIAL_ANALYTICS_SERVER_NAME: MCP server name
        ROOTS_SPATIAL_ANALYTICS_S3_BUCKET: S3 bucket for data storage
        ROOTS_SPATIAL_ANALYTICS_S3_PREFIX: S3 prefix for datasets
        ROOTS_SPATIAL_ANALYTICS_WARDEN_URL: Warden URL for auth
        ROOTS_SPATIAL_ANALYTICS_MAX_KDE_OBSERVATIONS: Max observations for KDE fitting
        ROOTS_SPATIAL_ANALYTICS_MAX_INLINE_RESULT_BYTES: Ceiling on a result
            FindHotspots hands back inline before returning a handle only
            (inherited; default 4 MiB — see MCPServerSettings for the budget)
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_SPATIAL_ANALYTICS_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    server_name: str = Field(
        default="roots-geospatial-spatial-analytics",
        description="MCP server name for registration",
    )
    s3_bucket: str = Field(description="S3 bucket for reading/writing datasets")
    s3_prefix: str = Field(
        default="xylem",
        description="S3 prefix for output datasets",
    )
    warden_url: str = Field(
        description="Warden service URL for platform authentication",
    )
    max_kde_observations: int = Field(
        default=500_000,
        description="Max observations for KDE fitting before downsampling",
    )
    duckdb_memory_limit_gb: int = Field(
        default=4,
        description="DuckDB memory limit in GB for correlation queries",
    )
    deviation_max_workers: int = Field(
        default=1,
        description="Thread pool size for parallel entity scoring in "
        "DetectRouteDeviations. Set to 1 (serial) for dev/low-core pods, "
        "4+ for production pods with multiple cores. BallTree queries release "
        "the GIL so threads provide real parallelism for the spatial lookup.",
    )
    cache_max_size: int = Field(
        default=4,
        description="Maximum number of TransitionTable instances to cache "
        "in-process. Each entry is ~1-2 MB for a 2K-transition table.",
    )
    cache_ttl_seconds: int = Field(
        default=30 * 60,
        description="Time-to-live for cached TransitionTable entries in seconds. "
        "Default 30 minutes.",
    )
