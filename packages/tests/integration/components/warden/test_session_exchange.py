"""Integration tests for session-cookie token exchange and session sync.

Tests the full auth chain:
1. Session sync: UI pushes session to Warden's local table
2. Session exchange: synced session cookie -> Warden execution token
3. Downstream auth: execution token accepted by /authorize and real services
4. Error paths: missing/invalid cookies, non-member workspaces, scope denial
"""

import base64
import contextlib
import json
import os
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable

import httpx
import pytest
from fixtures.auth import (
    create_isolated_workspace,
    delete_isolated_workspace,
    sign_cookie_value,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
WARDEN_URL = f"{GATEWAY_URL}/warden"
XYLEM_URL = f"{GATEWAY_URL}/xylem"

# Shared secret the UI's test-seed endpoint requires (x-test-seed-secret header).
# Defaults to the committed local-dev value (matches clusters/local/values.yaml
# and auth.setup.ts); integ/review CI exports TEST_SEED_SECRET from the
# fangorn-test-seed-secret Secret.
TEST_SEED_SECRET = os.getenv(
    "TEST_SEED_SECRET",
    "fangorn-dev-test-seed-secret-do-not-use-in-production!",
)


async def _seed_session_and_sync(
    client: httpx.AsyncClient,
    auth_token: str,
) -> tuple[dict[str, str], str]:
    """Seed a session via test-seed. Returns (cookies, user_id).

    test-seed creates the session directly in Warden via the auth adapter,
    so no additional sync step is needed.
    """
    seed_response = await client.post(
        f"{GATEWAY_URL}/api/auth/test-seed",
        json={"role": "admin"},
        headers={"x-test-seed-secret": TEST_SEED_SECRET},
        timeout=10.0,
    )

    # 404 is the ONLY sanctioned skip: the endpoint is gated behind
    # ENABLE_TEST_SEED=true (CI/test only). When that flag is off the capability
    # is genuinely not deployed (see packages/ui/.../api/auth/test-seed/route.ts).
    if seed_response.status_code == 404:
        pytest.skip(
            "test-seed endpoint disabled (set ENABLE_TEST_SEED=true on UI deployment)"
        )

    # Any other non-200 (500 etc.) means the endpoint IS enabled but broken —
    # that is a real regression in the session-seed path, not a reason to skip.
    # Skipping here would let the entire session-exchange success suite pass
    # green while session bootstrapping is broken.
    assert seed_response.status_code == 200, (
        f"test-seed is enabled but failed (status {seed_response.status_code}): "
        f"{seed_response.text[:300]}"
    )

    data = seed_response.json()
    assert data.get("success"), (
        f"test-seed returned a non-success body (endpoint enabled but broken): {data}"
    )

    cookie_name = data["cookieName"]
    signed_token = data["sessionToken"]
    user_id = data["userId"]

    return {cookie_name: signed_token}, user_id


@contextlib.asynccontextmanager
async def _session_in_isolated_workspace(
    http_client: httpx.AsyncClient, auth_token: str, role: str
) -> AsyncIterator[tuple[dict[str, str], str]]:
    """Seed a session and add its user to a fresh workspace with ``role``.

    Yields (cookies, workspace_id) ready for session-exchange, and deletes the
    workspace afterwards: the seeded admin is a member, so a leaked one lands
    on every later admin session's home page.
    """
    cookies, user_id = await _seed_session_and_sync(http_client, auth_token)

    ws_id = await create_isolated_workspace(
        http_client, auth_token, name=f"integ-test-{uuid.uuid4().hex[:8]}"
    )
    try:
        add_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/workspaces/{ws_id}/members",
            json={"user_id": user_id, "role": role},
            headers={"Authorization": f"Bearer {auth_token}"},
            timeout=10.0,
        )
        assert add_response.status_code == 201, (
            f"Failed to add {role}: {add_response.status_code} {add_response.text}"
        )
        yield cookies, ws_id
    finally:
        await delete_isolated_workspace(http_client, auth_token, ws_id)


