"""Configuration for the generic OpenSearch connector."""

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings

# A `get_params` backend caps `page_size` at this many rows per request.
_GET_PARAMS_MAX_PAGE_SIZE = 2000


class OpenSearchConfig(MCPServerSettings):
    """Generic OpenSearch connector configuration.

    All settings are loaded from environment variables with the
    ROOTS_OPENSEARCH_ prefix. Multiple instances can run with
    different configurations by setting different env vars per pod.
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_OPENSEARCH_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    # Server identity
    server_name: str = Field(
        default="roots-connectors-opensearch",
        description="MCP server name (unique per instance)",
    )
    display_name: str = Field(
        default="OpenSearch Data Source",
        description="Human-readable name shown in tool descriptions",
    )

    # Storage
    s3_bucket: str = Field(description="S3 bucket for persisting datasets")
    s3_prefix: str = Field(default="xylem", description="S3 prefix for output")

    # Platform integration
    warden_url: str = Field(description="Warden service URL for platform auth")

    # Endpoint
    endpoint_url: str = Field(description="Base URL of the OpenSearch/ES API endpoint")
    search_path: str = Field(
        default="/metadata",
        description="Path appended to endpoint_url for search requests (e.g., /metadata, /_search)",
    )

    response_format: str = Field(
        default="opensearch",
        description="Response parser mode: 'opensearch' (standard ES hits) or 'get_params' (GET with query parameters)",
    )

    # Schema mapping — configurable field paths
    geo_field: str = Field(
        default="geometry",
        description="Dot-path to geometry field in source docs (e.g., data.footprint, polygons)",
    )
    time_field: str = Field(
        default="timestamp",
        description="Dot-path to temporal field (e.g., creationDateTime, time_start)",
    )
    type_field: str = Field(
        default="type",
        description="Dot-path to type/category field (e.g., productType, collection_concept_id)",
    )
    id_field: str = Field(
        default="id",
        description="Dot-path to unique record ID (e.g., productId, granule_id)",
    )

    # Authentication
    auth_type: str = Field(
        default="none",
        description="Auth type: none, api_key, basic, jwt_kms, oauth2_client_credentials",
    )

    # API Key auth
    api_key: SecretStr = Field(default=SecretStr(""), description="API key value")
    api_key_header: str = Field(
        default="X-Api-Key", description="Header name for API key"
    )

    # Basic auth
    auth_username: str = Field(default="", description="Basic auth username")
    auth_password: SecretStr = Field(
        default=SecretStr(""), description="Basic auth password"
    )

    # JWT/KMS auth
    kms_key_alias: str = Field(default="", description="KMS key alias for JWT signing")
    kms_region: str = Field(
        min_length=1,
        validation_alias=AliasChoices(
            "ROOTS_OPENSEARCH_KMS_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"
        ),
        description=(
            "AWS region for KMS — required; reads the ambient AWS region, "
            "overridable via ROOTS_OPENSEARCH_KMS_REGION. No default and no None."
        ),
    )
    aws_access_key_id: str = Field(
        default="", description="AWS access key for KMS (cross-account)"
    )
    aws_secret_access_key: SecretStr = Field(
        default=SecretStr(""), description="AWS secret key for KMS"
    )
    aws_session_token: SecretStr = Field(
        default=SecretStr(""), description="AWS session token for KMS"
    )
    jwt_subject: str = Field(default="", description="JWT sub claim")
    jwt_issuer: str = Field(default="", description="JWT iss claim")
    jwt_dn: str = Field(default="", description="JWT DN claim (for ABAC)")
    jwt_clearance: str = Field(default="", description="JWT Clearance claim")
    jwt_compartments: str = Field(default="", description="JWT Compartments claim")
    jwt_visas: str = Field(default="", description="JWT Visas claim")
    token_expiry_seconds: int = Field(
        default=3600, ge=60, le=86400, description="JWT token lifetime"
    )

    # OAuth2 client credentials
    oauth2_token_url: str = Field(default="", description="OAuth2 token endpoint URL")
    oauth2_client_id: str = Field(default="", description="OAuth2 client ID")
    oauth2_client_secret: SecretStr = Field(
        default=SecretStr(""), description="OAuth2 client secret"
    )
    oauth2_scope: str = Field(default="", description="OAuth2 scope (optional)")

    # Request settings
    request_timeout: int = Field(
        default=30, ge=5, le=120, description="HTTP request timeout in seconds"
    )
    max_results: int = Field(
        default=1000, ge=1, le=10000, description="Maximum results per query"
    )
    max_retries: int = Field(
        default=3, ge=1, le=5, description="Max retry attempts for transient errors"
    )

    @model_validator(mode="after")
    def _max_results_within_the_api_limit(self) -> "OpenSearchConfig":
        """A ``get_params`` backend answers at most 2000 rows per request.

        The tool schema advertises ``max_results`` and the truncation notice
        checks it, so a configured ceiling the API will not honour would offer
        rows that never arrive and hedge the wrong results. Refused at startup
        rather than clamped silently somewhere downstream.
        """
        if (
            self.response_format == "get_params"
            and self.max_results > _GET_PARAMS_MAX_PAGE_SIZE
        ):
            raise ValueError(
                f"max_results ({self.max_results}) exceeds the "
                f"{_GET_PARAMS_MAX_PAGE_SIZE}-row limit of a 'get_params' backend"
            )
        return self
