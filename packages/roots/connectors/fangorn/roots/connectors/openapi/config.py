"""Configuration for the generic OpenAPI connector.

One pod serves one spec. To serve multiple APIs, add another entry under
``roots.openapi.servers[]`` — each instance is its own pod with its own
``ROOTS_OPENAPI_*`` values (the env prefix is the same for every instance;
they differ by value, not by prefix).
"""

from pydantic import Field, SecretStr
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.mcp import MCPServerSettings


class OpenAPIConfig(MCPServerSettings):
    """Generic OpenAPI 3.x connector configuration.

    All settings load from ``ROOTS_OPENAPI_*`` env vars.
    """

    model_config = SettingsConfigDict(
        env_prefix="ROOTS_OPENAPI_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    # Server identity
    server_name: str = Field(
        default="roots-connectors-openapi",
        description="MCP server name (unique per instance).",
    )
    display_name: str = Field(
        default="OpenAPI Data Source",
        description="Human-readable name for tool descriptions.",
    )

    # Storage (unused today; required by MCPServerSettings)
    s3_bucket: str = Field(default="", description="Reserved for future output.")
    s3_prefix: str = Field(default="xylem", description="Reserved.")

    # Platform integration
    warden_url: str = Field(description="Warden service URL (required).")

    # Spec source
    spec_url: str = Field(
        description=(
            "URL or filesystem path to the OpenAPI 3.x specification "
            "(JSON or YAML). Fetched once at server startup."
        ),
    )
    base_url_override: str = Field(
        default="",
        description=(
            "Override the base URL used to invoke operations. If empty, "
            "the first entry in the spec's ``servers[]`` array is used, "
            "falling back to the spec URL's origin."
        ),
    )
    include_tags: str = Field(
        default="",
        description=(
            "Comma-separated OpenAPI tags to include. If non-empty, "
            "only operations tagged with one of these tags are exposed. "
            "Applied before ``exclude_tags``."
        ),
    )
    exclude_tags: str = Field(
        default="",
        description="Comma-separated OpenAPI tags to exclude.",
    )
    include_methods: str = Field(
        default="get,post,put,patch,delete",
        description=(
            "Comma-separated HTTP methods to expose as tools. Defaults "
            "to the standard operation methods; drop mutating verbs by "
            "setting to e.g. ``get`` for a read-only mount."
        ),
    )

    # Auth
    auth_type: str = Field(
        default="none",
        description="Auth type: none, api_key, basic, bearer.",
    )
    api_key: SecretStr = Field(default=SecretStr(""), description="API key value.")
    api_key_header: str = Field(
        default="X-Api-Key", description="Header name carrying the API key."
    )
    api_key_query_param: str = Field(
        default="",
        description=(
            "If set, the API key is sent as a query parameter with this "
            "name instead of as a header."
        ),
    )
    auth_username: str = Field(default="", description="Basic auth username.")
    auth_password: SecretStr = Field(
        default=SecretStr(""), description="Basic auth password."
    )
    bearer_token: SecretStr = Field(
        default=SecretStr(""), description="Bearer token value."
    )

    # HTTP settings
    request_timeout: float = Field(
        default=30.0, ge=1.0, le=300.0, description="HTTP timeout (seconds)."
    )
    max_retries: int = Field(
        default=3,
        ge=0,
        le=5,
        description="Retry budget for 5xx / 429 / transport errors.",
    )
    default_headers: str = Field(
        default="",
        description=(
            "Static request headers as ``k1=v1,k2=v2``. Merged into every "
            "request; auth headers override on collision."
        ),
    )

    def parse_default_headers(self) -> dict[str, str]:
        """Parse ``default_headers`` into a dict; whitespace-tolerant."""
        out: dict[str, str] = {}
        for pair in self.default_headers.split(","):
            pair = pair.strip()
            if not pair or "=" not in pair:
                continue
            k, v = pair.split("=", 1)
            out[k.strip()] = v.strip()
        return out

    def parse_csv(self, raw: str) -> list[str]:
        """Comma-split, strip, drop empties.

        Case is left to callers: ``app.py`` lowercases the method list
        before comparison, while OpenAPI tags are matched case-sensitively.
        """
        return [x.strip() for x in raw.split(",") if x.strip()]
