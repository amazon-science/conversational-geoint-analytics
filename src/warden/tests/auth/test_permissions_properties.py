"""Property-based tests for Warden authorization enforcement.

These tests verify correctness invariants of the permission system
using Hypothesis. Each test is annotated with the property it validates.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from fangorn.warden.api.routes.authorize import router as authorize_router
from fangorn.warden.api.routes.token_exchange import router as token_exchange_router
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.permissions import (
    ROLE_PERMISSIONS,
    action_allowed,
    scope_allowed,
)
from fangorn.warden.auth.signing import TokenSigner

# --- Strategies ---

KNOWN_ROLES = sorted(ROLE_PERMISSIONS.keys())
KNOWN_ACTIONS = ["read", "write", "execute", "manage"]

role_strategy = st.sampled_from(KNOWN_ROLES)
action_strategy = st.sampled_from(KNOWN_ACTIONS)
arbitrary_string_strategy = st.text(
    alphabet=st.characters(categories=("L", "N", "P")),
    min_size=1,
    max_size=30,
)
scope_strategy = st.sampled_from(KNOWN_ACTIONS + ["service", "agent:execute"])
ttl_strategy = st.integers(min_value=60, max_value=100_000)


@st.composite
def role_pair_strategy(draw: st.DrawFn) -> tuple[str, str]:
    """Draw two distinct roles from the known set."""
    roles = draw(st.lists(role_strategy, min_size=2, max_size=2, unique=True))
    return (roles[0], roles[1])


# Role hierarchy: viewer < member < owner
ROLE_RANK = {"viewer": 0, "member": 1, "owner": 2}


class TestPermissionMonotonicity:
    """Property 1: Permission monotonicity.

    If role_a has a higher rank than role_b, every action
    permitted for role_b must also be permitted for role_a.
    """

    @settings(max_examples=200)
    @given(
        lower=role_strategy,
        higher=role_strategy,
        action=action_strategy,
    )
    def test_higher_role_inherits_lower_permissions(
        self, lower: str, higher: str, action: str
    ) -> None:
        """For any action allowed by a lower role, a higher role also allows it."""
        if ROLE_RANK[higher] < ROLE_RANK[lower]:
            lower, higher = higher, lower
        if ROLE_RANK[lower] == ROLE_RANK[higher]:
            return  # Same rank — no ordering guarantee

        if action_allowed(lower, action):
            assert action_allowed(higher, action), (
                f"Monotonicity violation: {lower} allows '{action}' "
                f"but {higher} does not"
            )

    @settings(max_examples=200)
    @given(
        lower=role_strategy,
        higher=role_strategy,
        scope=scope_strategy,
    )
    def test_higher_role_inherits_lower_scopes(
        self, lower: str, higher: str, scope: str
    ) -> None:
        """Scope ceiling mirrors permission monotonicity."""
        if ROLE_RANK[higher] < ROLE_RANK[lower]:
            lower, higher = higher, lower
        if ROLE_RANK[lower] == ROLE_RANK[higher]:
            return  # Same rank — no ordering guarantee

        if scope_allowed(lower, scope):
            assert scope_allowed(higher, scope), (
                f"Scope monotonicity violation: {lower} allows '{scope}' "
                f"but {higher} does not"
            )


class TestScopeCeilingCompleteness:
    """Property 2: Scope ceiling completeness.

    For any role, the set of scopes grantable via token exchange
    is always a subset of ROLE_PERMISSIONS[role] ∪ {"service"}.
    """

    @settings(max_examples=200)
    @given(role=role_strategy, scope=arbitrary_string_strategy)
    def test_granted_scopes_within_role_ceiling(self, role: str, scope: str) -> None:
        """Any scope allowed by scope_allowed is in the role's permission set or is wildcard-covered."""
        if scope_allowed(role, scope):
            perms = ROLE_PERMISSIONS[role]
            assert scope in perms or "*" in perms, (
                f"scope_allowed({role!r}, {scope!r}) returned True but "
                f"{scope!r} not in {perms} and no wildcard"
            )


class TestFailClosedInvariant:
    """Property 3: Fail-closed invariant.

    For any combination of missing infrastructure state,
    non-system requests must never be authorized.
    """

    @settings(max_examples=100)
    @given(role=role_strategy, action=action_strategy)
    def test_unknown_role_always_denied(self, role: str, action: str) -> None:
        """Unknown roles are never granted any action."""
        assert action_allowed("nonexistent_role_xyz", action) is False
        assert scope_allowed("nonexistent_role_xyz", action) is False

    @settings(max_examples=50)
    @given(action=arbitrary_string_strategy)
    def test_empty_role_always_denied(self, action: str) -> None:
        """Empty-string role is denied for all actions."""
        assert action_allowed("", action) is False
        assert scope_allowed("", action) is False


