"""Tests for Warden configuration."""

import pytest
from pydantic import ValidationError

from fangorn.warden.config import AuthProvider, WardenConfig


class TestAuthProvider:
    """Tests for AuthProvider enum."""

    def test_keycloak_value(self) -> None:
        """Keycloak provider has correct string value."""
        assert AuthProvider.KEYCLOAK.value == "keycloak"

    def test_cognito_value(self) -> None:
        """Cognito provider has correct string value."""
        assert AuthProvider.COGNITO.value == "cognito"


class TestWardenConfigKeycloak:
    """Tests for Warden config with Keycloak provider."""

    def test_default_provider_is_keycloak(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Default auth provider is Keycloak."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        config = WardenConfig()
        assert config.auth_provider == AuthProvider.KEYCLOAK

    def test_db_iam_auth_defaults_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """IAM DB auth is opt-in per environment; dev/prod stay password-based."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        config = WardenConfig()
        assert config.db_iam_auth is False
        assert config.db_region is None

    def test_keycloak_jwks_url_derived(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """JWKS URL is derived from Keycloak URL and realm."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_KEYCLOAK_URL", "https://keycloak.example.com")
        monkeypatch.setenv("WARDEN_KEYCLOAK_REALM", "myrealm")
        config = WardenConfig()
        assert config.get_keycloak_jwks_url() == (
            "https://keycloak.example.com/realms/myrealm/protocol/openid-connect/certs"
        )

    def test_keycloak_issuer_derived(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Issuer URL is derived from Keycloak URL and realm."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_KEYCLOAK_URL", "https://keycloak.example.com")
        monkeypatch.setenv("WARDEN_KEYCLOAK_REALM", "myrealm")
        config = WardenConfig()
        assert (
            config.get_keycloak_issuer()
            == "https://keycloak.example.com/realms/myrealm"
        )

    def test_keycloak_issuer_url_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Issuer URL can use different base URL than JWKS."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_KEYCLOAK_URL", "http://keycloak:8080")
        monkeypatch.setenv("WARDEN_KEYCLOAK_ISSUER_URL", "http://localhost:8080")
        monkeypatch.setenv("WARDEN_KEYCLOAK_REALM", "fangorn")
        config = WardenConfig()
        # JWKS uses internal URL
        assert config.get_keycloak_jwks_url() == (
            "http://keycloak:8080/realms/fangorn/protocol/openid-connect/certs"
        )
        # Issuer uses external URL
        assert config.get_keycloak_issuer() == "http://localhost:8080/realms/fangorn"

    def test_get_jwks_url_returns_keycloak(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Generic get_jwks_url returns Keycloak URL when provider is Keycloak."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "keycloak")
        config = WardenConfig()
        assert config.get_jwks_url() == config.get_keycloak_jwks_url()

    def test_get_issuer_returns_keycloak(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Generic get_issuer returns Keycloak issuer when provider is Keycloak."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "keycloak")
        config = WardenConfig()
        assert config.get_issuer() == config.get_keycloak_issuer()

    def test_mutable_defaults_are_isolated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Mutating one config instance cannot alter another instance."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        first = WardenConfig()
        first.system_workspace_subject_prefixes.append("custom:")
        first.service_token_allowed_accounts.append("custom-account")
        first.service_token_account_scopes["custom-account"] = ["read"]
        first.platform_admin_roles.append("custom-admin")

        second = WardenConfig()

        assert "custom:" not in second.system_workspace_subject_prefixes
        assert "custom-account" not in second.service_token_allowed_accounts
        assert "custom-account" not in second.service_token_account_scopes
        assert "custom-admin" not in second.platform_admin_roles


class TestWardenConfigCognito:
    """Tests for Warden config with Cognito provider."""

    def test_cognito_requires_region(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Cognito provider requires region to be set."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "cognito")
        monkeypatch.setenv("WARDEN_COGNITO_USER_POOL_ID", "us-east-1_abc123")
        # No region set
        with pytest.raises(ValidationError, match="WARDEN_COGNITO_REGION is required"):
            WardenConfig()

    def test_cognito_requires_user_pool_id(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Cognito provider requires user pool ID to be set."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "cognito")
        monkeypatch.setenv("WARDEN_COGNITO_REGION", "us-east-1")
        # No user pool ID set
        with pytest.raises(
            ValidationError, match="WARDEN_COGNITO_USER_POOL_ID is required"
        ):
            WardenConfig()

    def test_cognito_valid_config(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Cognito provider works with valid config."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "cognito")
        monkeypatch.setenv("WARDEN_COGNITO_REGION", "us-east-1")
        monkeypatch.setenv("WARDEN_COGNITO_USER_POOL_ID", "us-east-1_abc123")
        config = WardenConfig()
        assert config.auth_provider == AuthProvider.COGNITO
        assert config.cognito_region == "us-east-1"
        assert config.cognito_user_pool_id == "us-east-1_abc123"

    def test_cognito_jwks_url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Cognito JWKS URL is correctly constructed."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "cognito")
        monkeypatch.setenv("WARDEN_COGNITO_REGION", "us-west-2")
        monkeypatch.setenv("WARDEN_COGNITO_USER_POOL_ID", "us-west-2_xyz789")
        config = WardenConfig()
        expected = "https://cognito-idp.us-west-2.amazonaws.com/us-west-2_xyz789/.well-known/jwks.json"
        assert config.get_cognito_jwks_url() == expected

    def test_cognito_issuer_url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Cognito issuer URL is correctly constructed."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "cognito")
        monkeypatch.setenv("WARDEN_COGNITO_REGION", "eu-west-1")
        monkeypatch.setenv("WARDEN_COGNITO_USER_POOL_ID", "eu-west-1_def456")
        config = WardenConfig()
        expected = "https://cognito-idp.eu-west-1.amazonaws.com/eu-west-1_def456"
        assert config.get_cognito_issuer() == expected

    def test_cognito_issuer_explicit_override_wins(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An explicit WARDEN_COGNITO_ISSUER is used verbatim, not derived.

        The derived form hardcodes the amazonaws.com suffix, which is wrong in
        the aws-cn / aws-us-gov partitions; setting the issuer explicitly (from
        the auth stack's SSM output) must override the derivation so token
        validation works there.
        """
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "cognito")
        monkeypatch.setenv("WARDEN_COGNITO_REGION", "cn-north-1")
        monkeypatch.setenv("WARDEN_COGNITO_USER_POOL_ID", "cn-north-1_abc")
        monkeypatch.setenv(
            "WARDEN_COGNITO_ISSUER",
            "https://cognito-idp.cn-north-1.amazonaws.com.cn/cn-north-1_abc",
        )
        config = WardenConfig()
        expected = "https://cognito-idp.cn-north-1.amazonaws.com.cn/cn-north-1_abc"
        assert config.get_cognito_issuer() == expected
        assert config.get_issuer() == expected
        # JWKS is derived from the (overridden) issuer, so it's partition-correct too.
        assert config.get_cognito_jwks_url() == f"{expected}/.well-known/jwks.json"

    def test_get_jwks_url_returns_cognito(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Generic get_jwks_url returns Cognito URL when provider is Cognito."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "cognito")
        monkeypatch.setenv("WARDEN_COGNITO_REGION", "us-east-1")
        monkeypatch.setenv("WARDEN_COGNITO_USER_POOL_ID", "us-east-1_abc123")
        config = WardenConfig()
        assert config.get_jwks_url() == config.get_cognito_jwks_url()

    def test_get_issuer_returns_cognito(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Generic get_issuer returns Cognito issuer when provider is Cognito."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "cognito")
        monkeypatch.setenv("WARDEN_COGNITO_REGION", "us-east-1")
        monkeypatch.setenv("WARDEN_COGNITO_USER_POOL_ID", "us-east-1_abc123")
        config = WardenConfig()
        assert config.get_issuer() == config.get_cognito_issuer()

    def test_get_audience_returns_none_for_cognito(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Cognito audience returns None (access tokens use client_id claim)."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_AUTH_PROVIDER", "cognito")
        monkeypatch.setenv("WARDEN_COGNITO_REGION", "us-east-1")
        monkeypatch.setenv("WARDEN_COGNITO_USER_POOL_ID", "us-east-1_abc123")
        config = WardenConfig()
        assert config.get_audience() is None


class TestPlatformScopeResourceServer:
    """The scope-to-platform-role bridge is pinned to one resource server.

    A scope is a grant against a single API; a platform role says who the
    principal is platform-wide. The identifier keeps those apart, so it has to
    be configured rather than inferred from a scope's suffix.
    """

    def test_defaults_to_the_deployed_resource_server_identifier(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Default matches the identifier the CDK auth stack creates.

        auth-stack.ts registers the ``fangorn-api`` resource server with
        read/write/admin scopes; a mismatch here would silently stop the
        machine client resolving to platform admin.
        """
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        config = WardenConfig()
        assert config.platform_scope_resource_server == "fangorn-api"

    def test_can_be_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Set empty to stop scopes conferring platform roles at all."""
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        monkeypatch.setenv("WARDEN_PLATFORM_SCOPE_RESOURCE_SERVER", "")
        config = WardenConfig()
        assert not config.platform_scope_resource_server

    def test_admin_roles_hold_no_workspace_scope_by_default(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """platform_admin_roles must not name a workspace scope.

        ROLE_SCOPES is the workspace vocabulary. If a name from it appeared in
        platform_admin_roles, a workspace member holding that scope would
        satisfy the platform-admin gate — the two axes would collapse.
        """
        from fangorn.warden.auth.permissions import ROLE_SCOPES

        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )
        config = WardenConfig()
        workspace_scopes = set().union(*ROLE_SCOPES.values())
        assert not workspace_scopes & set(config.platform_admin_roles)


class TestAxisCollapseRejection:
    """A configuration that collapses the two axes must not construct.

    Asserting the *default* is safe is not enough: the default was always safe,
    and the deployment that hurts is the one that overrides it. ``fangorn-api``
    exposes ``read``/``write`` as OAuth scopes, and ``JWTValidator`` turns
    ``fangorn-api/write`` into the candidate role ``write`` — so a config naming
    ``write`` here hands platform administration to every principal holding an
    ordinary workspace-write grant.
    """

    @pytest.fixture(autouse=True)
    def _db_url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )

    @pytest.mark.parametrize("scope", ["read", "write", "execute", "manage", "resolve"])
    def test_constructor_rejects_every_workspace_scope(self, scope: str) -> None:
        with pytest.raises(ValidationError, match="collapse the platform-admin axis"):
            WardenConfig(platform_admin_roles=[scope])

    def test_constructor_rejects_a_scope_alongside_a_real_role(self) -> None:
        """One bad name poisons the list, even next to a legitimate one."""
        with pytest.raises(ValidationError, match=r"\['manage'\]"):
            WardenConfig(platform_admin_roles=["admin", "manage"])

    def test_rejection_normalizes_before_comparing(self) -> None:
        """A case variant or Keycloak group path is the same collapse.

        ``resolve_platform_role`` normalizes both sides, so ``/Write`` would
        match the ``write`` scope at the gate; the validator has to see that too
        or it only stops the spelling nobody would use by accident.
        """
        with pytest.raises(ValidationError, match="collapse the platform-admin axis"):
            WardenConfig(platform_admin_roles=["/Write"])

    def test_environment_loaded_unsafe_override_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The realistic path is an env var in a values file, not a constructor."""
        monkeypatch.setenv("WARDEN_PLATFORM_ADMIN_ROLES", '["write"]')
        with pytest.raises(ValidationError, match="collapse the platform-admin axis"):
            WardenConfig()

    @pytest.mark.parametrize(
        "field",
        [
            "WARDEN_ROLE_MAPPING_KEYCLOAK_ADMIN_GROUPS",
            "WARDEN_ROLE_MAPPING_COGNITO_ADMIN_GROUPS",
        ],
    )
    def test_role_mapping_overrides_are_checked_too(
        self, monkeypatch: pytest.MonkeyPatch, field: str
    ) -> None:
        """The overrides feed the same evaluator, so they need the same guard."""
        monkeypatch.setenv(field, '["manage"]')
        with pytest.raises(ValidationError, match="collapse the platform-admin axis"):
            WardenConfig()

    def test_a_platform_role_name_outside_the_scope_set_is_accepted(self) -> None:
        config = WardenConfig(platform_admin_roles=["platform-operator", "admin"])
        assert config.platform_admin_roles == ["platform-operator", "admin"]

    def test_an_explicit_empty_override_is_accepted_and_preserved(self) -> None:
        """``[]`` means "no group confers admin" — a valid, locked-down choice."""
        config = WardenConfig(role_mapping_keycloak_admin_groups=[])
        assert config.role_mapping_keycloak_admin_groups == []


class TestSessionMismatchWarningInterval:
    """The rate limit on session-cookie signature-mismatch warnings."""

    @pytest.fixture(autouse=True)
    def _database_url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(
            "WARDEN_DATABASE_URL", "postgresql://test:test@localhost/test"
        )

    def test_defaults_to_a_minute(self) -> None:
        """At most one mismatch warning per 60 seconds unless configured."""
        assert WardenConfig().session_mismatch_warning_interval_seconds == 60.0

    def test_read_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """WARDEN_SESSION_MISMATCH_WARNING_INTERVAL_SECONDS overrides it."""
        monkeypatch.setenv("WARDEN_SESSION_MISMATCH_WARNING_INTERVAL_SECONDS", "15")
        assert WardenConfig().session_mismatch_warning_interval_seconds == 15.0

    @pytest.mark.parametrize("value", ["0", "3601"])
    def test_out_of_range_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        """Zero would warn on every forged cookie; over an hour hides key drift."""
        monkeypatch.setenv("WARDEN_SESSION_MISMATCH_WARNING_INTERVAL_SECONDS", value)
        with pytest.raises(ValidationError):
            WardenConfig()
