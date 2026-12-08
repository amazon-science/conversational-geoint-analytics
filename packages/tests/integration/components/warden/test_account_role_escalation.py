"""Regression guard for the account role-resolution privilege escalation (#857).

`POST /api/v1/account` derives the target user's platform role from a
**caller-supplied** `id_token`. The escalation was that `_resolve_role_from_token`
decoded that token with `verify_signature=False` and any authenticated caller
(no admin or service-principal gate) could trigger the resulting
`UPDATE users SET role = <mapped>` — so a forged token whose claims map to admin
(the keycloak role mapping treats group `"admin"` as admin — see
`role_mapper.py:36`) could promote an arbitrary `user_id`.
`users.role == 'admin'` gates the application admin console and Better-Auth's
admin plugin (user management, impersonation, ban).

The fix (#857) closed it two ways: the id_token signature is now verified
against the provider JWKS, and the role-write side-effect runs only for a
service principal. Every identity-store route, `/account` included, admits only
the UI's service principal, so an ordinary signed-in caller is refused outright
(403) and nothing is written. This test asserts that secure
outcome — refused, no account row, target role unchanged. A forged token written
by the service principal itself is covered by
`test_role_resolution.py::TestRoleResolutionViaAccountPath`, and the legitimate
positive path (a real, provider-signed token) by the unit tests in
`src/warden/tests/api/test_accounts.py`.

Keycloak only: under Cognito every test identity is a client_credentials
machine client, so no interactive caller exists to refuse.
"""

import uuid

import httpx
import jwt as pyjwt
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.failure_mode,
    pytest.mark.requires_keycloak,
]


def _forged_admin_id_token() -> str:
    """A structurally valid JWT signed with a bogus key.

    Its claims map to admin under the keycloak role mapping, but it is not
    signed by the provider JWKS, so signature verification must reject it.
    """
    return pyjwt.encode(
        {
            "sub": "attacker-controlled",
            "email": "attacker@example.com",
            "groups": ["admin"],
            "realm_access": {"roles": ["admin"]},
        },
        "not-the-real-signing-key",
        algorithm="HS256",
    )


async def test_forged_id_token_cannot_escalate_user_to_admin(
    authenticated_client: httpx.AsyncClient,
    service_client: httpx.AsyncClient,
    gateway_url: str,
    require_warden,
) -> None:
    """An interactive caller's forged admin id_token is refused; role unchanged."""
    warden = f"{gateway_url}/warden/api/v1"
    uid = f"esc-{uuid.uuid4().hex[:12]}"
    email = f"{uid}@example.com"
    account_id = f"acct-{uuid.uuid4().hex[:12]}"

    # Setup: a fresh target user at the default role, written as the UI's adapter.
    created = await service_client.post(
        f"{warden}/user",
        json={"id": uid, "email": email, "email_verified": True},
        timeout=15.0,
    )
    assert created.status_code == 201, f"setup create_user failed: {created.text}"
    assert created.json()["role"] == "user", "setup: target should start as 'user'"

    try:
        # Exploit: an ordinary authenticated caller submits a forged admin
        # id_token for this user_id.
        exploit = await authenticated_client.post(
            f"{warden}/account",
            json={
                "id": account_id,
                "account_id": f"prov-{uid}",
                "provider_id": "keycloak",
                "user_id": uid,
                "id_token": _forged_admin_id_token(),
            },
            timeout=15.0,
        )
        assert exploit.status_code == 403, (
            "an interactive caller must be refused by POST /account, got "
            f"{exploit.status_code}: {exploit.text}"
        )

        stored = await service_client.get(
            f"{warden}/account/{account_id}", timeout=15.0
        )
        assert stored.status_code == 404, "a refused write must not store an account"

        after = await service_client.get(f"{warden}/user/{uid}", timeout=15.0)
        assert after.status_code == 200, after.text
        role = after.json()["role"]
        assert role == "user", (
            "PRIVILEGE ESCALATION: a forged, signature-unverified id_token from a "
            f"non-service caller promoted user {uid} to '{role}' via POST /account"
        )
    finally:
        # Best-effort cleanup. Deleting the user leaves an auto-provisioned
        # personal workspace (owner-only delete) — a minor known artifact.
        await service_client.delete(f"{warden}/account/{account_id}", timeout=15.0)
        await service_client.delete(f"{warden}/user/{uid}", timeout=15.0)
