"""Integration tests for the Warden ext_authz platform-admin variant.

``/api/v1/ext-authz/platform-admin/...`` authenticates like the plain path and
then additionally requires the platform-admin role; the plain
``/api/v1/ext-authz/...`` path stays membership-only. Execution tokens that are
not a live interactive session (delegated, scheduled, service) are never
platform admins on this variant, and every decision is audited.

The plain-path contract (JWT + execution-token auth, identity headers,
403/503 failure modes) is covered by ``test_ext_authz.py``; this module covers
only what the ``/platform-admin`` segment adds. That includes the
session-cookie method: a browser at the Grafana door authenticates with its
better-auth cookie, and that is the only method that resolves platform
authority from the stored ``users.role`` (JWTs resolve it from verified
claims; execution tokens are gated on interactivity first).

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/warden/test_ext_authz_platform_admin.py -v
"""

import asyncio
import os
import uuid

import asyncpg
import httpx
import pytest
from fixtures.auth import ensure_personal_workspace, mint_scheduled_execution_token

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # require_warden fails clearly when Warden is unhealthy; require_keycloak
    # no-ops under Cognito (CI) and gates Keycloak locally.
    pytest.mark.usefixtures("require_warden", "require_keycloak"),
]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
WARDEN_URL = f"{GATEWAY_URL}/warden"
EXT_AUTHZ_URL = f"{WARDEN_URL}/api/v1/ext-authz"
PLATFORM_ADMIN_URL = f"{EXT_AUTHZ_URL}/platform-admin"

# Direct PostgreSQL access for audit-row verification (same pattern and
# credentials as capabilities/data/test_schema_isolation.py — fangorn-data
# chart defaults, local port-forward only).
DB_HOST = os.getenv("TEST_DB_HOST", "localhost")
DB_PORT = int(os.getenv("TEST_DB_PORT", "5432"))
DB_NAME = os.getenv("TEST_DB_NAME", "fangorn")
WARDEN_DB_USER = "warden_user"
WARDEN_DB_PASS = os.getenv("WARDEN_DB_PASSWORD", "warden_pass")

# Shared secret the UI's test-seed endpoint requires (x-test-seed-secret
# header). Mirrors fixtures/auth.py and packages/ui/app/tests/e2e/auth.setup.ts.
TEST_SEED_SECRET = os.getenv(
    "TEST_SEED_SECRET",
    "fangorn-dev-test-seed-secret-do-not-use-in-production!",
)

# Explicit opt-out for the interactive (test-seed) path
# (FANGORN_TEST_SEED_DISABLED).
#
# test-seed is a UI feature flag (ENABLE_TEST_SEED), not a components.yaml
# component, so there is no component gate to drive a skip from. Per the suite's
# Prime Directive (packages/tests/integration/AGENTS.md) an ENABLED-but-
# unreachable path must FAIL, never skip: the session-cookie tests below are the
# only coverage of ``_check_platform_admin``'s stored-role read, so a
# 404-triggered skip would green the pipeline with that branch unexercised. A
# 404 therefore FAILS by default; a skip is allowed ONLY when the operator
# explicitly declares test-seed unavailable — the config-signal analog of
# "component disabled in components.yaml".
TEST_SEED_OPT_OUT = os.getenv("FANGORN_TEST_SEED_DISABLED", "").lower() in {
    "1",
    "true",
    "yes",
}


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def admin_delegated_execution_token(
    http_client: httpx.AsyncClient,
    admin_token: str,
) -> str:
    """Delegated execution token acting AS the platform admin.

    Delegated tokens are ineligible for platform authority by construction
    (``is_interactive_platform_eligible``), so a token whose principal is a
    real platform admin is the strongest denial case: if the gate ever read
    authority off the principal, this token would pass.

    Minted through ``/executions/scheduled`` — the scheduled-run path is the one
    issuer of ``delegate_id``-carrying tokens now that stored grants are gone.
    Authority is derived from the admin's live membership in its own personal
    workspace, so there is nothing to revoke in teardown.

    The workspace is named explicitly: ``/authorize`` no longer picks one, so
    the personal workspace is both the stable home and the declaration.
    """
    workspace = await ensure_personal_workspace(
        http_client, admin_token, error_subject="admin workspace resolution"
    )

    return await mint_scheduled_execution_token(
        http_client,
        principal_id=workspace["owner_id"],
        workspace_id=workspace["id"],
        scopes=["read"],
    )