class TestActionDenialForUnknownActions:
    """Property 4: Unknown action denial.

    For any arbitrary string that is not in a role's permitted set,
    action_allowed must return False (unless the role has wildcard).
    """

    @settings(max_examples=200)
    @given(role=role_strategy, action=arbitrary_string_strategy)
    def test_arbitrary_action_denied_unless_permitted(
        self, role: str, action: str
    ) -> None:
        """Arbitrary action strings are denied unless explicitly in the permission set or wildcard."""
        perms = ROLE_PERMISSIONS[role]
        result = action_allowed(role, action)
        if "*" in perms:
            assert result is True, f"Admin wildcard should allow {action!r}"
        elif action in perms:
            assert result is True, f"{role} should allow {action!r}"
        else:
            assert result is False, f"{role} should deny {action!r} (not in {perms})"


class TestTokenSigningRoundTrip:
    """Property 5: Token signing round-trip.

    For any valid (subject, workspace_id, scopes, ttl) within bounds,
    sign() then verify() returns claims matching the inputs.
    """

    @settings(max_examples=100)
    @given(
        subject=st.text(min_size=1, max_size=50).filter(lambda x: x.strip()),
        workspace_id=st.text(min_size=1, max_size=50).filter(lambda x: x.strip()),
        scopes=st.lists(
            st.sampled_from(["service", "read", "write", "execute", "manage"]),
            min_size=1,
            max_size=4,
            unique=True,
        ),
        ttl=ttl_strategy,
    )
    def test_sign_verify_round_trip(
        self,
        subject: str,
        workspace_id: str,
        scopes: list[str],
        ttl: int,
    ) -> None:
        """Signed token can be verified and claims match inputs."""
        signer = TokenSigner()
        token = signer.sign(
            subject=subject,
            workspace_id=workspace_id,
            scopes=scopes,
            ttl_seconds=ttl,
        )
        claims = signer.verify(token)

        assert claims["sub"] == subject
        assert claims["warden:workspace_id"] == workspace_id
        assert claims["warden:scopes"] == scopes
        assert claims["aud"] == "fangorn-platform"
        assert claims["iss"] == "warden"

        actual_ttl = claims["exp"] - claims["iat"]
        assert actual_ttl == ttl

    @settings(max_examples=50)
    @given(
        delegate_id=st.text(min_size=1, max_size=50).filter(lambda x: x.strip()),
    )
    def test_delegate_id_preserved_in_round_trip(self, delegate_id: str) -> None:
        """delegate_id is present in claims when provided."""
        signer = TokenSigner()
        token = signer.sign(
            subject="svc",
            workspace_id="ws-1",
            scopes=["service"],
            delegate_id=delegate_id,
        )
        claims = signer.verify(token)
        assert claims["warden:delegate_id"] == delegate_id

    @settings(max_examples=50)
    @given(ttl=st.integers(min_value=60, max_value=1_000_000))
    def test_ttl_respected_exactly(self, ttl: int) -> None:
        """Signer uses the exact TTL requested (callers enforce their own caps)."""
        signer = TokenSigner()
        token = signer.sign(
            subject="svc",
            workspace_id="system",
            scopes=["service"],
            ttl_seconds=ttl,
        )
        claims = signer.verify(token)
        assert claims["exp"] - claims["iat"] == ttl


