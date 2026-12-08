"""Tests for JWT validator."""

import time
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import encode

from fangorn.heartwood import PlatformRole
from fangorn.warden.auth.exceptions import JWTValidationError
from fangorn.warden.auth.jwt_validator import JWTClaims, JWTValidator
from fangorn.warden.auth.role_mapper import RoleMappingConfig


def generate_rsa_keypair():
    """Generate RSA key pair for testing."""
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
        backend=default_backend(),
    )
    public_key = private_key.public_key()
    return private_key, public_key


def create_test_token(
    private_key,
    sub: str = "user-123",
    exp: int | None = None,
    iss: str = "https://keycloak/realms/fangorn",
    aud: str | None = None,
    extra_claims: dict | None = None,
) -> str:
    """Create a test JWT token."""
    if exp is None:
        exp = int(time.time()) + 3600  # 1 hour from now

    payload = {
        "sub": sub,
        "exp": exp,
        "iss": iss,
    }
    if aud:
        payload["aud"] = aud
    if extra_claims:
        payload.update(extra_claims)

    private_key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )

    return encode(payload, private_key_pem, algorithm="RS256")


class TestJWTClaims:
    """Tests for JWTClaims model."""

    def test_jwt_claims_required_fields(self):
        """Test JWTClaims with required fields."""
        claims = JWTClaims(
            sub="user-123",
            exp=1234567890,
            iss="https://keycloak/realms/fangorn",
        )
        assert claims.sub == "user-123"
        assert claims.exp == 1234567890
        assert claims.iss == "https://keycloak/realms/fangorn"
        assert claims.aud is None

    def test_jwt_claims_with_audience(self):
        """Test JWTClaims with audience."""
        claims = JWTClaims(
            sub="user-456",
            exp=1234567890,
            iss="https://keycloak/realms/fangorn",
            aud="fangorn-client",
        )
        assert claims.aud == "fangorn-client"

    def test_jwt_claims_with_audience_list(self):
        """Test JWTClaims with audience as list."""
        claims = JWTClaims(
            sub="user-789",
            exp=1234567890,
            iss="https://keycloak/realms/fangorn",
            aud=["client1", "client2"],
        )
        assert claims.aud == ["client1", "client2"]

    def test_jwt_claims_platform_roles_default_empty(self):
        """Test JWTClaims platform_roles defaults to empty list."""
        claims = JWTClaims(
            sub="user-123",
            exp=1234567890,
            iss="https://keycloak/realms/fangorn",
        )
        assert claims.platform_roles == []

    def test_jwt_claims_with_platform_roles(self):
        """Test JWTClaims accepts explicit platform_roles."""
        claims = JWTClaims(
            sub="user-123",
            exp=1234567890,
            iss="https://keycloak/realms/fangorn",
            platform_roles=["admin", "analyst"],
        )
        assert claims.platform_roles == ["admin", "analyst"]


class TestPlatformRoleResolution:
    """The validator applies the effective mapping used to gather claims."""

    @pytest.mark.parametrize(
        ("admin_groups", "candidate", "expected"),
        [
            ([], "admin", PlatformRole.NONE),
            (["Directory-Admins"], "/directory-admins", PlatformRole.ADMIN),
            (["Directory-Admins"], "admin", PlatformRole.NONE),
        ],
    )
    def test_provider_admin_group_override_controls_resolution(
        self, admin_groups, candidate, expected
    ):
        mapping = RoleMappingConfig(
            claim_paths=["groups"],
            admin_groups=admin_groups,
        )
        validator = JWTValidator(
            jwks_url="https://keycloak/jwks",
            platform_claim_mapping=mapping,
        )
        claims = JWTClaims(
            sub="user-123",
            exp=1234567890,
            iss="https://keycloak/realms/fangorn",
            platform_claim_values=[candidate],
        )

        assert validator.resolve_platform_role(claims) is expected


@pytest.fixture
def keypair():
    """Generate RSA key pair for tests."""
    return generate_rsa_keypair()


@pytest.fixture
def mock_jwks_client(keypair):
    """Create a mock JWKS client that returns our test key."""
    private_key, public_key = keypair

    mock_signing_key = MagicMock()
    mock_signing_key.key = public_key

    mock_client = MagicMock()
    mock_client.get_signing_key_from_jwt.return_value = mock_signing_key

    return mock_client


