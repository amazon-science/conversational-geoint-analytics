"""Integration tests for Warden's k8s TokenReview service-token vending.

POST /token/service lets an in-cluster service obtain an execution token by
presenting its projected ServiceAccount token (audience "warden"), which Warden
validates against the live Kubernetes TokenReview API.

These tests pin the part of the flow that UNIT TESTS CANNOT reach — they all
mock TokenReview. The contract that only a real cluster proves:
  * Warden's ServiceAccount actually holds system:auth-delegator (can create
    TokenReviews) — otherwise every call 503s.
  * The token's audience binding is enforced end-to-end (right audience signs,
    wrong audience is rejected).
  * The allowlisted ServiceAccount is accepted and a usable execution token is
    signed, carrying that SA's identity through to /authorize.
  * The two independent authorization gates are BOTH live and distinguishable:
    the SA allowlist (``serviceToken.allowedAccounts``) and the per-SA scope
    grant (``serviceToken.accountScopes``). Allowlisted is not sufficient — a
    granted scope is also required, and scopes do not leak between SAs.

The SA token is minted out-of-cluster with ``kubectl create token --audience``
(the same token a projected volume would mount), so the test exercises the real
API-server validation path. Skips cleanly where kubectl/cluster access is
unavailable; ``require_warden`` still fails if Warden itself is down.
"""

import os

import httpx
import pytest
from fixtures.auth import mint_service_account_token, worker_service_account

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
WARDEN_URL = f"{GATEWAY_URL}/warden"

SA_NAMESPACE = "fangorn-platform"
WARDEN_AUDIENCE = "warden"

# The allowlisted SA is resolved from the DEPLOYED worker, never hardcoded: the
# name differs by environment. Locally the chart default puts the worker on
# `fangorn-entmoot-worker` and allowlists it; integ/review/template override
# `workerServiceAccountName` to the shared `fangorn-platform` and allowlist that
# instead. Hardcoding either one inverts both this test and the negative case
# below in the other topology.
ALLOWLISTED_SA = worker_service_account()
SA_PRINCIPAL = f"system:serviceaccount:{SA_NAMESPACE}:{ALLOWLISTED_SA}"

# `default` exists in every namespace and is allowlisted by no environment, so
# it isolates the allowlist gate wherever the suite runs.
UNALLOWLISTED_SA = "default"

# Being allowlisted is not enough — warden.serviceToken.accountScopes grants
# each SA a specific scope set. The worker SA is granted only "worker:execute"
# in every environment.
GRANTED_SCOPE = "worker:execute"
# A REAL, live scope (it gates GET /scripts/scheduled) that ALLOWLISTED_SA is
# NOT granted. Using a real defined scope proves per-SA scoping refuses a valid
# capability the SA lacks — not merely that an unknown scope string is rejected.
UNGRANTED_SCOPE = "scheduler:read"


def _mint_sa_token(audience: str, sa_name: str = ALLOWLISTED_SA) -> str:
    """Mint a ServiceAccount token bound to ``audience`` via kubectl.

    Thin wrapper over the shared helper so both arguments read in this file's
    order; the skip-versus-fail policy lives in one place (a missing kubectl or
    an unreachable cluster skips, anything kubectl refuses fails).
    """
    return mint_service_account_token(sa_name, audience)