async def _fetch_audit_rows(resource: str) -> list[asyncpg.Record]:
    """Read-only SELECT of audit rows for one ext-authz resource string.

    The audit write is a fire-and-forget background task, so poll briefly
    before concluding the rows are absent.
    """
    dsn = (
        f"postgresql://{WARDEN_DB_USER}:{WARDEN_DB_PASS}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
    )
    for _ in range(20):
        conn = await asyncpg.connect(dsn, ssl=False)
        try:
            rows = await conn.fetch(
                """SELECT principal_id, decision, reason
                   FROM warden.authorization_audit_log
                   WHERE resource = $1""",
                resource,
            )
        finally:
            await conn.close()
        if len(rows) >= 2:
            return rows
        await asyncio.sleep(0.5)
    return rows


async def _seed_session_cookie(client: httpx.AsyncClient, role: str) -> str:
    """Mint a better-auth session Cookie header via the UI's test-seed endpoint.

    Returns the raw ``Cookie`` header value — what Envoy forwards to ext_authz —
    rather than mutating the shared client's cookie jar.

    ``role`` is the value test-seed writes to ``users.role`` (``admin`` or
    ``analyst``) — the exact column ``_check_platform_admin`` reads back on the
    session-cookie path. Seeded users are the fixed reusable e2e principals
    (``e2e-<role>@fangorn.test``) shared with the playwright suite; sessions
    expire on their own, so there is nothing to tear down.

    A 404 (test-seed route absent) FAILS rather than skips: these are the only
    tests that take the stored-role read, so a missing endpoint must not green
    the suite. Skip only when the operator explicitly opts out via
    ``FANGORN_TEST_SEED_DISABLED`` (see the constant above).
    """
    seed = await client.post(
        f"{GATEWAY_URL}/api/auth/test-seed",
        json={"role": role},
        headers={"x-test-seed-secret": TEST_SEED_SECRET},
        timeout=10.0,
    )
    if seed.status_code == 404:
        if TEST_SEED_OPT_OUT:
            pytest.skip(
                "test-seed explicitly disabled via FANGORN_TEST_SEED_DISABLED — "
                "the session-cookie platform-admin path is not exercised"
            )
        pytest.fail(
            "POST /api/auth/test-seed returned 404: no session cookie can be "
            "minted, so the ONLY coverage of _check_platform_admin's stored-role "
            "read cannot run. Per packages/tests/integration/AGENTS.md an "
            "enabled-but-unreachable path must FAIL, not skip. Enable "
            "ENABLE_TEST_SEED on the UI deployment, or set "
            "FANGORN_TEST_SEED_DISABLED=1 to explicitly opt out."
        )
    assert seed.status_code == 200, f"test-seed failed: {seed.text[:300]}"
    data = seed.json()
    assert data.get("success"), f"test-seed returned non-success: {data}"
    return f"{data['cookieName']}={data['sessionToken']}"


# =============================================================================
# Platform-admin variant: allow and deny
# =============================================================================


