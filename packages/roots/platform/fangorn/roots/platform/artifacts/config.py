"""Configuration for the Roots Artifacts server."""

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings


class ArtifactServerConfig(MCPServerSettings):
    """Artifact server configuration.

    Inherits from MCPServerSettings for base MCP server configuration.

    Environment Variables:
        ROOTS_ARTIFACTS_HOST: Server host (default: 0.0.0.0)
        ROOTS_ARTIFACTS_PORT: Server port (default: 8000)
        ROOTS_ARTIFACTS_SERVER_NAME: MCP server name
        ROOTS_ARTIFACTS_S3_BUCKET: S3 bucket for data storage (required)
        ROOTS_ARTIFACTS_S3_PREFIX: S3 prefix for output (default: xylem)
        ROOTS_ARTIFACTS_WARDEN_URL: Warden URL for auth (required)
        ROOTS_ARTIFACTS_XYLEM_URL: Xylem REST API URL for metadata reads
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_ARTIFACTS_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    server_name: str = Field(
        default="roots-platform-artifacts",
        description="MCP server name for registration",
    )

    s3_bucket: str = Field(description="S3 bucket for reading/writing artifacts")
    s3_prefix: str = Field(
        default="xylem",
        description="S3 prefix for output documents",
    )

    warden_url: str = Field(
        description="Warden service URL for platform authentication (required)",
    )

    xylem_url: str = Field(
        default="http://fangorn-xylem:8000",
        description="Xylem REST API URL for metadata reads",
    )
