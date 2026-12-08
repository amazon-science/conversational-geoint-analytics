"""Live auth-perimeter sweep.

The end-to-end contract that every protected endpoint rejects unauthenticated
access and every intentionally-public one allows it, exercised against a running
deployment. This is the layer the per-service unit guards
(``src/<svc>/tests/api/test_auth_perimeter.py``) cannot cover: those catch
*code* drift pre-deploy; this catches *gateway/config* drift post-deploy — a
missing ext_authz SecurityPolicy, a route that regained public access, a broken
docs ``root_path``.

Representativeness: the gateway edge (NLB TLS, the docs ext_authz policies, the
:3000 listener gate) only renders for a LoadBalancer + hostname deployment, so
this sweep is meaningful against a **review slot with the branch deployed**, not
a bare local k3s (which serves the plain-HTTP :3000 listener with none of that).

The expected statuses below are the reviewed baseline; confirm them on the first
review-slot run and pin any that differ (they are ground truth, like the eval
datasets — a drift here is a real regression, not a reason to loosen the assert).
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

# (method, path, expected_status_when_unauthenticated)
#   401 — Bearer-only AuthMiddleware (xylem/entmoot) with no Authorization header
#   422 — Warden routes: get_current_user declares Authorization as a required
#         Header(...), so a missing header is a validation error (Warden has no
#         AuthMiddleware)
#   401 — Warden's identity store (users/sessions/accounts/verifications):
#         require_service_principal takes an optional Authorization header and
#         refuses a missing bearer with 401
#   403 — gateway ext_authz denial (docs, MLflow, Grafana) via Warden
#   401 — test-seed with no x-test-seed-secret header
PROTECTED_ENDPOINTS = [
    ("GET", "/xylem/api/v1/datasets", 401),
    ("GET", "/entmoot/api/v1/sessions", 401),
    ("GET", "/warden/api/v1/workspaces", 422),
    ("GET", "/warden/api/v1/user", 401),
    ("GET", "/warden/api/v1/sessions", 401),
    ("GET", "/warden/api/v1/account", 401),
    ("GET", "/warden/api/v1/verification", 401),
    ("GET", "/xylem/docs", 403),
    ("GET", "/xylem/openapi.json", 403),
    ("GET", "/entmoot/docs", 403),
    ("GET", "/warden/docs", 403),
    ("POST", "/api/auth/test-seed", 401),
]

# Protected routes that only EXIST when their feature flag is on. They are held
# to the same 403 as everything above, but each is paired with its ``require_*``
# gate rather than listed in PROTECTED_ENDPOINTS, because when the feature is off
# the chart renders no route at all and the request falls through to the UI
# catch-all, which 307-redirects to `/` — precisely the reason `/healthz` is
# excluded from PUBLIC_ENDPOINTS below. Asserting 403 against the catch-all tests
# the UI, not the perimeter.
#
# The gate is what keeps this honest: it skips ONLY for the
# disabled-in-components.yaml case, and FAILS when the feature is enabled but the
# service is unreachable. A deployed MLflow/Grafana that stops being protected
# still reaches the assert below and still fails it.
FEATURE_GATED_PROTECTED_ENDPOINTS = [
    ("GET", "/mlflow", 403),  # features.mlops
    ("GET", "/grafana", 403),  # features.observability
]

# Intentionally reachable without any credential. NB: `/healthz` (the NLB probe
# route) is deliberately excluded — it only renders when `gateway.hostname` is set
# (LB edge envs); on a review slot with no hostname it falls through to the UI
# catch-all and 307-redirects, so it is not a stable public endpoint to assert.
# The per-service health routes below are the portable public checks.
PUBLIC_ENDPOINTS = [
    ("GET", "/xylem/health", 200),
    ("GET", "/entmoot/health", 200),
    ("GET", "/warden/health", 200),
]

# Docs specs must be authenticated; a dev with a token can build against them.
SPEC_PATHS = ["/xylem/openapi.json", "/entmoot/openapi.json", "/warden/openapi.json"]


@pytest.mark.failure_mode
@pytest.mark.parametrize("method,path,expected", PROTECTED_ENDPOINTS)
async def test_protected_endpoint_rejects_unauthenticated(
    http_client: httpx.AsyncClient,
    gateway_url: str,
    method: str,
    path: str,
    expected: int,
):
    resp = await http_client.request(method, f"{gateway_url}{path}", timeout=15.0)
    assert resp.status_code == expected, (
        f"{method} {path} unauthenticated returned {resp.status_code}, "
        f"expected {expected} (a 2xx here means the endpoint is exposed)"
    )


@pytest.mark.failure_mode
async def test_mlflow_rejects_unauthenticated(
    require_mlflow: None,
    http_client: httpx.AsyncClient,
    gateway_url: str,
):
    """MLflow's ext_authz denial, asserted only where MLflow is deployed."""
    method, path, expected = FEATURE_GATED_PROTECTED_ENDPOINTS[0]
    resp = await http_client.request(method, f"{gateway_url}{path}", timeout=15.0)
    assert resp.status_code == expected, (
        f"{method} {path} unauthenticated returned {resp.status_code}, "
        f"expected {expected} (a 2xx here means the endpoint is exposed)"
    )