@pytest.fixture
async def session_context(
    http_client: httpx.AsyncClient,
    require_warden,
    auth_token: str,
) -> AsyncGenerator[tuple[dict[str, str], str], None]:
    """A seeded session whose user is a member of an isolated workspace."""
    async with _session_in_isolated_workspace(
        http_client, auth_token, "member"
    ) as context:
        yield context


@pytest.fixture
async def viewer_session_context(
    http_client: httpx.AsyncClient,
    require_warden,
    auth_token: str,
) -> AsyncGenerator[tuple[dict[str, str], str], None]:
    """A seeded session whose user is a viewer of an isolated workspace."""
    async with _session_in_isolated_workspace(
        http_client, auth_token, "viewer"
    ) as context:
        yield context


# =============================================================================
# Session CRUD Tests
# =============================================================================

SessionFactory = Callable[[str, str], Awaitable[httpx.Response]]


@pytest.fixture
async def create_session(
    service_client: httpx.AsyncClient,
    require_warden,
) -> AsyncGenerator[SessionFactory, None]:
    """Write session rows as the UI's adapter does; delete them on teardown.

    Yields a ``(token, user_id) -> response`` factory over ``POST /sessions``
    issued by the service principal, the only caller Warden's store admits.
    """
    tokens: list[str] = []

    async def _create(token: str, user_id: str) -> httpx.Response:
        tokens.append(token)
        return await service_client.post(
            f"{WARDEN_URL}/api/v1/sessions",
            json={
                "id": f"sess-{uuid.uuid4().hex[:12]}",
                "token": token,
                "user_id": user_id,
                "expires_at": "2099-01-01T00:00:00Z",
                "ip_address": "127.0.0.1",
            },
            timeout=10.0,
        )

    yield _create
    for token in tokens:
        await service_client.delete(
            f"{WARDEN_URL}/api/v1/sessions/{token}", timeout=10.0
        )