@pytest.mark.usefixtures("require_warden")
class TestServiceTokenVending:
    """End-to-end TokenReview vending contract (RBAC + audience + signing)."""

    async def test_valid_sa_token_mints_execution_token(
        self, http_client: httpx.AsyncClient
    ):
        """An allowlisted SA presenting a warden-audience token gets a usable
        execution token. Proves Warden can create TokenReviews (RBAC) AND signs.
        """
        sa_token = _mint_sa_token(WARDEN_AUDIENCE)

        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/service",
            json={"scope": [GRANTED_SCOPE], "workspace_id": "system"},
            headers={"Authorization": f"Bearer {sa_token}"},
            timeout=15.0,
        )

        assert response.status_code == 200, (
            f"Expected 200 from /token/service, got {response.status_code}: "
            f"{response.text}. If 503, Warden's SA likely lacks the "
            f"system:auth-delegator ClusterRole (cannot create TokenReviews)."
        )
        body = response.json()
        assert body["token_type"] == "Bearer"
        # The granted scope must come back — Warden echoes what it actually
        # vended, so this pins the accountScopes grant, not just "a 200".
        assert body["scope"].split() == [GRANTED_SCOPE]
        assert body["expires_in"] > 0
        # The minted token must be a real, non-empty execution token.
        assert body["access_token"]
        assert body["access_token"].count(".") == 2, "expected a JWT"

    async def test_minted_token_authorizes_downstream(
        self, http_client: httpx.AsyncClient
    ):
        """The vended execution token resolves its workspace through Warden
        /authorize — i.e. it's a valid signed token, not just an opaque string.

        Also pins IDENTITY PROPAGATION: the resulting principal must carry the
        minting SA's name, the execution principal type, the requested
        workspace and exactly the granted scope. A token that authorizes but
        loses the SA identity (or widens its scopes) is a real defect.
        """
        sa_token = _mint_sa_token(WARDEN_AUDIENCE)
        mint = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/service",
            json={"scope": [GRANTED_SCOPE], "workspace_id": "system"},
            headers={"Authorization": f"Bearer {sa_token}"},
            timeout=15.0,
        )
        assert mint.status_code == 200, mint.text
        execution_token = mint.json()["access_token"]

        authz = await http_client.post(
            f"{WARDEN_URL}/api/v1/authorize",
            json={"subject": "", "action": "", "resource": "workspace"},
            headers={"Authorization": f"Bearer {execution_token}"},
            timeout=15.0,
        )
        assert authz.status_code == 200, authz.text
        body = authz.json()
        assert body["authorized"] is True
        principal = body["principal"]
        assert principal["principal_id"] == SA_PRINCIPAL
        assert principal["principal_type"] == "execution"
        assert principal["workspace_id"] == "system"
        assert principal["scopes"] == [GRANTED_SCOPE]
        assert principal["platform_role"] == "none"

    async def test_minted_token_is_refused_an_action_its_scopes_do_not_grant(
        self, http_client: httpx.AsyncClient
    ):
        """The vended token is granted only what its scopes name: holding
        ``worker:execute``, it resolves its workspace but is refused ``read``."""
        sa_token = _mint_sa_token(WARDEN_AUDIENCE)
        mint = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/service",
            json={"scope": [GRANTED_SCOPE], "workspace_id": "system"},
            headers={"Authorization": f"Bearer {sa_token}"},
            timeout=15.0,
        )
        assert mint.status_code == 200, mint.text

        authz = await http_client.post(
            f"{WARDEN_URL}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={"Authorization": f"Bearer {mint.json()['access_token']}"},
            timeout=15.0,
        )
        assert authz.status_code == 200, authz.text
        body = authz.json()
        assert body["authorized"] is False
        assert body["reason"] == "Missing required scope: read"

    async def test_wrong_audience_token_rejected(self, http_client: httpx.AsyncClient):
        """A token bound to a different audience must be rejected (403). Proves
        the audience binding is enforced end-to-end, not just requested.

        Uses the ALLOWLISTED SA and its GRANTED scope so the only thing wrong is
        the audience — otherwise a 403 could come from the allowlist or scope
        check and this test would pass without proving audience binding at all.
        """
        wrong = _mint_sa_token("some-other-service")

        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/service",
            json={"scope": [GRANTED_SCOPE], "workspace_id": "system"},
            headers={"Authorization": f"Bearer {wrong}"},
            timeout=15.0,
        )
        assert response.status_code == 403, (
            f"Wrong-audience token should be 403, got {response.status_code}: "
            f"{response.text}"
        )
        # Must fail TokenReview authentication, not the allowlist/scope checks.
        assert "unauthenticated" in response.json()["detail"].lower(), (
            f"Expected an authentication failure for a wrong-audience token, "
            f"got: {response.text}"
        )