@pytest.mark.failure_mode
async def test_grafana_rejects_unauthenticated(
    require_grafana: None,
    http_client: httpx.AsyncClient,
    gateway_url: str,
):
    """Grafana's ext_authz denial, asserted only where Grafana is deployed."""
    method, path, expected = FEATURE_GATED_PROTECTED_ENDPOINTS[1]
    resp = await http_client.request(method, f"{gateway_url}{path}", timeout=15.0)
    assert resp.status_code == expected, (
        f"{method} {path} unauthenticated returned {resp.status_code}, "
        f"expected {expected} (a 2xx here means the endpoint is exposed)"
    )


@pytest.mark.failure_mode
@pytest.mark.parametrize("path", SPEC_PATHS)
async def test_openapi_spec_not_leaked_unauthenticated(
    http_client: httpx.AsyncClient, gateway_url: str, path: str
):
    resp = await http_client.get(f"{gateway_url}{path}", timeout=15.0)
    assert resp.status_code != 200, f"{path} served a spec unauthenticated"
    # Belt-and-suspenders: whatever the denial page is, it must not be the schema.
    body = resp.text.lower()
    assert '"openapi"' not in body and '"paths"' not in body, (
        f"{path} leaked the OpenAPI schema to an unauthenticated caller"
    )


@pytest.mark.parametrize("method,path,expected", PUBLIC_ENDPOINTS)
async def test_public_endpoint_allows_unauthenticated(
    http_client: httpx.AsyncClient,
    gateway_url: str,
    method: str,
    path: str,
    expected: int,
):
    resp = await http_client.request(method, f"{gateway_url}{path}", timeout=15.0)
    assert resp.status_code == expected, (
        f"{method} {path} unauthenticated returned {resp.status_code}, "
        f"expected {expected} (this endpoint must stay public)"
    )


@pytest.mark.parametrize("path", SPEC_PATHS)
async def test_authenticated_caller_can_read_the_spec(
    authenticated_client: httpx.AsyncClient, gateway_url: str, path: str
):
    resp = await authenticated_client.get(f"{gateway_url}{path}", timeout=15.0)
    assert resp.status_code == 200, (
        f"{path} rejected an authenticated caller ({resp.status_code}) — docs are "
        f"meant to be reachable with a token"
    )
    spec = resp.json()
    # Assert it is the real spec (exercises the ext_authz allow path AND the
    # root_path fix that lets the prefixed spec resolve), not just any 200.
    assert "openapi" in spec and "paths" in spec, (
        f"{path} did not return an OpenAPI doc"
    )


async def test_root_hands_off_to_the_idp(
    http_client: httpx.AsyncClient, gateway_url: str
) -> None:
    """An unauthenticated `/` reaches a real IdP authorize URL.

    `proxy.ts` sends `/` to `/api/auth/oauth-start`, which initiates the flow
    server-side so the root returns a scanner-visible auth challenge rather than
    a public 200 whose redirect only happens in client JS.

    Driven end to end on purpose. The unit test for that route mocks
    Better-Auth, and when 1.7 removed the genericOAuth plugin's
    `signInWithOAuth2` method the mock kept supplying it — the unit test stayed
    green while every real login 500d. A hand-rolled double of a third-party API
    cannot tell you the API still exists, so this asserts the handoff against
    the library actually installed.
    """
    start = await http_client.get(f"{gateway_url}/api/auth/oauth-start", timeout=20.0)

    assert start.status_code == 302, (
        f"oauth-start did not hand off to the IdP: {start.status_code} "
        f"{start.text[:400]}"
    )

    location = start.headers.get("location", "")
    assert "/protocol/openid-connect/auth" in location or "/oauth2/authorize" in (
        location
    ), f"redirect is not an IdP authorize URL: {location!r}"
    # PKCE and state must be issued here, or the callback cannot validate the
    # code exchange and login fails at the far end instead of this one.
    assert "code_challenge" in location, f"no PKCE challenge in {location!r}"
    assert "state=" in location, f"no state parameter in {location!r}"
    assert start.headers.get_list("set-cookie"), (
        "no cookies issued alongside the redirect — the callback would reject "
        "the code exchange"
    )