class TestSessionCRUD:
    """Tests for the Warden session CRUD API (service principal only)."""

    async def test_create_session_returns_201(
        self,
        create_session: SessionFactory,
    ):
        """POST /sessions by the service principal creates a session (201)."""
        token_value = f"tok-{uuid.uuid4().hex[:12]}"
        response = await create_session(token_value, "user-integ-test")
        assert response.status_code == 201, (
            f"Session creation failed ({response.status_code}): {response.text}"
        )
        data = response.json()
        assert data["user_id"] == "user-integ-test"
        assert data["token"] == token_value

    async def test_create_then_get_session(
        self,
        service_client: httpx.AsyncClient,
        create_session: SessionFactory,
    ):
        """Create a session, then GET it by token."""
        token_value = f"tok-get-{uuid.uuid4().hex[:12]}"
        created = await create_session(token_value, "user-get-test")
        assert created.status_code == 201, created.text

        get_response = await service_client.get(
            f"{WARDEN_URL}/api/v1/sessions/{token_value}",
            timeout=10.0,
        )
        assert get_response.status_code == 200
        assert get_response.json()["user_id"] == "user-get-test"

    async def test_create_then_exchange_validates_session(
        self,
        http_client: httpx.AsyncClient,
        create_session: SessionFactory,
        sign_session_cookie: Callable[[str], str],
    ):
        """A CRUD-created session exchanges once its cookie is signed."""
        token_value = f"integ-chain-{uuid.uuid4().hex[:12]}"
        created = await create_session(token_value, "user-integ-chain")
        assert created.status_code == 201, created.text

        # 403 (not 401) proves the signed cookie named the session
        exchange_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": "ws-nonexistent-12345", "scope": ["user"]},
            cookies={"fangorn_session_token": sign_session_cookie(token_value)},
            timeout=10.0,
        )
        assert exchange_response.status_code == 403
        assert "Not a member" in exchange_response.json()["detail"]

    async def test_secure_prefixed_cookie_validates_session(
        self,
        http_client: httpx.AsyncClient,
        create_session: SessionFactory,
        sign_session_cookie: Callable[[str], str],
    ):
        """__Secure- prefixed signed cookie (production HTTPS) is accepted."""
        token_value = f"integ-secure-{uuid.uuid4().hex[:12]}"
        created = await create_session(token_value, "user-secure-prefix")
        assert created.status_code == 201, created.text

        # Use __Secure- prefix (what production better-auth sends over HTTPS)
        exchange_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": "ws-nonexistent-12345", "scope": ["user"]},
            cookies={
                "__Secure-fangorn_session_token": sign_session_cookie(token_value)
            },
            timeout=10.0,
        )
        # 403 (not 401) proves session was validated via __Secure- prefixed cookie
        assert exchange_response.status_code == 403
        assert "Not a member" in exchange_response.json()["detail"]

    @pytest.mark.failure_mode
    async def test_unsigned_cookie_for_real_session_returns_401(
        self,
        http_client: httpx.AsyncClient,
        create_session: SessionFactory,
        sign_session_cookie: Callable[[str], str],
    ):
        """A live session's raw token, unsigned, exchanges for nothing.

        The row alone is not proof of sign-in: anyone who learns a session token
        without better-auth's signature over it must be refused. The signed
        control proves the row itself is valid, so the 401 is the signature's.
        """
        token_value = f"integ-unsigned-{uuid.uuid4().hex[:12]}"
        created = await create_session(token_value, "user-unsigned-cookie")
        assert created.status_code == 201, created.text

        unsigned = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": "ws-nonexistent-12345", "scope": ["user"]},
            cookies={"fangorn_session_token": token_value},
            timeout=10.0,
        )
        assert unsigned.status_code == 401, unsigned.text

        signed = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": "ws-nonexistent-12345", "scope": ["user"]},
            cookies={"fangorn_session_token": sign_session_cookie(token_value)},
            timeout=10.0,
        )
        assert signed.status_code == 403, signed.text

    @pytest.mark.failure_mode
    async def test_cookie_signed_with_wrong_key_returns_401(
        self,
        http_client: httpx.AsyncClient,
        create_session: SessionFactory,
        session_cookie_secret: str,
    ):
        """A live session's token signed under any other key is refused."""
        token_value = f"integ-wrongkey-{uuid.uuid4().hex[:12]}"
        created = await create_session(token_value, "user-wrong-key")
        assert created.status_code == 201, created.text

        wrong_key = f"not-{session_cookie_secret}"
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": "ws-nonexistent-12345", "scope": ["user"]},
            cookies={
                "fangorn_session_token": sign_cookie_value(token_value, wrong_key)
            },
            timeout=10.0,
        )
        assert response.status_code == 401, response.text

    async def test_delete_session_invalidates_exchange(
        self,
        http_client: httpx.AsyncClient,
        service_client: httpx.AsyncClient,
        create_session: SessionFactory,
        sign_session_cookie: Callable[[str], str],
    ):
        """Deleting a session makes session-exchange of its signed cookie 401."""
        token_value = f"integ-del-{uuid.uuid4().hex[:12]}"
        created = await create_session(token_value, "user-del-test")
        assert created.status_code == 201, created.text

        deleted = await service_client.delete(
            f"{WARDEN_URL}/api/v1/sessions/{token_value}",
            timeout=10.0,
        )
        assert deleted.status_code == 204, deleted.text

        exchange_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": "system", "scope": ["user"]},
            cookies={"fangorn_session_token": sign_session_cookie(token_value)},
            timeout=10.0,
        )
        assert exchange_response.status_code == 401

    async def test_create_missing_fields_returns_422(
        self,
        service_client: httpx.AsyncClient,
        require_warden,
    ):
        """Missing required fields return 422."""
        response = await service_client.post(
            f"{WARDEN_URL}/api/v1/sessions",
            json={"id": "x"},
            timeout=10.0,
        )
        assert response.status_code == 422

    @pytest.mark.failure_mode
    async def test_create_without_bearer_returns_401(
        self,
        http_client: httpx.AsyncClient,
        service_client: httpx.AsyncClient,
        require_warden,
    ):
        """The session store refuses a caller with no bearer."""
        token_value = f"tok-anon-{uuid.uuid4().hex[:12]}"
        try:
            response = await http_client.post(
                f"{WARDEN_URL}/api/v1/sessions",
                json={
                    "id": f"sess-{uuid.uuid4().hex[:12]}",
                    "token": token_value,
                    "user_id": f"user-anon-{uuid.uuid4().hex[:12]}",
                    "expires_at": "2099-01-01T00:00:00Z",
                },
                timeout=10.0,
            )
            assert response.status_code == 401, response.text
        finally:
            # A regression that stored it must not leak a live session; 404 is
            # the expected, harmless outcome.
            await service_client.delete(
                f"{WARDEN_URL}/api/v1/sessions/{token_value}", timeout=10.0
            )

    @pytest.mark.failure_mode
    @pytest.mark.requires_keycloak
    async def test_interactive_user_cannot_create_session(
        self,
        authenticated_client: httpx.AsyncClient,
        service_client: httpx.AsyncClient,
        require_warden,
    ):
        """A signed-in user's token cannot mint a session for anyone (403).

        Keycloak only: under Cognito every test identity is a client_credentials
        machine client, so the analyst token is itself a service principal.
        """
        token_value = f"tok-interactive-{uuid.uuid4().hex[:12]}"
        try:
            response = await authenticated_client.post(
                f"{WARDEN_URL}/api/v1/sessions",
                json={
                    "id": f"sess-{uuid.uuid4().hex[:12]}",
                    "token": token_value,
                    "user_id": f"user-someone-else-{uuid.uuid4().hex[:12]}",
                    "expires_at": "2099-01-01T00:00:00Z",
                },
                timeout=10.0,
            )
            assert response.status_code == 403, response.text

            stored = await service_client.get(
                f"{WARDEN_URL}/api/v1/sessions/{token_value}", timeout=10.0
            )
            assert stored.status_code == 404, "refused write must not store a session"
        finally:
            # 404 is the expected, harmless outcome.
            await service_client.delete(
                f"{WARDEN_URL}/api/v1/sessions/{token_value}", timeout=10.0
            )


