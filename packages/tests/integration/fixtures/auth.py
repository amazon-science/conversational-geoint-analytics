"""Authentication and authorization fixtures for integration tests.

All token acquisition is delegated to the AuthProvider abstraction
(auth_provider.py), which auto-detects Cognito vs Keycloak.

This module provides:
- Token fixtures for each test user role
- Authenticated HTTP clients (with retry on transient 403/503)
- Workspace resolution from Warden
- Multi-user fixtures for workspace isolation tests
"""

import asyncio
import base64
import hashlib
import hmac
import os
import shutil
import subprocess
import uuid
from collections.abc import AsyncGenerator, Callable

import httpx
import pytest

from fangorn.heartwood.models.delegation import SCHEDULED_EXECUTION_SERVICE_SCOPE

from ._health import require_reachable
from .auth_provider import TEST_USERS, AuthProvider
from .clients import create_retry_client
from .services import GATEWAY_URL, SERVICES

# Re-export credential constants (used in conftest imports)
TEST_USER_WS1 = TEST_USERS["test-user-ws1"]
TEST_USER_WS2 = TEST_USERS["test-user-ws2"]
TEST_ROLE_VIEWER = TEST_USERS["test-role-viewer"]
TEST_ROLE_MEMBER = TEST_USERS["test-role-editor"]
TEST_NEW_USER = TEST_USERS["test-new-user"]
TEST_ADMIN = TEST_USERS["admin"]

# Retry config for Warden workspace resolution.
#
# A pipeline run gets one shot to resolve a workspace before all
# downstream tests skip on fixture-setup error, so the retry window
# must cover the longest realistic transient: a Warden replica
# rolling over (~30s for the new pod to pass startup probe) while
# the Service still load-balances to the bad endpoint. 12 attempts ×
# 5s delay = 60s; combined with 10s per-request timeout = ~3 min
# worst case before we give up. Cheaper than a flaky pipeline.
#
# Exponential backoff would let one slow request swallow the whole
# budget. Fixed cadence is intentional — Warden's /authorize is
# cheap when healthy and we want consistent retry pacing.
_WARDEN_RETRIES = 12
_WARDEN_RETRY_DELAY = 5.0
_WARDEN_TRANSIENT_STATUSES = frozenset({502, 503, 504})

# Shared secret the UI's test-seed endpoint requires (sent as the
# x-test-seed-secret header). Mirror packages/ui/app/tests/e2e/auth.setup.ts:
# default to the committed local-dev value so `make integ` against `make dev`
# needs no extra setup; integ/review CI exports TEST_SEED_SECRET from the
# fangorn-test-seed-secret Secret the target's UI reads.
TEST_SEED_SECRET = os.getenv(
    "TEST_SEED_SECRET",
    "fangorn-dev-test-seed-secret-do-not-use-in-production!",
)

# Where the running Warden reads the UI's better-auth secret from, for tests that
# sign a session cookie themselves (see ``session_cookie_secret``).
PLATFORM_NAMESPACE = os.getenv("FANGORN_PLATFORM_NAMESPACE", "fangorn-platform")
WARDEN_DEPLOYMENT = os.getenv("FANGORN_WARDEN_DEPLOYMENT", "fangorn-warden")
_SESSION_SECRET_ENV_VARS = ("FANGORN_SESSION_COOKIE_SECRET",)


# =============================================================================
# Helpers
# =============================================================================


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _authenticated_client(
    token: str, workspace_id: str | None = None
) -> httpx.AsyncClient:
    """Create an authenticated httpx client with retry transport.

    ``workspace_id`` is sent as ``X-Fangorn-Workspace`` on every request unless
    the request names its own: Warden refuses an identity token that names none.
    """
    headers = _auth_headers(token)
    if workspace_id:
        headers["X-Fangorn-Workspace"] = workspace_id
    return create_retry_client(headers=headers)


