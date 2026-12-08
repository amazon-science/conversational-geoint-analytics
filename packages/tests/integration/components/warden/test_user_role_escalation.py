"""Regression guard for the identity-store role escalation (#1032).

Before #1032 any signed-in caller could write ``users.role`` through the
identity store: ``PATCH /api/v1/user/{id}`` took ``role`` from the body, so an
analyst could promote a user — themselves included — to ``admin``. The stored
role is what ``/ext-authz/platform-admin`` reads for a session cookie (see
``test_ext_authz_platform_admin.py::TestPlatformAdminSessionCookies``), so that
write was platform admin.

The fix restricts the identity store to the UI's own client
(``WARDEN_IDENTITY_STORE_PRINCIPALS``), drops ``role`` from the update model, and
moves e2e role seeding to ``PUT /api/v1/user/{id}/seeded-role``, mounted only on
test clusters and admitting the same client. This test makes both writes as the
analyst and asserts they are refused and the stored role is unchanged.

Runs under Keycloak and Cognito alike: the Cognito analyst is a
client_credentials service principal, but not the allowlisted UI client.
"""

import uuid

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.failure_mode,
    pytest.mark.usefixtures("require_warden"),
]


async def test_analyst_cannot_write_a_users_role(
    authenticated_client: httpx.AsyncClient,
    service_client: httpx.AsyncClient,
    warden_url: str,
) -> None:
    """Neither the user update nor the seed route lets an analyst set role."""
    users = f"{warden_url}/api/v1/user"
    uid = f"esc-{uuid.uuid4().hex[:12]}"

    # Setup: a fresh target at the default role, written as the UI's adapter.
    created = await service_client.post(
        users,
        json={"id": uid, "email": f"{uid}@example.com", "email_verified": True},
        timeout=15.0,
    )
    assert created.status_code == 201, f"setup create_user failed: {created.text}"
    assert created.json()["role"] == "user", "setup: target should start as 'user'"

    try:
        patched = await authenticated_client.patch(
            f"{users}/{uid}", json={"role": "admin"}, timeout=15.0
        )
        assert patched.status_code == 403, (
            "PATCH /user/{id} must refuse the analyst, got "
            f"{patched.status_code}: {patched.text}"
        )

        # Test clusters mount the seed route, so a 404 here means the route
        # is missing from a cluster that should have it, not a refusal.
        seeded = await authenticated_client.put(
            f"{users}/{uid}/seeded-role", json={"role": "admin"}, timeout=15.0
        )
        assert seeded.status_code == 403, (
            "PUT /user/{id}/seeded-role must refuse the analyst, got "
            f"{seeded.status_code}: {seeded.text}"
        )

        after = await service_client.get(f"{users}/{uid}", timeout=15.0)
        assert after.status_code == 200, after.text
        role = after.json()["role"]
        assert role == "user", (
            f"PRIVILEGE ESCALATION: an analyst set user {uid}'s role to '{role}'"
        )
    finally:
        await service_client.delete(f"{users}/{uid}", timeout=15.0)