class TestTokenExchangeFailClosed:
    """Property 6: Token exchange fails closed without infrastructure.

    Non-system workspace exchanges must fail when workspace_store
    or config is unavailable.
    """

    @pytest.fixture
    def mock_jwt_validator(self):
        validator = MagicMock()
        validator.validate.return_value = JWTClaims(
            sub="test-user",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )

        async def _validate_async(token):
            return validator.validate(token)

        validator.validate_async = AsyncMock(side_effect=_validate_async)
        return validator

    @pytest.fixture
    def token_signer(self):
        return TokenSigner()

    @settings(
        max_examples=50,
        suppress_health_check=[HealthCheck.function_scoped_fixture],
    )
    @given(
        workspace_id=st
        .text(min_size=1, max_size=30)
        .filter(lambda x: x.strip())
        .filter(lambda x: x != "system"),
        scopes=st.lists(
            st.sampled_from(["service", "read", "write"]),
            min_size=1,
            max_size=3,
        ),
    )
    def test_no_workspace_store_denies_non_system(
        self,
        mock_jwt_validator,
        token_signer,
        workspace_id: str,
        scopes: list[str],
    ) -> None:
        """Without workspace_store, non-system token exchange returns 503."""
        app = FastAPI()
        app.include_router(token_exchange_router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        config = MagicMock()
        config.execution_token_ttl = 3600
        config.restrict_exchange_to_services = False
        app.state.config = config
        # No workspace_store

        client = TestClient(app)
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": scopes, "workspace_id": workspace_id},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 503

    @settings(
        max_examples=20,
        suppress_health_check=[HealthCheck.function_scoped_fixture],
    )
    @given(
        scopes=st.lists(
            st.sampled_from(["service", "read", "write"]),
            min_size=1,
            max_size=3,
        ),
    )
    def test_no_config_denies_exchange(
        self,
        mock_jwt_validator,
        token_signer,
        scopes: list[str],
    ) -> None:
        """Without config, token exchange returns 503."""
        app = FastAPI()
        app.include_router(token_exchange_router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        # No config

        client = TestClient(app)
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": scopes, "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 503


class TestAuthorizeFailClosed:
    """Property 7: Authorize endpoint fails closed without infrastructure.

    Execution tokens for non-system workspaces must be denied
    when workspace_store is unavailable.
    """

    @pytest.fixture
    def token_signer(self):
        return TokenSigner()

    @settings(
        max_examples=50,
        suppress_health_check=[HealthCheck.function_scoped_fixture],
    )
    @given(
        workspace_id=st
        .text(min_size=1, max_size=30)
        .filter(lambda x: x.strip())
        .filter(lambda x: x != "system"),
    )
    def test_exec_token_denied_without_store(
        self,
        token_signer,
        workspace_id: str,
    ) -> None:
        """Execution token for non-system workspace denied when store unavailable."""
        app = FastAPI()
        app.include_router(authorize_router, prefix="/api/v1")
        app.state.config = MagicMock()
        app.state.token_signer = token_signer
        # No workspace_store

        exec_token = token_signer.sign(
            subject="user-123",
            workspace_id=workspace_id,
            scopes=["service"],
        )

        client = TestClient(app)
        response = client.post(
            "/api/v1/authorize",
            json={"subject": "user-123", "action": "read", "resource": "data"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )
        assert response.json()["authorized"] is False

    @settings(
        max_examples=20,
        suppress_health_check=[HealthCheck.function_scoped_fixture],
    )
    @given(
        scopes=st.lists(st.sampled_from(["service", "write"]), max_size=2).map(
            lambda extra: ["read", *extra]
        ),
    )
    def test_system_workspace_exempt_without_store(
        self,
        token_signer,
        scopes: list[str],
    ) -> None:
        """System workspace execution tokens pass even without workspace_store."""
        app = FastAPI()
        app.include_router(authorize_router, prefix="/api/v1")
        app.state.config = MagicMock()
        app.state.token_signer = token_signer
        # No workspace_store

        exec_token = token_signer.sign(
            subject="service:roots",
            workspace_id="system",
            scopes=scopes,
        )

        client = TestClient(app)
        response = client.post(
            "/api/v1/authorize",
            json={"subject": "service:roots", "action": "read", "resource": "data"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )
        assert response.json()["authorized"] is True


class TestScopeCeilingEnforcement:
    """Property 8: Scope ceiling enforcement on token exchange.

    For any role+scope combination, the token exchange endpoint
    must deny scopes that exceed the role's permissions.
    """

    @pytest.fixture
    def mock_jwt_validator(self):
        validator = MagicMock()
        validator.validate.return_value = JWTClaims(
            sub="test-user",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )

        async def _validate_async(token):
            return validator.validate(token)

        validator.validate_async = AsyncMock(side_effect=_validate_async)
        return validator

    @pytest.fixture
    def token_signer(self):
        return TokenSigner()

    @settings(
        max_examples=100,
        suppress_health_check=[HealthCheck.function_scoped_fixture],
    )
    @given(
        role=role_strategy,
        requested_scopes=st.lists(
            st.sampled_from(["read", "write", "execute", "manage"]),
            min_size=1,
            max_size=4,
            unique=True,
        ),
    )
    def test_scope_ceiling_matches_role_permissions(
        self,
        mock_jwt_validator,
        token_signer,
        role: str,
        requested_scopes: list[str],
    ) -> None:
        """Token exchange allows scopes within role ceiling, denies those outside."""
        store = MagicMock()
        store.get_user_role = AsyncMock(return_value=role)

        app = FastAPI()
        app.include_router(token_exchange_router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        app.state.workspace_store = store
        config = MagicMock()
        config.execution_token_ttl = 3600
        config.restrict_exchange_to_services = False
        app.state.config = config

        client = TestClient(app)
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": requested_scopes, "workspace_id": "ws-test"},
            headers={"Authorization": "Bearer valid-jwt"},
        )

        role_perms = ROLE_PERMISSIONS[role]
        disallowed = {
            s for s in requested_scopes if s not in role_perms and "*" not in role_perms
        }

        if disallowed:
            assert response.status_code == 403, (
                f"Role {role!r} should deny scopes {disallowed} "
                f"but got {response.status_code}"
            )
        else:
            assert response.status_code == 200, (
                f"Role {role!r} should allow scopes {requested_scopes} "
                f"but got {response.status_code}: {response.json()}"
            )