class TestPlatformAdminVariant:
    """The /platform-admin segment gates on the platform role, nothing else."""

    async def test_admin_identity_jwt_is_allowed_with_identity_headers(
        self,
        http_client: httpx.AsyncClient,
        admin_token: str,
    ) -> None:
        """A platform admin passes and gets the same header contract as the plain path."""
        response = await http_client.get(
            f"{PLATFORM_ADMIN_URL}/grafana",
            headers={"Authorization": f"Bearer {admin_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200, response.text
        assert response.headers.get("x-fangorn-user-id")
        assert response.headers.get("x-fangorn-user-email")
        # Grafana consumes X-WEBAUTH-USER; it must match the email header.
        assert (
            response.headers["x-webauth-user"]
            == response.headers["x-fangorn-user-email"]
        )

    @pytest.mark.failure_mode
    async def test_non_admin_identity_jwt_is_denied(
        self,
        http_client: httpx.AsyncClient,
        auth_token: str,
    ) -> None:
        """Workspace manage is not platform authority: the analyst gets 403 here.

        The same token then passes the plain path, proving the denial is the
        admin gate — not membership over-gating.
        """
        headers = {"Authorization": f"Bearer {auth_token}"}
        denied = await http_client.get(
            f"{PLATFORM_ADMIN_URL}/grafana",
            headers=headers,
            timeout=10.0,
        )
        assert denied.status_code == 403, denied.text
        assert "Platform administrator role required" in denied.json()["error"]

        allowed = await http_client.get(
            f"{EXT_AUTHZ_URL}/test",
            headers=headers,
            timeout=10.0,
        )
        assert allowed.status_code == 200, allowed.text

    async def test_platform_admin_prefix_only_matches_the_segment(
        self,
        http_client: httpx.AsyncClient,
        auth_token: str,
    ) -> None:
        """/platform-adminx is NOT the admin variant — it is a plain-path URI.

        Pins the exact-segment matching in ``_requires_platform_admin``: only
        ``/platform-admin`` or ``/platform-admin/...`` selects the admin gate,
        so a non-admin with membership passes this lookalike path.
        """
        response = await http_client.get(
            f"{PLATFORM_ADMIN_URL}x",
            headers={"Authorization": f"Bearer {auth_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200, response.text


# =============================================================================
# Execution tokens never carry platform authority
# =============================================================================


class TestPlatformAdminExecutionTokens:
    """Only a live interactive session may be a platform admin on this variant."""

    @pytest.mark.failure_mode
    @pytest.mark.requires_keycloak
    async def test_system_execution_token_is_denied(
        self,
        http_client: httpx.AsyncClient,
        execution_token: str,
    ) -> None:
        """A system service token is refused here but still passes the plain path.

        The plain path skips the membership check for workspace_id=system; the
        admin variant must not inherit that skip.
        """
        headers = {"Authorization": f"Bearer {execution_token}"}
        denied = await http_client.get(
            f"{PLATFORM_ADMIN_URL}/grafana",
            headers=headers,
            timeout=10.0,
        )
        assert denied.status_code == 403, denied.text
        assert "Platform administrator role required" in denied.json()["error"]

        allowed = await http_client.get(
            f"{EXT_AUTHZ_URL}/test",
            headers=headers,
            timeout=10.0,
        )
        assert allowed.status_code == 200, allowed.text

    @pytest.mark.failure_mode
    async def test_delegated_execution_token_is_denied_even_for_an_admin(
        self,
        http_client: httpx.AsyncClient,
        admin_delegated_execution_token: str,
    ) -> None:
        """Delegated authority never carries platform authority.

        The delegator IS a platform admin; the delegated token is still 403 —
        unattended code cannot inherit its grantor's platform reach.
        """
        response = await http_client.get(
            f"{PLATFORM_ADMIN_URL}/grafana",
            headers={"Authorization": f"Bearer {admin_delegated_execution_token}"},
            timeout=10.0,
        )
        assert response.status_code == 403, response.text
        assert "Platform administrator role required" in response.json()["error"]


# =============================================================================
# Session cookies: the browser flow resolves the STORED role
# =============================================================================


class TestPlatformAdminSessionCookies:
    """A browser's session cookie is gated on the persisted ``users.role``.

    This is the method a real Grafana visit uses, and the only one that takes
    ``_check_platform_admin``'s stored-role read — the JWT tests resolve the
    role from verified claims and the execution-token tests are refused on
    interactivity before any store read, so without these tests that branch
    ships unexercised.
    """

    async def test_admin_session_cookie_is_allowed(
        self,
        http_client: httpx.AsyncClient,
    ) -> None:
        """A cookie whose user has ``users.role = admin`` passes the admin gate.

        The session path identifies the principal but carries no email, so the
        success contract here is the user-id header only — X-WEBAUTH-USER is
        the JWT/execution-token contract.
        """
        cookie = await _seed_session_cookie(http_client, "admin")
        response = await http_client.get(
            f"{PLATFORM_ADMIN_URL}/grafana",
            headers={"cookie": cookie},
            timeout=10.0,
        )
        assert response.status_code == 200, response.text
        assert response.headers.get("x-fangorn-user-id")

    @pytest.mark.failure_mode
    async def test_analyst_session_cookie_is_denied(
        self,
        http_client: httpx.AsyncClient,
    ) -> None:
        """A cookie whose user has ``users.role = analyst`` is refused.

        The session is authentic — the same cookie yields 200 on the admin
        variant only when the stored role is admin — so this pins the denial
        to the stored-role resolution, not to cookie validation.
        """
        cookie = await _seed_session_cookie(http_client, "analyst")
        response = await http_client.get(
            f"{PLATFORM_ADMIN_URL}/grafana",
            headers={"cookie": cookie},
            timeout=10.0,
        )
        assert response.status_code == 403, response.text
        assert "Platform administrator role required" in response.json()["error"]


# =============================================================================
# Auditing
# =============================================================================


class TestPlatformAdminAuditing:
    """Both allow and deny decisions on the admin variant land in the audit log."""

    @pytest.mark.skipif(
        os.getenv("FANGORN_ENV") in ("review", "integ", "prod"),
        reason="Requires direct PostgreSQL access (not available in cloud envs)",
    )
    async def test_decisions_are_audited(
        self,
        http_client: httpx.AsyncClient,
        admin_token: str,
        auth_token: str,
    ) -> None:
        """One allowed (admin) and one denied (analyst) call are both recorded.

        The audit resource is keyed off x-forwarded-uri (what Envoy forwards),
        so a unique value isolates this test's rows in the append-only log.
        Audit rows are append-only by design — no cleanup.
        """
        unique_uri = f"/grafana/test-audit-{uuid.uuid4().hex[:12]}"

        allowed = await http_client.get(
            f"{PLATFORM_ADMIN_URL}/grafana",
            headers={
                "Authorization": f"Bearer {admin_token}",
                "x-forwarded-uri": unique_uri,
            },
            timeout=10.0,
        )
        assert allowed.status_code == 200, allowed.text
        admin_principal_id = allowed.headers["x-fangorn-user-id"]

        denied = await http_client.get(
            f"{PLATFORM_ADMIN_URL}/grafana",
            headers={
                "Authorization": f"Bearer {auth_token}",
                "x-forwarded-uri": unique_uri,
            },
            timeout=10.0,
        )
        assert denied.status_code == 403, denied.text

        # The 403 carries no identity header; resolve the analyst's principal
        # id from the plain path (same token, same principal).
        plain = await http_client.get(
            f"{EXT_AUTHZ_URL}/test",
            headers={"Authorization": f"Bearer {auth_token}"},
            timeout=10.0,
        )
        assert plain.status_code == 200, plain.text
        analyst_principal_id = plain.headers["x-fangorn-user-id"]

        rows = await _fetch_audit_rows(f"ext-authz:{unique_uri}")
        by_principal = {r["principal_id"]: r for r in rows}
        assert admin_principal_id in by_principal, (
            f"No audit row for the allowed admin decision; got {rows}"
        )
        assert by_principal[admin_principal_id]["decision"] == "allowed"
        assert analyst_principal_id in by_principal, (
            f"No audit row for the denied analyst decision; got {rows}"
        )
        assert by_principal[analyst_principal_id]["decision"] == "denied"
        assert by_principal[analyst_principal_id]["reason"] == (
            "Platform admin required: principal is not a platform admin"
        )


# =============================================================================
# Gateway-level Grafana route
# =============================================================================


class TestGatewayGrafanaRoute:
    """The /grafana route at the gateway admits a platform admin.

    Both tests assert exact statuses from Grafana itself, so they additionally
    gate on ``require_grafana``: a deployment with observability disabled has
    no Grafana route and must skip rather than fail on the gateway's 404.
    """

    @pytest.mark.usefixtures("require_grafana")
    async def test_gateway_grafana_admits_an_admin(
        self,
        http_client: httpx.AsyncClient,
        admin_token: str,
    ) -> None:
        """An admin is never refused at the gateway's Grafana door.

        Holds under either SecurityPolicy generation: the admin passes both
        the membership-only ext_authz path and the /platform-admin one, so
        this asserts the same contract whether or not the gateway chart in
        the cluster is current. The analyst's denial is the half that depends
        on the chart, so it is asserted below rather than here.
        """
        response = await http_client.get(
            f"{GATEWAY_URL}/grafana",
            headers={"Authorization": f"Bearer {admin_token}"},
            timeout=10.0,
            follow_redirects=True,
        )
        assert response.status_code not in (401, 403), (
            f"Admin was refused at the Grafana gateway route: "
            f"{response.status_code} {response.text[:200]}"
        )
        assert response.status_code == 200, (
            f"Grafana behind the gateway did not serve the admin: "
            f"{response.status_code} {response.text[:200]}"
        )

    @pytest.mark.usefixtures("require_grafana")
    async def test_gateway_grafana_denies_an_analyst(
        self,
        http_client: httpx.AsyncClient,
        auth_token: str,
    ) -> None:
        """Workspace authority does not open the Grafana door.

        This is the half that needs the current gateway chart: under the
        membership-only SecurityPolicy the analyst was admitted, so a 200 here
        means the cluster's Grafana policy still points at the plain
        ext-authz path rather than /platform-admin.
        """
        response = await http_client.get(
            f"{GATEWAY_URL}/grafana",
            headers={"Authorization": f"Bearer {auth_token}"},
            timeout=10.0,
            follow_redirects=True,
        )
        assert response.status_code == 403, (
            f"Analyst was not refused at the Grafana gateway route: "
            f"{response.status_code} {response.text[:200]}"
        )