async def ensure_personal_workspace(
    client: httpx.AsyncClient,
    token: str,
    *,
    error_subject: str,
) -> dict:
    """POST /api/v1/workspaces/personal with retry across the transient window.

    Returns the caller's personal workspace, provisioning it on first call. It
    cannot be archived, so it is a stable home that no concurrent run's teardown
    can remove.

    Retries on:
      - HTTP 502/503/504 (gateway / Warden flapping mid-deploy)
      - httpx connect/read/network errors (LB endpoint flap, TLS reset)

    Does NOT retry on 4xx — those are real client errors and retrying
    them just delays a clear failure message. Raises AssertionError after the
    budget is exhausted, with the last error so failing pipelines surface the
    actual cause.
    """
    warden = SERVICES["warden"]
    last_error: str | None = None
    for attempt in range(_WARDEN_RETRIES):
        try:
            response = await client.post(
                f"{warden.url}/api/v1/workspaces/personal",
                headers={"Authorization": f"Bearer {token}"},
                timeout=10.0,
            )
        except (
            httpx.ConnectError,
            httpx.ReadError,
            httpx.RemoteProtocolError,
            httpx.ReadTimeout,
            httpx.ConnectTimeout,
        ) as e:
            last_error = f"network error: {type(e).__name__}: {e}"
        else:
            if response.status_code in (200, 201):
                return response.json()["workspace"]
            if response.status_code in _WARDEN_TRANSIENT_STATUSES:
                last_error = f"{response.status_code} {response.text[:200]}"
            else:
                raise AssertionError(
                    f"{error_subject}: {response.status_code} {response.text[:200]}"
                )
        if attempt < _WARDEN_RETRIES - 1:
            await asyncio.sleep(_WARDEN_RETRY_DELAY)
    raise AssertionError(
        f"{error_subject} failed after {_WARDEN_RETRIES} attempts "
        f"(~{int(_WARDEN_RETRIES * _WARDEN_RETRY_DELAY)}s window): {last_error}"
    )


async def _resolve_workspace(
    client: httpx.AsyncClient,
    token: str,
    username: str,
) -> str:
    """The user's personal workspace id."""
    workspace = await ensure_personal_workspace(
        client,
        token,
        error_subject=f"Personal workspace resolution for '{username}'",
    )
    return workspace["id"]


async def create_isolated_workspace(
    client: httpx.AsyncClient,
    token: str,
    *,
    name: str,
) -> str:
    """Mint a fresh ``team`` workspace and return its id.

    Per-run isolation boundary: tests that would otherwise share a user's
    fixed home workspace mint their own instead, so a parallel run's teardown
    can't delete a concurrent run's datasets. Any authenticated user may
    create a ``team`` workspace and becomes its owner (no admin role needed).

    Retries across the same transient window as workspace resolution so a
    Warden replica rolling over mid-run doesn't fail the whole module.
    """
    warden = SERVICES["warden"]
    last_error: str | None = None
    for attempt in range(_WARDEN_RETRIES):
        try:
            response = await client.post(
                f"{warden.url}/api/v1/workspaces",
                json={"name": name},
                headers={"Authorization": f"Bearer {token}"},
                timeout=10.0,
            )
        except (
            httpx.ConnectError,
            httpx.ReadError,
            httpx.RemoteProtocolError,
            httpx.ReadTimeout,
            httpx.ConnectTimeout,
        ) as e:
            last_error = f"network error: {type(e).__name__}: {e}"
        else:
            if response.status_code == 201:
                data = response.json()
                # CreateWorkspaceResponse wraps the workspace under "workspace".
                workspace = data.get("workspace", data)
                return workspace["id"]
            if response.status_code in _WARDEN_TRANSIENT_STATUSES:
                last_error = f"{response.status_code} {response.text[:200]}"
            else:
                raise AssertionError(
                    f"workspace creation ({name!r}): "
                    f"{response.status_code} {response.text[:200]}"
                )
        if attempt < _WARDEN_RETRIES - 1:
            await asyncio.sleep(_WARDEN_RETRY_DELAY)
    raise AssertionError(
        f"workspace creation ({name!r}) failed after {_WARDEN_RETRIES} "
        f"attempts (~{int(_WARDEN_RETRIES * _WARDEN_RETRY_DELAY)}s window): "
        f"{last_error}"
    )


