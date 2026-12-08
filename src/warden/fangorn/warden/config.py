"""Configuration for Warden authorization service.

Environment Variables:
    WARDEN_HOST: Service host (default: 0.0.0.0)
    WARDEN_PORT: Service port (default: 8010)
    WARDEN_DEBUG: Enable debug mode (default: false)
    WARDEN_AUTH_PROVIDER: Auth provider - "keycloak" or "cognito" (default: keycloak)
    WARDEN_DATABASE_URL: PostgreSQL connection URL for workspace storage

    Keycloak-specific:
    WARDEN_KEYCLOAK_URL: Keycloak base URL (default: http://keycloak:8080)
    WARDEN_KEYCLOAK_REALM: Keycloak realm name (default: fangorn)
    WARDEN_KEYCLOAK_JWKS_URL: Override JWKS endpoint URL (optional)
    WARDEN_KEYCLOAK_AUDIENCE: Expected JWT audience claim (optional)
    WARDEN_KEYCLOAK_ISSUER: Expected JWT issuer claim (optional)

    Cognito-specific:
    WARDEN_COGNITO_REGION: AWS region for Cognito (required if provider=cognito)
    WARDEN_COGNITO_USER_POOL_ID: Cognito User Pool ID (required if provider=cognito)
    WARDEN_COGNITO_CLIENT_ID: Cognito App Client ID (optional, for audience validation)
"""

from enum import Enum

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config import BaseLoadableSettings
from fangorn.warden.auth.permissions import ALL_ROLE_SCOPES, normalize_role_name


class AuthProvider(str, Enum):
    """Supported authentication providers."""

    KEYCLOAK = "keycloak"
    COGNITO = "cognito"