@pytest.mark.failure_mode
@pytest.mark.usefixtures("require_warden")
class TestServiceTokenFailureModes:
    async def test_missing_token_returns_401(self, http_client: httpx.AsyncClient):
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/service",
            json={"scope": [GRANTED_SCOPE], "workspace_id": "system"},
            timeout=10.0,
        )
        assert response.status_code == 401

    async def test_unallowlisted_sa_rejected(self, http_client: httpx.AsyncClient):
        """A real, correctly-audienced SA token from a NON-allowlisted SA is
        rejected by the allowlist check.

        The namespace's `default` SA authenticates fine against TokenReview —
        so this isolates warden.serviceToken.allowedAccounts. Any workload that
        wants a service token must be named in the allowlist; widening it to an
        ambient SA would let every pod in the namespace mint.
        """
        sa_token = _mint_sa_token(WARDEN_AUDIENCE, sa_name=UNALLOWLISTED_SA)

        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/service",
            json={"scope": [GRANTED_SCOPE], "workspace_id": "system"},
            headers={"Authorization": f"Bearer {sa_token}"},
            timeout=15.0,
        )

        assert response.status_code == 403, response.text
        # Distinct from the scope failure below — assert WHICH gate rejected it,
        # so collapsing the allowlist and scope checks into one is caught.
        assert response.json()["detail"] == (
            "ServiceAccount not authorized to mint service tokens"
        ), f"Expected the allowlist rejection, got: {response.text}"

    async def test_allowlisted_sa_cannot_mint_ungranted_scope(
        self, http_client: httpx.AsyncClient
    ):
        """An allowlisted SA requesting a scope it was NOT granted gets 403.

        Being on the allowlist is not a blank cheque: accountScopes grants
        ALLOWLISTED_SA only ``worker:execute``. ``scheduler:read`` is a real, live
        scope (it gates GET /scripts/scheduled) that this SA is not granted, so
        this proves scopes are partitioned PER-SA — a privilege-escalation guard,
        not just unknown-string rejection.
        """
        sa_token = _mint_sa_token(WARDEN_AUDIENCE)

        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/service",
            json={"scope": [UNGRANTED_SCOPE], "workspace_id": "system"},
            headers={"Authorization": f"Bearer {sa_token}"},
            timeout=15.0,
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == (
            "ServiceAccount is not authorized for the requested scopes"
        ), f"Expected the scope rejection, got: {response.text}"

    async def test_ungranted_scope_not_smuggled_alongside_granted(
        self, http_client: httpx.AsyncClient
    ):
        """Requesting granted + ungranted scopes together is refused outright.

        Guards the escalation path where a partial grant silently succeeds and
        vends a token carrying only the allowed subset — or worse, both.
        """
        sa_token = _mint_sa_token(WARDEN_AUDIENCE)

        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/service",
            json={
                "scope": [GRANTED_SCOPE, UNGRANTED_SCOPE],
                "workspace_id": "system",
            },
            headers={"Authorization": f"Bearer {sa_token}"},
            timeout=15.0,
        )

        assert response.status_code == 403, (
            f"Mixing an ungranted scope must be refused, not partially granted: "
            f"{response.text}"
        )
        assert response.json()["detail"] == (
            "ServiceAccount is not authorized for the requested scopes"
        ), f"Expected the scope rejection, got: {response.text}"

    async def test_garbage_token_rejected(self, http_client: httpx.AsyncClient):
        """A non-SA bearer string is rejected (not 200, not 500) — TokenReview
        says unauthenticated."""
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/service",
            json={"scope": [GRANTED_SCOPE], "workspace_id": "system"},
            headers={"Authorization": "Bearer not-a-real-sa-token"},
            timeout=15.0,
        )
        assert response.status_code in (401, 403), response.text