class TestJWTValidator:
    """Tests for JWTValidator class."""

    def test_valid_token_returns_claims(self, keypair, mock_jwks_client):
        """Test valid token returns JWTClaims with subject."""
        private_key, _ = keypair
        token = create_test_token(private_key, sub="test-user")

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://keycloak/jwks")
            claims = validator.validate(token)

        assert isinstance(claims, JWTClaims)
        assert claims.sub == "test-user"
        assert claims.iss == "https://keycloak/realms/fangorn"

    def test_expired_token_raises_the_expired_subclass(self, keypair, mock_jwks_client):
        """An expired token must raise JWTExpiredError, not the bare superclass.

        Asserting `JWTValidationError` here passes either way, because
        JWTExpiredError is-a JWTValidationError — so a revert at the raise site
        would silently remove the refresh-vs-bogus distinction with no test
        failing. This is the source of that discrimination; the route test only
        pins the mapping downstream of a mock.
        """
        from fangorn.warden.auth.exceptions import JWTExpiredError

        private_key, _ = keypair
        expired_time = int(time.time()) - 3600  # 1 hour ago
        token = create_test_token(private_key, exp=expired_time)

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://keycloak/jwks")

            with pytest.raises(JWTExpiredError) as exc_info:
                validator.validate(token)

            assert "Token expired" in str(exc_info.value)
            # Every existing `except JWTValidationError` must still catch it.
            assert isinstance(exc_info.value, JWTValidationError)

    def test_malformed_token_raises_error(self, mock_jwks_client):
        """Test malformed token raises JWTValidationError."""
        mock_jwks_client.get_signing_key_from_jwt.side_effect = Exception(
            "Invalid token format"
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://keycloak/jwks")

            with pytest.raises(JWTValidationError) as exc_info:
                validator.validate("not.a.valid.token")

            assert "Invalid token" in str(exc_info.value)

    def test_invalid_signature_raises_error(self, keypair, mock_jwks_client):
        """Test invalid signature raises JWTValidationError."""
        # Create token with one key
        private_key, _ = keypair
        token = create_test_token(private_key)

        # But mock returns a different key for verification
        different_private_key, different_public_key = generate_rsa_keypair()
        mock_signing_key = MagicMock()
        mock_signing_key.key = different_public_key
        mock_jwks_client.get_signing_key_from_jwt.return_value = mock_signing_key

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://keycloak/jwks")

            with pytest.raises(JWTValidationError) as exc_info:
                validator.validate(token)

            assert "Invalid token" in str(exc_info.value)

    def test_validator_with_audience(self, keypair, mock_jwks_client):
        """Test validator validates audience when configured."""
        private_key, _ = keypair
        token = create_test_token(private_key, aud="fangorn-client")

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://keycloak/jwks",
                audience="fangorn-client",
            )
            claims = validator.validate(token)

        assert claims.aud == "fangorn-client"

    def test_validator_with_issuer(self, keypair, mock_jwks_client):
        """Test validator validates issuer when configured."""
        private_key, _ = keypair
        issuer = "https://keycloak/realms/fangorn"
        token = create_test_token(private_key, iss=issuer)

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://keycloak/jwks",
                issuer=issuer,
            )
            claims = validator.validate(token)

        assert claims.iss == issuer

    def test_platform_roles_extracted(self, keypair, mock_jwks_client):
        """Test realm_access.roles extracted into claims.platform_roles."""
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            extra_claims={
                "realm_access": {"roles": ["admin", "analyst"]},
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://keycloak/jwks")
            claims = validator.validate(token)

        assert claims.platform_roles == ["admin", "analyst"]

    def test_platform_roles_default_empty(self, keypair, mock_jwks_client):
        """Test claims.platform_roles defaults to empty when no realm_access in JWT."""
        private_key, _ = keypair
        token = create_test_token(private_key)

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://keycloak/jwks")
            claims = validator.validate(token)

        assert claims.platform_roles == []

    def test_cognito_groups_extracted(self, keypair, mock_jwks_client):
        """Test cognito:groups extracted into claims.platform_roles."""
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "cognito:groups": ["admin", "analyst"],
                "token_use": "access",
                "client_id": "app-client-id",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://cognito-idp/jwks")
            claims = validator.validate(token)

        assert claims.platform_roles == ["admin", "analyst"]

    def test_cognito_groups_not_override_keycloak_roles(
        self, keypair, mock_jwks_client
    ):
        """Test Keycloak realm_access takes precedence over cognito:groups."""
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            extra_claims={
                "realm_access": {"roles": ["admin"]},
                "cognito:groups": ["analyst"],
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://keycloak/jwks")
            claims = validator.validate(token)

        assert claims.platform_roles == ["admin"]

    def test_cognito_empty_groups_gives_empty_roles(self, keypair, mock_jwks_client):
        """Test empty cognito:groups results in empty platform_roles."""
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "cognito:groups": [],
                "token_use": "access",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://cognito-idp/jwks")
            claims = validator.validate(token)

        assert claims.platform_roles == []

    def test_cognito_client_credentials_scope_extracted(
        self, keypair, mock_jwks_client
    ):
        """Test OAuth scopes from client_credentials tokens extracted as platform roles.

        Only for the resource server named in ``scope_resource_server`` — a
        scope is a per-resource-server grant, so the identifier is what says
        whose ``admin`` this is.
        """
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "scope": "fangorn-api/admin",
                "token_use": "access",
                "client_id": "machine-client-id",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://cognito-idp/jwks",
                scope_resource_server="fangorn-api",
            )
            claims = validator.validate(token)

        assert claims.platform_roles == ["admin"]

    def test_cognito_client_credentials_multiple_scopes(
        self, keypair, mock_jwks_client
    ):
        """Test multiple OAuth scopes extracted as platform roles."""
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "scope": "fangorn-api/admin fangorn-api/read",
                "token_use": "access",
                "client_id": "machine-client-id",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://cognito-idp/jwks",
                scope_resource_server="fangorn-api",
            )
            claims = validator.validate(token)

        assert claims.platform_roles == ["admin", "read"]

    def test_cognito_groups_take_precedence_over_scopes(
        self, keypair, mock_jwks_client
    ):
        """Test cognito:groups take precedence over OAuth scopes."""
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "cognito:groups": ["analyst"],
                "scope": "fangorn-api/admin",
                "token_use": "access",
                "client_id": "app-client-id",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://cognito-idp/jwks",
                scope_resource_server="fangorn-api",
            )
            claims = validator.validate(token)

        assert claims.platform_roles == ["analyst"]

    def test_scope_without_resource_server_prefix_ignored(
        self, keypair, mock_jwks_client
    ):
        """Test scopes without resource server prefix (no /) are not extracted."""
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "scope": "openid profile email",
                "token_use": "access",
                "client_id": "machine-client-id",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://cognito-idp/jwks",
                scope_resource_server="fangorn-api",
            )
            claims = validator.validate(token)

        assert claims.platform_roles == []


