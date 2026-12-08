from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import NoDecode, SettingsConfigDict

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.mcp import MCPServerSettings


class EsriMCPServerConfig(MCPServerSettings):
    """Custom configuration class for the Esri MCP Server.

    Two discovery modes:

      1. Directory walk (default) — crawl `services_endpoint` to enumerate
         every Feature Service. Requires the upstream org's REST directory
         to expose its services list to anonymous callers, which is not
         guaranteed (Esri orgs may flip directory listing to token-only at
         any time, while keeping individual services publicly readable).

      2. Explicit list — set `service_urls` to a comma-separated list of
         FeatureServer URLs. Skips the directory walk entirely and analyzes
         each URL directly. Use this when the directory listing is gated
         (services9.arcgis.com/RHVPKKiFTONKtxq3/... is the canonical case)
         or when you want a fixed, reproducible tool set in CI.

    Inherits from MCPServerSettings for base MCP server configuration.

    Environment Variables:
        ROOTS_ESRI_SERVER_NAME: Name of the MCP server (default: "esri-mcp-server")
        ROOTS_ESRI_SERVICES_ENDPOINT: Base ArcGIS Services endpoint URL (required)
        ROOTS_ESRI_SERVICE_URLS: Comma-separated FeatureServer URLs to use
            directly instead of crawling services_endpoint (optional)
        ROOTS_ESRI_WARDEN_URL: Warden service URL for auth (required)
        ROOTS_ESRI_S3_BUCKET: S3 bucket for data storage (required)
        ROOTS_ESRI_S3_PREFIX: S3 prefix for output (default: xylem)
        ROOTS_ESRI_MAX_OUTPUT: Maximum number of output records per query (default: 1000)
        ROOTS_ESRI_DEFAULT_SPATIAL_REFERENCE: Default spatial reference WKID (default: 4326)
        ROOTS_ESRI_MAX_CONCURRENT_REQUESTS: Maximum concurrent requests during discovery (default: 10)
        ROOTS_ESRI_REQUEST_TIMEOUT: Request timeout in seconds (default: 30)
        ROOTS_ESRI_MAX_SERVICES_LIMIT: Maximum number of services to discover (default: None)
        ROOTS_ESRI_RATE_LIMIT_DELAY: Delay between requests for rate limiting (default: 0.1)
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_ESRI_",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    # Must equal the server's gateway registry id (the Helm server entry's
    # `name`): generated tool names are truncated to fit that id's
    # qualified-name budget, so a mismatch silently drops long tools.
    server_name: str = Field(
        default="esri-mcp-server",
        description=(
            "Name of the MCP server instance. Must equal its gateway registry "
            "id (the Helm server entry's name)."
        ),
    )

    services_endpoint: str = Field(
        description="Base ArcGIS Services endpoint URL for auto-discovery (e.g., https://services.arcgis.com/.../rest/services)"
    )

    # When set, bypass directory crawling and treat this list as the
    # authoritative set of FeatureServer URLs. Use to pin a known-good tool
    # set when the upstream directory is gated or unreliable. Accepts either
    # a YAML list (helm values) or a comma-separated string (env var).
    #
    # `NoDecode` is required: pydantic-settings tries to JSON-decode any
    # complex-typed (list/dict) field from env vars before validators run,
    # which fails with JSONDecodeError on comma-separated strings. NoDecode
    # hands the raw string to the validator below.
    service_urls: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description=(
            "Explicit FeatureServer URLs (comma-separated string or YAML list). "
            "When non-empty, replaces the services_endpoint directory crawl."
        ),
    )

    @field_validator("service_urls", mode="before")
    @classmethod
    def _split_service_urls(cls, v: object) -> list[str]:
        if v is None or v == "":
            return []
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        if isinstance(v, list):
            return [str(s).strip() for s in v if str(s).strip()]
        raise TypeError(
            f"service_urls must be a comma-separated string or list, got {type(v).__name__}"
        )

    max_output: int = Field(
        default=1000, description="Maximum number of output records per query"
    )
    default_spatial_reference: int = Field(
        default=4326,
        description="Default spatial reference WKID (used when service doesn't specify one)",
    )

    max_concurrent_requests: int = Field(
        default=10, description="Maximum concurrent requests during discovery"
    )
    request_timeout: int = Field(
        default=int(TIMEOUTS.external_request),
        description="Request timeout in seconds",
    )
    max_services_limit: int | None = Field(
        default=None,
        description="Maximum number of services to discover (None = unlimited)",
    )
    rate_limit_delay: float = Field(
        default=0.1,
        description="Delay between requests for rate limiting (seconds)",
    )

    warden_url: str = Field(
        description="Warden service URL for platform authentication (required)",
    )

    s3_bucket: str = Field(description="S3 bucket for writing datasets")
    s3_prefix: str = Field(
        default="xylem",
        description="S3 prefix for output datasets",
    )