async def delete_isolated_workspace(
    client: httpx.AsyncClient,
    token: str,
    workspace_id: str,
) -> None:
    """Soft-delete an isolated workspace (best-effort teardown).

    DELETE sets ``archived_at`` — the store filters archived workspaces out
    of authz decisions, so this fully retires the run's boundary and GCs the
    datasets created inside it. Swallows errors: a teardown failure must not
    mask a test-body failure.
    """
    warden = SERVICES["warden"]
    try:
        await client.delete(
            f"{warden.url}/api/v1/workspaces/{workspace_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0,
        )
    except Exception:
        pass


async def list_workspaces(
    client: httpx.AsyncClient,
    warden_url: str,
    token: str | None = None,
    *,
    max_pages: int = 20,
) -> dict[str, dict]:
    """Every workspace ``GET /workspaces`` lists for the caller, keyed by id.

    Follows ``next_cursor`` to the last page. The shared test users accumulate
    workspaces across runs and the listing is ordered by recency, so reading one
    page makes an ``in`` check flaky and lets a ``not in`` check pass vacuously.
    ``token`` is sent as the bearer; omit it when ``client`` already carries one.
    ``max_pages`` bounds the walk so a pagination bug fails loudly instead of
    hanging or returning a truncated listing.
    """
    headers = {"Authorization": f"Bearer {token}"} if token else None
    listed: dict[str, dict] = {}
    cursor: str | None = None
    for _ in range(max_pages):
        params: dict[str, object] = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        response = await client.get(
            f"{warden_url}/api/v1/workspaces",
            params=params,
            headers=headers,
            timeout=10.0,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        listed.update((w["id"], w) for w in body["items"])
        cursor = body.get("next_cursor")
        if not body.get("has_more") or not cursor:
            return listed
    raise AssertionError(
        f"workspace listing did not terminate within {max_pages} pages "
        f"({len(listed)} rows collected) — suspect a pagination bug"
    )


async def resolve_user_id(client: httpx.AsyncClient, token: str) -> str:
    """Resolve the user ID an identity token authenticates as."""
    workspace = await ensure_personal_workspace(
        client,
        token,
        error_subject="User ID resolution",
    )
    return workspace["owner_id"]


async def seed_session(
    client: httpx.AsyncClient, platform_role: str = "admin"
) -> tuple[dict[str, str], str]:
    """Seed an interactive-user session through the UI's test-seed endpoint.

    ``platform_role`` is the seeded user's platform role: ``admin`` is a
    platform administrator, ``analyst`` holds no platform role, so only its
    workspace roles decide what it may do.

    Returns ``(session_cookies, user_id)``. Skips the test when the UI's
    test-seed endpoint is disabled (no way to mint a session).
    """
    seed = await client.post(
        f"{GATEWAY_URL}/api/auth/test-seed",
        json={"role": platform_role},
        headers={"x-test-seed-secret": TEST_SEED_SECRET},
        timeout=10.0,
    )
    if seed.status_code == 404 or (
        seed.status_code == 200 and not seed.json().get("success")
    ):
        pytest.skip(
            "test-seed endpoint disabled (set ENABLE_TEST_SEED=true on UI) — "
            "cannot mint an interactive session for the session-exchange flow"
        )
    assert seed.status_code == 200, f"test-seed failed: {seed.text}"
    data = seed.json()
    return {data["cookieName"]: data["sessionToken"]}, data["userId"]


async def seed_member_session(
    client: httpx.AsyncClient,
    admin_auth_token: str,
    workspace_id: str,
    role: str,
    platform_role: str = "admin",
) -> tuple[dict[str, str], str]:
    """Seed an interactive-user session and add the user to a workspace.

    Warden's ``/token/exchange`` is restricted to service principals
    (``restrict_exchange_to_services``); interactive (human) users must go
    through the session flow instead — a signed session cookie is exchanged at
    ``POST /token/sessions`` for a scoped execution token (see
    ``test_session_exchange.py``).

    Returns ``(session_cookies, user_id)``. Skips the test when the UI's
    test-seed endpoint is disabled (no way to mint a session).

    Shared by the warden session-flow tests; ``test_resource_permissions``
    wraps this and adds the token-exchange step.
    """
    cookies, user_id = await seed_session(client, platform_role)
    add = await client.post(
        f"{GATEWAY_URL}/warden/api/v1/workspaces/{workspace_id}/members",
        json={"user_id": user_id, "role": role},
        headers={"Authorization": f"Bearer {admin_auth_token}"},
        timeout=10.0,
    )
    assert add.status_code in (201, 409), f"Adding {role} failed: {add.text}"
    return cookies, user_id


# =============================================================================
# Primary Authentication Fixtures
# =============================================================================


@pytest.fixture
async def auth_token(auth_provider: AuthProvider) -> str:
    """Access token for the default test user (analyst)."""
    return await auth_provider.get_token("analyst")


@pytest.fixture
def auth_headers(auth_token: str, workspace_id: str) -> dict[str, str]:
    """Bearer token headers, declaring the analyst's personal workspace."""
    return {**_auth_headers(auth_token), "X-Fangorn-Workspace": workspace_id}


@pytest.fixture
async def authenticated_client(
    auth_token: str,
    workspace_id: str,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Analyst client, in the analyst's personal workspace unless a request names
    another. Retries on transient 403/503."""
    async with _authenticated_client(auth_token, workspace_id) as client:
        yield client


# =============================================================================
# Identity-Store and Session-Cookie Fixtures
# =============================================================================


def read_session_cookie_secret() -> str:
    """The UI's better-auth secret, the key Warden verifies session cookies with.

    Prefers an explicit ``FANGORN_SESSION_COOKIE_SECRET`` (a shell's
    ``JWT_SECRET`` may not be what was deployed); otherwise reads
    ``WARDEN_SESSION_COOKIE_SECRET`` from the running Warden pod with a
    read-only ``kubectl exec ... printenv``, which resolves a literal value and
    a ``secretKeyRef`` alike.

    Tooling gaps — no kubectl, a cluster it cannot reach, no permission to exec
    — skip. Once kubectl has answered, a missing Warden deployment fails through
    ``require_reachable``, and a Warden without the variable fails outright: it
    refuses every session cookie, which is a broken deployment, not a gap.

    Returns:
        The secret.
    """
    for var in _SESSION_SECRET_ENV_VARS:
        value = os.getenv(var, "").strip()
        if value:
            return value
    how = (
        "set FANGORN_SESSION_COOKIE_SECRET (the UI's JWT_SECRET) or grant "
        f"kubectl exec on {PLATFORM_NAMESPACE}/deploy/{WARDEN_DEPLOYMENT}"
    )
    if shutil.which("kubectl") is None:
        pytest.skip(f"kubectl not available to read the session secret: {how}")
    try:
        result = subprocess.run(
            [
                "kubectl",
                "exec",
                "-n",
                PLATFORM_NAMESPACE,
                f"deploy/{WARDEN_DEPLOYMENT}",
                "-c",
                "warden",
                "--",
                "printenv",
                "WARDEN_SESSION_COOKIE_SECRET",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (subprocess.SubprocessError, OSError) as e:
        pytest.skip(f"kubectl cannot reach the cluster ({e}): {how}")
    stderr = result.stderr.strip()
    if result.returncode != 0 and stderr:
        lowered = stderr.lower()
        require_reachable(
            "notfound" not in lowered and "not found" not in lowered,
            f"No Warden deployment {PLATFORM_NAMESPACE}/deploy/{WARDEN_DEPLOYMENT} "
            f"to read the session secret from ({stderr})",
        )
        pytest.skip(f"kubectl cannot read the Warden pod ({stderr}): {how}")
    secret = result.stdout.strip()
    if not secret:
        pytest.fail(
            "Warden has no WARDEN_SESSION_COOKIE_SECRET, so it refuses every "
            "session cookie: the deployment must give it the UI's JWT_SECRET"
        )
    return secret


def sign_cookie_value(token: str, secret: str) -> str:
    """Sign a session token as better-auth does: ``token.base64(HMAC-SHA256)``.

    Args:
        token: The session token (the ``sessions.token`` column).
        secret: The signing key.

    Returns:
        The cookie value.
    """
    mac = hmac.new(secret.encode(), token.encode(), hashlib.sha256).digest()
    return f"{token}.{base64.b64encode(mac).decode()}"


@pytest.fixture
async def service_client(
    auth_provider: AuthProvider,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """A client bearing the UI's own IdP client token (client_credentials).

    Warden's identity store (``/user``, ``/sessions``, ``/account``,
    ``/verification``) admits only the UI's client, by name
    (``WARDEN_IDENTITY_STORE_PRINCIPALS``). Tests that seed or read that store
    directly stand in for the UI's adapter with the same client: Keycloak's
    ``fangorn-api`` (``service-account-fangorn-api``), and on Cognito the admin
    test client, which review and integ deploy as the UI's service client.
    """
    token = await auth_provider.get_service_token()
    async with _authenticated_client(token) as client:
        yield client


@pytest.fixture(scope="session")
def session_cookie_secret() -> str:
    """The key the running Warden verifies better-auth session cookies with.

    Skips only when the tooling to read it is missing; fails when Warden is
    reachable but has none (see ``read_session_cookie_secret``).
    """
    return read_session_cookie_secret()


@pytest.fixture
def sign_session_cookie(session_cookie_secret: str) -> Callable[[str], str]:
    """Sign a session token as the UI's better-auth does at sign-in.

    Warden names a session only for a cookie signed with the UI's secret, so a
    test that writes a session row through ``service_client`` signs its cookie
    with this; an unsigned or wrongly-signed cookie for the same row is refused.
    """

    def sign(token: str) -> str:
        return sign_cookie_value(token, session_cookie_secret)

    return sign


# =============================================================================
# Workspace Fixtures
# =============================================================================


@pytest.fixture
async def workspace_id(
    http_client: httpx.AsyncClient,
    auth_token: str,
) -> str:
    """The analyst's personal workspace — stable, since it cannot be archived."""
    return await _resolve_workspace(http_client, auth_token, "analyst")


@pytest.fixture
async def isolated_workspace_id(
    auth_provider: AuthProvider,
) -> AsyncGenerator[str, None]:
    """A freshly-minted workspace, isolated from the shared analyst home one.

    Use in place of ``workspace_id`` for any analyst-authenticated test whose
    behaviour depends on the workspace's contents — e.g. one that lists or seeds
    datasets. In the shared home workspace, concurrent CI jobs seed data and
    ``ListWorkspaceDatasets`` can balloon past the agent's context window
    mid-run, so such tests pass in isolation and flake under concurrency (the
    failure mode the retired flow suite's conftest existed to prevent). The
    analyst owns the ``team`` workspace it mints, so ``authenticated_client``
    can drive it; it's deleted on teardown.
    """
    token = await auth_provider.get_token("analyst")
    async with httpx.AsyncClient(timeout=30.0) as client:
        ws_id = await create_isolated_workspace(
            client, token, name=f"isolated-{uuid.uuid4().hex[:8]}"
        )
        try:
            yield ws_id
        finally:
            await delete_isolated_workspace(client, token, ws_id)


@pytest.fixture
def workspace_headers(workspace_id: str) -> dict[str, str]:
    """Headers with workspace context (no auth)."""
    return {"X-Fangorn-Workspace": workspace_id, "Content-Type": "application/json"}


@pytest.fixture
def authenticated_workspace_headers(
    auth_token: str,
    workspace_id: str,
) -> dict[str, str]:
    """Headers with both authentication and workspace context."""
    return {
        "Authorization": f"Bearer {auth_token}",
        "X-Fangorn-Workspace": workspace_id,
        "Content-Type": "application/json",
    }


# =============================================================================
# Multi-User Fixtures (workspace isolation tests)
# =============================================================================


@pytest.fixture
def keycloak_token_url() -> str:
    """Keycloak token endpoint URL."""
    keycloak = SERVICES["keycloak"]
    realm = os.getenv("KEYCLOAK_REALM", "fangorn")
    return f"{keycloak.url}/realms/{realm}/protocol/openid-connect/token"


@pytest.fixture
async def execution_token(
    http_client: httpx.AsyncClient,
    auth_provider: AuthProvider,
) -> str:
    """Warden execution token via service account + token exchange.

    System workspace tokens require a service account (client_credentials),
    not a user account.
    """
    identity_token = await auth_provider.get_service_token()
    warden_url = f"{GATEWAY_URL}/warden"
    response = await http_client.post(
        f"{warden_url}/api/v1/token/exchange",
        json={
            "scope": ["service", "mlflow:read", "mlflow:write"],
            "workspace_id": "system",
        },
        headers={"Authorization": f"Bearer {identity_token}"},
        timeout=10.0,
    )
    response.raise_for_status()
    return response.json()["access_token"]


@pytest.fixture
async def ws1_auth_token(auth_provider: AuthProvider) -> str:
    return await auth_provider.get_token("test-user-ws1")


@pytest.fixture
async def ws2_auth_token(auth_provider: AuthProvider) -> str:
    return await auth_provider.get_token("test-user-ws2")


@pytest.fixture
async def ws1_client(
    ws1_auth_token: str,
    ws1_workspace_id: str,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    async with _authenticated_client(ws1_auth_token, ws1_workspace_id) as client:
        yield client


@pytest.fixture
async def ws2_client(
    ws2_auth_token: str,
    ws2_workspace_id: str,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    async with _authenticated_client(ws2_auth_token, ws2_workspace_id) as client:
        yield client


@pytest.fixture
async def ws1_workspace_id(http_client: httpx.AsyncClient, ws1_auth_token: str) -> str:
    return await _resolve_workspace(http_client, ws1_auth_token, "test-user-ws1")


@pytest.fixture
async def ws2_workspace_id(http_client: httpx.AsyncClient, ws2_auth_token: str) -> str:
    return await _resolve_workspace(http_client, ws2_auth_token, "test-user-ws2")


# =============================================================================
# Role-Specific Fixtures
# =============================================================================


@pytest.fixture
async def role_viewer_token(auth_provider: AuthProvider) -> str:
    return await auth_provider.get_token("test-role-viewer")


@pytest.fixture
async def role_member_token(auth_provider: AuthProvider) -> str:
    return await auth_provider.get_token("test-role-editor")


@pytest.fixture
async def role_viewer_user_id(
    http_client: httpx.AsyncClient, role_viewer_token: str
) -> str:
    return await resolve_user_id(http_client, role_viewer_token)


@pytest.fixture
async def role_member_user_id(
    http_client: httpx.AsyncClient, role_member_token: str
) -> str:
    return await resolve_user_id(http_client, role_member_token)


@pytest.fixture
async def role_viewer_client(
    role_viewer_token: str,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    async with _authenticated_client(role_viewer_token) as client:
        yield client


@pytest.fixture
async def role_member_client(
    role_member_token: str,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    async with _authenticated_client(role_member_token) as client:
        yield client


# =============================================================================
# Admin Fixtures
# =============================================================================


@pytest.fixture
async def admin_token(auth_provider: AuthProvider) -> str:
    return await auth_provider.get_token("admin")


@pytest.fixture
async def admin_client(
    admin_token: str,
    admin_workspace_id: str,
) -> AsyncGenerator[httpx.AsyncClient, None]:
    async with _authenticated_client(admin_token, admin_workspace_id) as client:
        yield client


@pytest.fixture
async def admin_workspace_id(http_client: httpx.AsyncClient, admin_token: str) -> str:
    """Workspace ID for the platform admin (admin).

    Acting as the admin means naming the admin's *own* workspace. Sending the
    ``workspace_id`` fixture (the analyst's) with an admin token produces a
    workspace-membership denial from AuthMiddleware — also a 403, so a test
    gated on platform admin would appear to pass for entirely the wrong reason.
    """
    return await _resolve_workspace(http_client, admin_token, "admin")


# =============================================================================
# Scheduled Execution (the only delegated-token path)
# =============================================================================

WORKER_SA_NAMESPACE = "fangorn-platform"
WARDEN_SA_AUDIENCE = "warden"
# The service scope /executions/scheduled requires of its caller, from the one
# definition both services use.
SCHEDULED_EXECUTION_SCOPE = SCHEDULED_EXECUTION_SERVICE_SCOPE
# The chart default, used only when the deployment cannot be read.
_DEFAULT_WORKER_SERVICE_ACCOUNT = "fangorn-entmoot-worker"
_WORKER_DEPLOYMENT = "fangorn-entmoot-worker"


def worker_service_account() -> str:
    """The ServiceAccount the deployed worker actually runs as.

    Read off the live Deployment rather than hardcoded, because it is not the
    same name everywhere: `warden.serviceToken.workerServiceAccountName`
    overrides it to `fangorn-platform` in the integ, review and template
    overlays, and those are the only accounts their `accountScopes` grant
    `worker:execute`. A hardcoded `fangorn-entmoot-worker` therefore mints a
    token Warden refuses outside local k3s — the test would fail for a reason
    that has nothing to do with what it covers.

    `FANGORN_WORKER_SERVICE_ACCOUNT` overrides, for a runner that has the
    gateway but no cluster read.
    """
    override = os.environ.get("FANGORN_WORKER_SERVICE_ACCOUNT")
    if override:
        return override
    try:
        result = subprocess.run(
            [
                "kubectl",
                "get",
                "deploy",
                _WORKER_DEPLOYMENT,
                "-n",
                WORKER_SA_NAMESPACE,
                "-o",
                "jsonpath={.spec.template.spec.serviceAccountName}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return _DEFAULT_WORKER_SERVICE_ACCOUNT
    name = result.stdout.strip()
    if result.returncode != 0 or not name:
        return _DEFAULT_WORKER_SERVICE_ACCOUNT
    return name


def mint_service_account_token(
    sa_name: str | None = None,
    audience: str = WARDEN_SA_AUDIENCE,
) -> str:
    """Mint a ServiceAccount token bound to ``audience`` via kubectl.

    Equivalent to what the pod's projected-token volume mounts.

    A missing kubectl is a missing *tool* and skips. Anything kubectl itself
    refuses — the ServiceAccount renamed or moved, the namespace wrong, RBAC
    withdrawn — **fails**: those are deployment regressions, and they are
    exactly what the tests calling this exist to catch. Treating them as a skip
    greens the pipeline on the failure it was built to report, and the careful
    assertions downstream are never reached.

    An unreachable cluster skips only OUTSIDE CI, where a partial local stack is
    a normal state. Inside CI it fails: the job is given a kubeconfig on purpose,
    and a skip there is how these tests passed without running for weeks. If a
    later CI change drops the kubeconfig, this says so instead of going quiet.
    """
    sa_name = sa_name or worker_service_account()
    try:
        result = subprocess.run(
            [
                "kubectl",
                "create",
                "token",
                sa_name,
                "-n",
                WORKER_SA_NAMESPACE,
                "--audience",
                audience,
                "--duration",
                "600s",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except FileNotFoundError as e:
        pytest.skip(f"kubectl unavailable for SA-token minting: {e}")
    except subprocess.TimeoutExpired as e:
        # A hung or unreachable API server, not a missing tool — so it follows
        # the same rule as a refusal below: skip only outside CI.
        if os.environ.get("CI"):
            pytest.fail(f"kubectl timed out minting an SA token in CI: {e}")
        pytest.skip(f"kubectl timed out for SA-token minting: {e}")
    if result.returncode != 0:
        stderr = result.stderr.strip()
        unreachable = any(
            marker in stderr.lower()
            for marker in ("connection refused", "no such host", "unable to connect")
        )
        if (unreachable or "kubeconfig" in stderr.lower()) and not os.environ.get("CI"):
            pytest.skip(f"No cluster access for SA-token minting: {stderr}")
        pytest.fail(
            f"kubectl could not mint a token for ServiceAccount "
            f"{sa_name!r} in namespace {WORKER_SA_NAMESPACE!r} — the SA is "
            f"renamed, moved, or no longer grantable: {stderr}"
        )
    return result.stdout.strip()


async def worker_service_token(client: httpx.AsyncClient) -> str:
    """A ``worker:execute``-scoped service token, via real k8s TokenReview.

    Mints the worker SA token and exchanges it at ``/token/service`` — the same
    path the worker fleet uses — so the returned Bearer carries the SA identity
    and the deployed ``worker:execute`` grant, not a hand-built claim.
    """
    sa_token = mint_service_account_token()
    warden = SERVICES["warden"]
    response = await client.post(
        f"{warden.url}/api/v1/token/service",
        json={"scope": [SCHEDULED_EXECUTION_SCOPE], "workspace_id": "system"},
        headers={"Authorization": f"Bearer {sa_token}"},
        timeout=15.0,
    )
    assert response.status_code == 200, (
        f"Could not vend a {SCHEDULED_EXECUTION_SCOPE} service token (got "
        f"{response.status_code}: {response.text}). If 403, the deployed "
        f"serviceToken.accountScopes no longer grant {worker_service_account()} "
        f"{SCHEDULED_EXECUTION_SCOPE}."
    )
    return response.json()["access_token"]


async def mint_scheduled_execution_token(
    client: httpx.AsyncClient,
    *,
    principal_id: str,
    workspace_id: str,
    scopes: list[str] | None = None,
    resource_type: str = "script",
    resource_id: str | None = None,
) -> str:
    """Mint a delegated execution token acting AS ``principal_id``.

    ``POST /executions/scheduled`` is the one path that issues a token carrying
    a ``delegate_id``: authority is derived from the principal's LIVE workspace
    membership, so the principal must be an active member of an active
    ``workspace_id`` and ``scopes`` must sit within that role's ceiling. There
    is no grant to create or revoke, so callers need no teardown.
    """
    worker_token = await worker_service_token(client)
    warden = SERVICES["warden"]
    response = await client.post(
        f"{warden.url}/api/v1/executions/scheduled",
        json={
            "principal_id": principal_id,
            "workspace_id": workspace_id,
            "scopes": scopes if scopes is not None else ["read"],
            "resource_type": resource_type,
            "resource_id": resource_id or f"itest-{uuid.uuid4().hex[:8]}",
        },
        headers={"Authorization": f"Bearer {worker_token}"},
        timeout=15.0,
    )
    assert response.status_code == 200, (
        f"Scheduled-execution mint failed for {principal_id} in {workspace_id}: "
        f"{response.status_code} {response.text}"
    )
    return response.json()["token"]


# =============================================================================
# New User (IDP-known, no Fangorn state)
# =============================================================================


@pytest.fixture
async def new_user_token(auth_provider: AuthProvider) -> str:
    """Token for test-new-user. First /authorize call triggers auto-provisioning."""
    return await auth_provider.get_token("test-new-user")
