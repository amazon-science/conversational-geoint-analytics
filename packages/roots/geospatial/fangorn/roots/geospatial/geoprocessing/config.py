"""Configuration for the Roots Geospatial worker."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings


class GeospatialWorkerConfig(MCPServerSettings):
    """Geospatial worker configuration.

    Inherits from MCPServerSettings for base MCP server configuration.

    Environment Variables:
        ROOTS_GEOSPATIAL_HOST: Server host (default: 0.0.0.0)
        ROOTS_GEOSPATIAL_PORT: Server port (default: 8084)
        ROOTS_GEOSPATIAL_SERVER_NAME: MCP server name
        ROOTS_GEOSPATIAL_S3_BUCKET: S3 bucket for data storage (required)
        ROOTS_GEOSPATIAL_S3_PREFIX: S3 prefix for output (default: xylem)
        ROOTS_GEOSPATIAL_WARDEN_URL: Warden URL for auth (required)
        ROOTS_GEOSPATIAL_DUCKDB_MEMORY_LIMIT: DuckDB memory limit (default: 8GB)
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_GEOSPATIAL_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    server_name: str = Field(
        default="roots-geospatial-geoprocessing",
        description="MCP server name for registration",
    )

    s3_bucket: str = Field(description="S3 bucket for reading/writing datasets")
    s3_prefix: str = Field(
        default="xylem",
        description="S3 prefix for output datasets",
    )

    warden_url: str = Field(
        description="Warden service URL for platform authentication (required)",
    )

    duckdb_memory_limit: str = Field(
        default="8GB",
        description="DuckDB memory limit for queries",
    )
