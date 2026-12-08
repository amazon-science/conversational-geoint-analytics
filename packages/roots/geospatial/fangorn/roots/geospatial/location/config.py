"""Configuration for the Roots Location worker."""

from pydantic import AliasChoices, Field
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings


class LocationWorkerConfig(MCPServerSettings):
    """Location worker configuration.

    Inherits from MCPServerSettings for base MCP server configuration.

    Environment Variables:
        ROOTS_LOCATION_HOST: Server host (default: 0.0.0.0)
        ROOTS_LOCATION_PORT: Server port (default: 8000)
        ROOTS_LOCATION_SERVER_NAME: MCP server name
        ROOTS_LOCATION_S3_BUCKET: S3 bucket for data storage (required)
        ROOTS_LOCATION_S3_PREFIX: S3 prefix for output (default: xylem)
        ROOTS_LOCATION_WARDEN_URL: Warden URL for auth (required)
        ROOTS_LOCATION_AWS_REGION: AWS region for Location Service
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_LOCATION_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    # Server settings
    server_name: str = Field(
        default="roots-geospatial-location",
        description="MCP server name for registration",
    )

    # Storage settings
    s3_bucket: str = Field(description="S3 bucket for reading/writing datasets")
    s3_prefix: str = Field(
        default="xylem",
        description="S3 prefix for output datasets",
    )

    # Platform integration
    warden_url: str = Field(
        description="Warden service URL for platform authentication (required)",
    )

    # Amazon Location Service settings
    aws_region: str = Field(
        min_length=1,
        validation_alias=AliasChoices(
            "ROOTS_LOCATION_AWS_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"
        ),
        description=(
            "AWS region for Amazon Location Service — required; reads the ambient "
            "AWS region, overridable via ROOTS_LOCATION_AWS_REGION. No default "
            "and no None."
        ),
    )
