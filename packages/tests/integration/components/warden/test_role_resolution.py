"""Integration tests for role resolution after the auth-perimeter fix.

The unauthenticated POST /api/v1/roles/resolve endpoint was deleted (Warden
has no AuthMiddleware, so the route was open by omission). These tests pin
two facts against the live Warden service:

1. The old endpoint is gone — requests return 404, authenticated or not.
2. Role resolution via the surviving POST /api/v1/account path now requires a
   provider-signed id_token (#857) and the UI's service principal as caller: an
   unsigned, caller-supplied token does not change the owning user's role, even
   when that service principal writes it. The legitimate positive path — a
   real, provider-signed token written by the service principal — is covered
   by the unit tests in `src/warden/tests/api/test_accounts.py`, since a
   component test cannot mint a JWKS-signed id_token.
"""

import base64
import json
import os

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
WARDEN_URL = f"{GATEWAY_URL}/warden"


def _make_id_token(claims: dict) -> str:
    """Build a structurally valid JWT with a dummy (non-JWKS) signature.

    Post-#857 the /account role-resolution path verifies the id_token against
    the provider JWKS, so this fabricated token must be REJECTED — it stands in
    for a forged/tampered token and is used to prove the role write is skipped.
    """

    def _b64url(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url(json.dumps(claims).encode())
    signature = _b64url(b"integration-test-dummy-signature")
    return f"{header}.{payload}.{signature}"


class TestRolesResolveEndpointRemoved:
    """POST /api/v1/roles/resolve must no longer exist."""

    async def test_unauthenticated_post_returns_404(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """The formerly open endpoint returns 404 for anonymous callers."""
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/roles/resolve",
            json={
                "provider": "keycloak",
                "claims": {"realm_access": {"roles": ["admin"]}},
            },
            timeout=10.0,
        )
        assert response.status_code == 404

    async def test_authenticated_post_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        require_warden,
    ):
        """The route is gone entirely — not merely auth-gated."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/roles/resolve",
            json={"provider": "keycloak", "claims": {}},
        )
        assert response.status_code == 404


class TestRoleResolutionViaAccountPath:
    """Role resolution via /account requires a provider-signed id_token (#857)."""

    async def test_account_write_with_unsigned_token_does_not_promote(
        self,
        service_client: httpx.AsyncClient,
        warden_url: str,
        unique_id: str,
        require_warden,
    ):
        """A fabricated (unsigned) admin id_token must NOT promote the user.

        Written by the service principal — the only caller /account admits, and
        the one whose writes run role resolution — so the role write is reached.
        The account is still created (201, so the real OAuth-callback flow is
        unaffected), but the id_token fails JWKS signature verification, so the
        role write is skipped and the user keeps its default role.
        """
        account_pk = f"role-resolve-acct-{unique_id}"
        email = f"roleresolve-{unique_id}@fangorn.dev"

        create_user = await service_client.post(
            f"{warden_url}/api/v1/user",
            json={
                "id": f"role-resolve-user-{unique_id}",
                "email": email,
                "name": f"Role Resolve {unique_id}",
            },
        )
        assert create_user.status_code == 201, create_user.text
        # Create upserts on email conflict — trust the returned id.
        user_id = create_user.json()["id"]
        assert create_user.json()["role"] == "user", "setup: new user is 'user'"

        try:
            id_token = _make_id_token({
                "sub": user_id,
                "email": email,
                "realm_access": {"roles": ["admin"]},
            })
            create_account = await service_client.post(
                f"{warden_url}/api/v1/account",
                json={
                    "id": account_pk,
                    "account_id": f"keycloak-sub-{unique_id}",
                    "provider_id": "keycloak",
                    "user_id": user_id,
                    "id_token": id_token,
                },
            )
            assert create_account.status_code == 201, create_account.text

            get_user = await service_client.get(f"{warden_url}/api/v1/user/{user_id}")
            assert get_user.status_code == 200, get_user.text
            assert get_user.json()["role"] == "user", (
                "unsigned id_token must not resolve a role: user should stay 'user'"
            )
        finally:
            await service_client.delete(f"{warden_url}/api/v1/account/{account_pk}")
            await service_client.delete(f"{warden_url}/api/v1/user/{user_id}")

    async def test_account_path_requires_auth(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """The surviving role-resolution path rejects anonymous callers."""
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/account",
            json={
                "id": "anon-acct",
                "account_id": "anon",
                "provider_id": "keycloak",
                "user_id": "anon",
                "id_token": _make_id_token({"realm_access": {"roles": ["admin"]}}),
            },
            timeout=10.0,
        )
        # 401: /account is require_service_principal-gated, whose Authorization
        # header is optional so a missing bearer is an auth failure, not a 422.
        assert response.status_code == 401, response.text