class TestScopeIsNotAPlatformRole:
    """A scope and a platform role are different things.

    A scope says what a token may do against one resource server; a platform
    role says who the principal *is* platform-wide. Cognito keeps scopes apart
    by resource-server identifier (``fangorn-api/admin`` vs ``other-app/admin``)
    for exactly that reason, so the identifier is load-bearing and dropping it
    lets a grant on an unrelated API satisfy ``is_platform_admin``.
    """

    def test_scope_from_another_resource_server_is_not_a_platform_role(
        self, keypair, mock_jwks_client
    ):
        """A scope named admin on some *other* resource server grants nothing.

        Cognito pools routinely host a resource server per application. The
        suffix alone is not a Fangorn platform role.
        """
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "scope": "other-app/admin",
                "token_use": "access",
                "client_id": "machine-client-id",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://cognito-idp/jwks",
                scope_resource_server="fangorn-api",
            )
            claims = validator.validate(token)

        assert claims.platform_roles == []

    def test_only_the_configured_resource_server_contributes(
        self, keypair, mock_jwks_client
    ):
        """A mixed scope string keeps only the configured resource server's grants."""
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "scope": "other-app/admin fangorn-api/read",
                "token_use": "access",
                "client_id": "machine-client-id",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://cognito-idp/jwks",
                scope_resource_server="fangorn-api",
            )
            claims = validator.validate(token)

        assert claims.platform_roles == ["read"]

    def test_no_configured_resource_server_means_no_scope_confers_a_role(
        self, keypair, mock_jwks_client
    ):
        """With no resource server configured, scopes confer nothing (fail closed).

        The narrow reading is the default; the deployment's real identifier
        arrives from ``WardenConfig.platform_scope_resource_server``.
        """
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "scope": "fangorn-api/admin",
                "token_use": "access",
                "client_id": "machine-client-id",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(jwks_url="https://cognito-idp/jwks")
            claims = validator.validate(token)

        assert claims.platform_roles == []

    def test_prefix_must_match_whole_identifier_not_a_prefix_of_it(
        self, keypair, mock_jwks_client
    ):
        """``fangorn-api-staging/admin`` is a different resource server."""
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "scope": "fangorn-api-staging/admin",
                "token_use": "access",
                "client_id": "machine-client-id",
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://cognito-idp/jwks",
                scope_resource_server="fangorn-api",
            )
            claims = validator.validate(token)

        assert claims.platform_roles == []

    def test_workspace_scope_vocabulary_does_not_reach_platform_roles(
        self, keypair, mock_jwks_client
    ):
        """A Warden execution token's workspace scopes are not platform roles.

        ``warden:scopes`` carries the workspace vocabulary (read/write/execute/
        manage/resolve). It lands in ``claims.scopes``; ``platform_roles`` stays
        empty, so a workspace owner's ``manage`` can never satisfy
        ``is_platform_admin`` no matter what ``platform_admin_roles`` names.
        """
        private_key, _ = keypair
        token = create_test_token(
            private_key,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc123",
            extra_claims={
                "token_use": "access",
                "scopes": ["read", "write", "execute", "manage", "resolve"],
            },
        )

        with patch(
            "fangorn.warden.auth.jwt_validator.PyJWKClient",
            return_value=mock_jwks_client,
        ):
            validator = JWTValidator(
                jwks_url="https://cognito-idp/jwks",
                scope_resource_server="fangorn-api",
            )
            claims = validator.validate(token)

        assert claims.platform_roles == []
        assert claims.scopes == ["read", "write", "execute", "manage", "resolve"]
