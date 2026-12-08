"""Integration tests for Warden's scheduled-execution minting endpoint.

``POST /api/v1/executions/scheduled`` is the privileged replacement for the
stored delegation-grant vend: it mints a token that acts AS a schedule's
declared owner, gated on the CALLER holding the ``worker:execute`` service scope
(``_has_trusted_service_scope``).

These pin the part of the flow UNIT TESTS CANNOT reach — the unit suite
(``src/warden/tests/test_grants_api.py``) runs against a ``MagicMock`` config
with a hand-written allowlist, so nothing there proves the DEPLOYED
``warden.serviceToken.accountScopes`` actually grant the calling workload
``worker:execute``, nor that the real k8s TokenReview path vends a token this
endpoint accepts. That is exactly what a non-member-owner 403 with the
*membership* detail proves: the caller cleared the ``worker:execute`` trust gate
(else it would 403 first with the "not authorized to mint" detail) on a token
minted by real TokenReview from the real accountScopes grant.

The SA token is minted out-of-cluster with ``kubectl create token --audience``
(``fixtures.auth.worker_service_token``, shared with the ext-authz delegated-token
test). Skips cleanly where kubectl/cluster access is unavailable;
``require_warden`` still fails if Warden itself is down.
"""

import os
import uuid

import httpx
import pytest
from fixtures.auth import (
    SCHEDULED_EXECUTION_SCOPE,
    worker_service_account,
    worker_service_token,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
WARDEN_URL = f"{GATEWAY_URL}/warden"

# Deny detail from warden/api/routes/grants.py — asserting the MEMBERSHIP deny
# (not the trust-gate "Not authorized to mint scheduled executions") is what
# proves the caller passed the trust gate before the membership check ran.
MEMBERSHIP_DENY = "Schedule owner is not a member of an active workspace"


@pytest.mark.usefixtures("require_warden")
class TestScheduledExecutionMint:
    """The privileged /executions/scheduled trust gate, live."""

    def _body(self, **over) -> dict:
        body = {
            "workspace_id": "ws-does-not-exist",
            "principal_id": f"owner-{uuid.uuid4().hex}",
            "scopes": ["read", "execute"],
            "resource_type": "script",
            "resource_id": "script-1",
        }
        body.update(over)
        return body

    async def test_worker_scope_clears_gate_then_membership_denies(
        self, http_client: httpx.AsyncClient
    ):
        """A real worker:execute token clears the trust gate; a non-member owner
        is then denied by the derived-membership check.

        The 403 must carry the MEMBERSHIP detail, not the trust-gate detail —
        that is what proves the caller passed ``_has_trusted_service_scope`` on a
        token minted by real TokenReview from the deployed accountScopes. A
        collapse of the deployed grant (worker SA loses worker:execute) would
        surface here as the trust-gate detail instead.
        """
        worker_token = await worker_service_token(http_client)

        resp = await http_client.post(
            f"{WARDEN_URL}/api/v1/executions/scheduled",
            json=self._body(),
            headers={"Authorization": f"Bearer {worker_token}"},
            timeout=15.0,
        )

        assert resp.status_code == 403, resp.text
        detail = resp.json()["detail"]
        assert detail == MEMBERSHIP_DENY, (
            f"Expected the membership deny (proving the trust gate was cleared), "
            f"got: {detail!r}. A trust-gate deny here means the deployed "
            f"accountScopes no longer grant {worker_service_account()} "
            f"{SCHEDULED_EXECUTION_SCOPE}."
        )


@pytest.mark.failure_mode
@pytest.mark.usefixtures("require_warden")
class TestScheduledExecutionGate:
    async def test_missing_token_is_unauthenticated(
        self, http_client: httpx.AsyncClient
    ):
        """No Bearer → rejected, never a mint.

        The `Authorization` header is a required dependency, so an entirely
        missing header is a 422 (FastAPI required-header validation); a present
        but invalid/insufficient token is 401/403. Either way the endpoint must
        not mint.
        """
        resp = await http_client.post(
            f"{WARDEN_URL}/api/v1/executions/scheduled",
            json={
                "workspace_id": "ws-x",
                "principal_id": "owner-x",
                "scopes": ["read"],
                "resource_type": "script",
                "resource_id": "s-1",
            },
            timeout=10.0,
        )
        assert resp.status_code in (401, 403, 422), resp.text
        if resp.status_code == 422:
            # The body above is valid, so a 422 must be the missing-Authorization
            # -header validation — not an unrelated body 422 that would mean the
            # test stopped exercising the auth path.
            assert "authorization" in resp.text.lower(), resp.text