class WardenConfig(BaseLoadableSettings):
    """Configuration for Warden service."""

    model_config = SettingsConfigDict(
        env_prefix="WARDEN_",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    host: str = Field(default="0.0.0.0", description="Service host")  # nosec B104 -- container bind address
    port: int = Field(default=8010, ge=1, le=65535, description="Service port")
    debug: bool = Field(default=False, description="Enable debug mode")

    auth_provider: AuthProvider = Field(
        default=AuthProvider.KEYCLOAK,
        description="Authentication provider: keycloak or cognito",
    )

    keycloak_url: str = Field(
        default="http://keycloak:8080",
        description="Keycloak base URL",
    )
    keycloak_realm: str = Field(
        default="fangorn",
        description="Keycloak realm name",
    )

    # No default - must be explicitly configured to avoid accidental credential exposure
    database_url: SecretStr = Field(
        description="PostgreSQL connection URL for workspace storage (required)",
    )
    db_pool_size: int = Field(
        default=10,
        ge=2,
        description="PostgreSQL connection pool max size",
    )
    db_iam_auth: bool = Field(
        default=False,
        description=(
            "Authenticate to the database with per-connection IAM tokens "
            "(via Pod Identity) instead of the DSN password. Enabled in review/integ "
            "where the RDS Proxy has IAM auth required. Requires db_region."
        ),
    )
    db_region: str | None = Field(
        default=None,
        description=(
            "AWS region for minting RDS IAM auth tokens. Falls back to the "
            "boto3-resolved region (AWS_DEFAULT_REGION/AWS_REGION) when unset."
        ),
    )

    signing_key_pem: SecretStr | None = Field(
        default=None,
        description="PEM-encoded EC P-256 private key for signing execution tokens",
    )
    execution_token_ttl: int = Field(
        default=3600,
        ge=60,
        le=14400,
        description="Execution token TTL in seconds (default 1 hour, max 4 hours)",
    )
    system_workspace_subject_prefixes: list[str] = Field(
        default_factory=lambda: ["service-account-", "system:serviceaccount:"],
        description=(
            "Subject prefixes allowed to mint system workspace tokens. "
            "Keycloak service accounts use 'service-account-'; Kubernetes "
            "ServiceAccounts (TokenReview-authenticated, via /token/service) "
            "use 'system:serviceaccount:'. Only allowlisted SAs reach the "
            "service-token path, so this prefix grants system scope solely to "
            "callers already vetted by service_token_allowed_accounts."
        ),
    )
    restrict_exchange_to_services: bool = Field(
        default=True,
        description=(
            "Restrict POST /token/exchange to service principals. "
            "Interactive users must use POST /token/sessions instead. "
            "Set False in dev/test environments where service accounts "
            "are not configured."
        ),
    )

    # Service-token vending via Kubernetes TokenReview.
    # POST /token/service lets an in-cluster service obtain an execution token
    # by presenting its projected ServiceAccount token (audience = ``service_token_audience``)
    # instead of holding an IdP client secret. Warden validates the SA token
    # against the cluster's TokenReview API and signs a service token directly.
    service_token_enabled: bool = Field(
        default=False,
        description=(
            "Enable POST /token/service (Kubernetes TokenReview-authenticated "
            "service-token vending). Requires Warden's ServiceAccount to have "
            "the system:auth-delegator ClusterRole."
        ),
    )
    service_token_audience: str = Field(
        default="warden",
        description=(
            "Required audience on the caller's projected ServiceAccount token. "
            "The pod must project a token bound to this audience."
        ),
    )
    service_token_allowed_accounts: list[str] = Field(
        default_factory=lambda: [
            "system:serviceaccount:fangorn-platform:fangorn-platform"
        ],
        description=(
            "Fully-qualified ServiceAccount usernames "
            "(system:serviceaccount:<ns>:<name>) permitted to mint service "
            "tokens. A TokenReview-validated caller not in this allowlist is "
            "denied (fail closed)."
        ),
    )
    service_token_account_scopes: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "system:serviceaccount:fangorn-platform:fangorn-platform": ["service"]
        },
        description=(
            "Maximum Warden scopes each allowlisted ServiceAccount may mint. "
            "Requests exceeding the account-specific set are denied."
        ),
    )
    identity_store_principals: list[str] = Field(
        default_factory=list,
        description=(
            "Service principals admitted to the identity store (users, sessions, "
            "accounts, verifications): the UI's own IdP client, named as its "
            "token names it — Keycloak 'service-account-<client>', a Cognito "
            "client_credentials client by its client id. Exact match. Empty "
            "admits no one (fail closed). Helm sets it from the UI's "
            "WARDEN_SERVICE_CLIENT_ID."
        ),
    )
    test_seed_enabled: bool = Field(
        default=False,
        description=(
            "Mount PUT /user/{id}/seeded-role for the identity-store principals, "
            "for the UI's E2E test-seed endpoint. Test clusters only: it seeds a "
            "stored role no IdP claim asserted."
        ),
    )
    kubernetes_api_url: str = Field(
        default="https://kubernetes.default.svc",
        description="In-cluster Kubernetes API server base URL for TokenReview.",
    )
    require_signing_key: bool = Field(
        default=False,
        description=(
            "Require WARDEN_SIGNING_KEY_PEM to be set. Enable in production "
            "to prevent ephemeral key generation."
        ),
    )
    platform_admin_roles: list[str] = Field(
        default_factory=lambda: ["admin"],
        description=(
            "Platform roles that grant admin privileges "
            "(e.g., the admin pane and registry mutations). Matched against "
            "Keycloak realm roles or Cognito user groups. Also the default "
            "set of claim values the role mapper resolves to the admin role, "
            "so the UI cannot offer an admin surface this list would refuse. "
            "Names here are platform roles, never workspace scopes — a "
            "workspace owner's 'manage' must not appear in this list."
        ),
    )
    platform_scope_resource_server: str | None = Field(
        default="fangorn-api",
        description=(
            "Cognito resource-server identifier whose OAuth scopes may name a "
            "platform role, so a client_credentials machine identity carrying "
            "'<identifier>/admin' resolves to the platform role 'admin'. Scopes "
            "from any other resource server are ignored: a scope is a grant "
            "against one API, and a Cognito pool commonly hosts one resource "
            "server per application, so an 'admin' scope elsewhere in the pool "
            "must not become Fangorn platform admin. Set to null to stop scopes "
            "conferring platform roles at all. Must match the identifier in "
            "packages/infrastructure/aws/lib/stacks/auth-stack.ts."
        ),
    )

    keycloak_jwks_url: str | None = Field(
        default=None,
        description="Override JWKS endpoint URL (derived from keycloak_url if not set)",
    )
    keycloak_audience: str | None = Field(
        default=None,
        description="Expected JWT audience claim (optional)",
    )
    keycloak_issuer: str | None = Field(
        default=None,
        description="Expected JWT issuer claim (derived from keycloak_issuer_url if not set)",
    )
    keycloak_issuer_url: str | None = Field(
        default=None,
        description=(
            "Keycloak URL for issuer validation (may differ from keycloak_url "
            "when Keycloak uses a fixed hostname like localhost)"
        ),
    )

    # Session cookie validation (for ext-authz with iframe/browser requests)
    session_cookie_name: str = Field(
        default="fangorn_session_token",
        description="Name of the session cookie to extract for validation",
    )
    session_cookie_secret: SecretStr | None = Field(
        default=None,
        description=(
            "The UI's better-auth secret (its JWT_SECRET), which signs the session "
            "cookie. A cookie names a session only if it verifies; unset, none does."
        ),
    )
    session_mismatch_warning_interval_seconds: float = Field(
        default=60.0,
        ge=1.0,
        le=3600.0,
        description=(
            "At most one session-cookie signature-mismatch warning per this many "
            "seconds; the rest are counted and reported with the next one"
        ),
    )

    role_mapping_keycloak_admin_groups: list[str] | None = Field(
        default=None,
        description=(
            "Override admin group names for Keycloak claim matching. Defaults "
            "to platform_admin_roles; set this only when the directory's group "
            "names differ from the realm role names. An explicit empty list "
            "means 'no group confers admin' and is honoured as such — it is "
            "NOT read as 'unset'. Whatever is named here is what BOTH the "
            "admin UI and the gate behind it honour, so the two cannot diverge."
        ),
    )
    role_mapping_cognito_admin_groups: list[str] | None = Field(
        default=None,
        description=(
            "Override admin group names for Cognito claim matching. Defaults to "
            "platform_admin_roles; see the Keycloak override."
        ),
    )

    cognito_region: str | None = Field(
        default=None,
        description="AWS region for Cognito User Pool",
    )
    cognito_user_pool_id: str | None = Field(
        default=None,
        description="Cognito User Pool ID",
    )
    cognito_client_id: str | None = Field(
        default=None,
        description="Cognito App Client ID (for audience validation)",
    )
    cognito_issuer: str | None = Field(
        default=None,
        description=(
            "Expected JWT issuer claim for Cognito. Set explicitly (from the "
            "auth stack's SSM output) to use a partition-correct DNS suffix; "
            "when unset it is derived as "
            "https://cognito-idp.{region}.amazonaws.com/{pool_id}, which is "
            "correct only in the standard aws partition (not aws-cn / aws-us-gov)."
        ),
    )

    @model_validator(mode="after")
    def validate_provider_config(self) -> "WardenConfig":
        """Validate that required config is present for the selected provider."""
        if self.auth_provider == AuthProvider.COGNITO:
            if not self.cognito_region:
                raise ValueError(
                    "WARDEN_COGNITO_REGION is required when auth_provider=cognito"
                )
            if not self.cognito_user_pool_id:
                raise ValueError(
                    "WARDEN_COGNITO_USER_POOL_ID is required when auth_provider=cognito"
                )
        return self

    @model_validator(mode="after")
    def reject_workspace_scope_as_platform_role(self) -> "WardenConfig":
        """Refuse a configuration that collapses the platform and workspace axes.

        Platform role and workspace scope are deliberately separate: the whole
        point of the platform-admin axis is that a workspace ``owner``, who holds
        ``manage`` inside its own workspace, is not a platform administrator.

        The two vocabularies overlap, though — ``read``, ``write`` and ``manage``
        are workspace scopes *and* plausible OAuth scope names on the
        ``fangorn-api`` resource server. So naming one of them here re-collapses
        the axes: ``JWTValidator`` turns the scope ``fangorn-api/write`` into the
        candidate role ``write``, and a config listing ``write`` would then grant
        platform administration to every principal holding an ordinary
        workspace-write grant. Rejecting it at construction means the unsafe
        deployment cannot start, rather than starting and quietly over-granting.
        """
        for field, names in (
            ("platform_admin_roles", self.platform_admin_roles),
            (
                "role_mapping_keycloak_admin_groups",
                self.role_mapping_keycloak_admin_groups,
            ),
            (
                "role_mapping_cognito_admin_groups",
                self.role_mapping_cognito_admin_groups,
            ),
        ):
            if not names:
                continue
            collapsed = sorted({
                n for n in names if normalize_role_name(n) in ALL_ROLE_SCOPES
            })
            if collapsed:
                raise ValueError(
                    f"{field} names workspace scope(s) {collapsed}, which would "
                    f"collapse the platform-admin axis into workspace "
                    f"membership: any principal holding that scope would become "
                    f"a platform administrator. Workspace scopes are "
                    f"{sorted(ALL_ROLE_SCOPES)} — choose a platform role name "
                    f"outside that set."
                )
        return self

    def get_keycloak_issuer(self) -> str:
        """Get the expected token issuer URL for Keycloak.

        Uses keycloak_issuer if explicitly set, otherwise derives from
        keycloak_issuer_url (or keycloak_url as fallback).
        """
        if self.keycloak_issuer:
            return self.keycloak_issuer
        base_url = self.keycloak_issuer_url or self.keycloak_url
        return f"{base_url}/realms/{self.keycloak_realm}"

    def get_keycloak_jwks_url(self) -> str:
        """Get the JWKS endpoint URL for Keycloak.

        Uses keycloak_url (internal network address) for fetching JWKS,
        not the issuer URL which may be localhost.
        """
        if self.keycloak_jwks_url:
            return self.keycloak_jwks_url
        return f"{self.keycloak_url}/realms/{self.keycloak_realm}/protocol/openid-connect/certs"

    def get_cognito_issuer(self) -> str:
        """Get the expected token issuer URL for Cognito.

        Uses cognito_issuer if explicitly set (partition-correct, from SSM),
        otherwise derives it — valid only in the standard aws partition.
        """
        if self.cognito_issuer:
            return self.cognito_issuer
        return f"https://cognito-idp.{self.cognito_region}.amazonaws.com/{self.cognito_user_pool_id}"

    def get_cognito_jwks_url(self) -> str:
        """Get the JWKS endpoint URL for Cognito."""
        return f"{self.get_cognito_issuer()}/.well-known/jwks.json"

    def get_jwks_url(self) -> str:
        """Get the JWKS URL for the configured auth provider."""
        if self.auth_provider == AuthProvider.COGNITO:
            return self.get_cognito_jwks_url()
        return self.get_keycloak_jwks_url()

    def get_issuer(self) -> str:
        """Get the issuer URL for the configured auth provider."""
        if self.auth_provider == AuthProvider.COGNITO:
            return self.get_cognito_issuer()
        return self.get_keycloak_issuer()

    def get_audience(self) -> str | None:
        """Get the expected audience for the configured auth provider.

        Note: Cognito access tokens don't have an 'aud' claim - they use 'client_id'
        instead. We return None for Cognito to skip audience verification.
        The client_id claim can be validated separately if needed.
        """
        if self.auth_provider == AuthProvider.COGNITO:
            return None
        return self.keycloak_audience