# =============================================================================
# Session Exchange Tests
# =============================================================================


class TestSessionExchange:
    """Tests for POST /api/v1/token/sessions."""

    async def test_session_cookie_to_execution_token(
        self,
        http_client: httpx.AsyncClient,
        session_context: tuple[dict[str, str], str],
    ):
        """Full flow: session cookie -> Warden execution token."""
        cookies, workspace_id = session_context
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": workspace_id, "scope": ["user"]},
            cookies=cookies,
            timeout=10.0,
        )
        assert response.status_code == 200

        data = response.json()
        assert data["token_type"] == "Bearer"
        assert data["expires_in"] > 0
        assert "user" in data["scope"]
        assert data["access_token"]

    async def test_execution_token_authorizes_downstream(
        self,
        http_client: httpx.AsyncClient,
        session_context: tuple[dict[str, str], str],
    ):
        """Execution token from session exchange works with /authorize."""
        cookies, workspace_id = session_context
        exchange_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": workspace_id, "scope": ["user"]},
            cookies=cookies,
            timeout=10.0,
        )
        assert exchange_response.status_code == 200
        execution_token = exchange_response.json()["access_token"]

        authz_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/authorize",
            json={
                "subject": "user:test",
                "action": "read",
                "resource": "dataset:any",
            },
            headers={"Authorization": f"Bearer {execution_token}"},
            timeout=10.0,
        )
        assert authz_response.status_code == 200
        data = authz_response.json()
        assert data["authorized"] is True
        assert data["principal"]["principal_type"] == "execution"

    async def test_execution_token_accepted_by_xylem(
        self,
        http_client: httpx.AsyncClient,
        session_context: tuple[dict[str, str], str],
    ):
        """Execution token from session exchange is accepted by Xylem."""
        cookies, workspace_id = session_context
        exchange_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": workspace_id, "scope": ["user"]},
            cookies=cookies,
            timeout=10.0,
        )
        assert exchange_response.status_code == 200
        execution_token = exchange_response.json()["access_token"]

        xylem_response = await http_client.get(
            f"{XYLEM_URL}/api/v1/datasets",
            headers={
                "Authorization": f"Bearer {execution_token}",
                "X-Fangorn-Workspace": workspace_id,
            },
            timeout=10.0,
        )
        # 200 or 404 (no datasets) — not 401/403
        assert xylem_response.status_code in (200, 404)

    async def test_session_token_reads_only_its_own_workspace(
        self,
        http_client: httpx.AsyncClient,
        session_context: tuple[dict[str, str], str],
    ):
        """A browser session's token reads its bound workspace and nothing else.

        Data crosses workspaces only by copy: the minted token carries
        no readable-workspace claim, and the principal /authorize resolves from
        it names its own workspace alone. Signature verification is out of scope here (warden
        holds the private key); the claim's content is what is under test.
        """
        cookies, workspace_id = session_context

        exchange_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": workspace_id, "scope": ["user", "read"]},
            cookies=cookies,
            timeout=10.0,
        )
        assert exchange_response.status_code == 200
        execution_token = exchange_response.json()["access_token"]

        payload_b64 = execution_token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
        assert "warden:readable_workspace_ids" not in claims
        assert claims["warden:workspace_id"] == workspace_id

        authz_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/authorize",
            json={"subject": "user:test", "action": "read", "resource": "dataset:any"},
            headers={"Authorization": f"Bearer {execution_token}"},
            timeout=10.0,
        )
        assert authz_response.status_code == 200
        principal = authz_response.json()["principal"]
        assert "readable_workspace_ids" not in principal
        assert principal["workspace_id"] == workspace_id

    async def test_no_cookie_returns_401(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """Request without session cookie returns 401."""
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": "system"},
            timeout=10.0,
        )
        assert response.status_code == 401

    async def test_invalid_cookie_returns_401(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """Request with an invalid/expired session cookie returns 401."""
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": "system"},
            cookies={"fangorn_session_token": "definitely-not-valid.sig"},
            timeout=10.0,
        )
        assert response.status_code == 401

    async def test_non_member_workspace_returns_403(
        self,
        http_client: httpx.AsyncClient,
        session_context: tuple[dict[str, str], str],
    ):
        """Request for workspace user doesn't belong to returns 403."""
        cookies, _ = session_context
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": "ws-does-not-exist-12345"},
            cookies=cookies,
            timeout=10.0,
        )
        assert response.status_code == 403

    async def test_viewer_asking_for_everything_gets_the_read_part(
        self,
        http_client: httpx.AsyncClient,
        viewer_session_context: tuple[dict[str, str], str],
    ):
        """The browser asks every workspace for what a member may do; a viewer
        gets the read part of it from the real role lookup, not a 403."""
        cookies, workspace_id = viewer_session_context
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={
                "workspace_id": workspace_id,
                "scope": ["user", "read", "write", "execute"],
            },
            cookies=cookies,
            timeout=10.0,
        )
        assert response.status_code == 200, response.text
        assert response.json()["scope"].split() == ["user", "read"]

    async def test_viewer_asking_only_for_write_is_refused(
        self,
        http_client: httpx.AsyncClient,
        viewer_session_context: tuple[dict[str, str], str],
    ):
        """A request with nothing the viewer role allows still gets no token."""
        cookies, workspace_id = viewer_session_context
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": workspace_id, "scope": ["write"]},
            cookies=cookies,
            timeout=10.0,
        )
        assert response.status_code == 403, response.text

    async def test_missing_workspace_id_returns_422(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """Request without workspace_id returns 422."""
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={},
            cookies={"fangorn_session_token": "any.sig"},
            timeout=10.0,
        )
        assert response.status_code == 422

    async def test_token_contains_workspace_binding(
        self,
        http_client: httpx.AsyncClient,
        session_context: tuple[dict[str, str], str],
    ):
        """Execution token is bound to the requested workspace."""
        cookies, workspace_id = session_context
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/sessions",
            json={"workspace_id": workspace_id, "scope": ["user"]},
            cookies=cookies,
            timeout=10.0,
        )
        assert response.status_code == 200

        execution_token = response.json()["access_token"]
        authz = await http_client.post(
            f"{WARDEN_URL}/api/v1/authorize",
            json={"subject": "user:test", "action": "read", "resource": "any"},
            headers={"Authorization": f"Bearer {execution_token}"},
            timeout=10.0,
        )
        assert authz.status_code == 200
        assert authz.json()["principal"]["workspace_id"] == workspace_id
