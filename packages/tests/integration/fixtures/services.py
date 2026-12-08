"""Service configuration and health checking fixtures.

This module provides:
- ServiceConfig model for service definitions
- SERVICES dictionary with all service configurations
- Health checking utilities
- Service URL fixtures
- Service availability (require_*) fixtures

All services are accessed through the Envoy Gateway at localhost:3000.
This provides a single entry point and tests the actual production routing.

Roots MCP servers have no gateway route of their own: the ``/roots/<server>``
HTTPRoutes render only with ``roots.exposeDirectRoutes`` (off everywhere),
because a direct call skips Xylem's dataset resolution. Tests reach them the way
the platform does, through Xylem's passthrough gateway MCP. Their URL fixtures
return a ``xylem-passthrough://<server-id>`` address that ``create_mcp_session``
connects to the gateway MCP, and their ``require_*`` gates ask Xylem's server
registry for the server's health.
"""

import asyncio
import os
from typing import TYPE_CHECKING

import httpx
import pytest
from fixtures._health import probe_once_per_session, require_reachable
from fixtures.components import component_enabled, feature_enabled
from pydantic import BaseModel, ConfigDict, computed_field

if TYPE_CHECKING:
    from fixtures.auth_provider import AuthProvider

# Transient-503 retry for service health checks. A rescheduling replica (e.g. a
# pod moved by Karpenter consolidation, PDB keeping quorum) can 503 for a few
# seconds; a one-shot check would fail the suite. 3 attempts × 2s covers the
# reschedule window without meaningfully slowing a genuinely-down service (which
# stays 503 across all attempts and still fails).
# Per-check retry budget: 5 attempts × (up to 8s timeout + 2s delay) covers a
# cold Roots MCP server's warmup (no readiness probe, #685) as well as a
# Karpenter reschedule window, without meaningfully slowing a genuinely-down
# service (it exhausts all attempts and still fails). Bumped from 3×2s / 5s.
_HEALTH_RETRY_ATTEMPTS = 5
_HEALTH_RETRY_DELAY_SECONDS = 2.0
_HEALTH_TIMEOUT_SECONDS = 8.0

# The require_* gate is a one-time "is this REQUIRED service actually up before
# we run its suite" readiness check, not a per-request ping — so it gets a much
# more generous budget. A single-replica, probe-less Roots MCP server
# (roots-mlops-capabilities especially, #685 + #574 HPA-excluded) can be unreachable
# through the gateway for well over the per-check ~50s window right after a
# (re)deploy; the old budget flaked its whole suite as "not available: timeout"
# even though it warmed up seconds later. ~12 attempts × (8s + 2s) ≈ up to 2min
# of waiting for the deployment to become ready. A genuinely-down service still
# exhausts all attempts and fails, so a green pipeline can't hide a real outage.
_REQUIRE_GATE_RETRY_ATTEMPTS = 12


class ServiceConfig(BaseModel):
    """Configuration for a Fangorn service."""

    model_config = ConfigDict(frozen=True)

    name: str
    gateway_path: str
    health_endpoint: str = "/health"
    timeout: float = 30.0

    @computed_field
    @property
    def url(self) -> str:
        """Get the full URL for this service through the gateway.

        Provides backward compatibility for code that uses SERVICES[x].url.
        """
        if self.gateway_path == "":
            # Keycloak uses direct access
            return KEYCLOAK_URL
        return f"{GATEWAY_URL}{self.gateway_path}"


# Gateway URL - single entry point for all services
GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")

# Keycloak requires direct access (not routed through gateway)
KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "http://localhost:8080")

# Scheme of the address that names a roots MCP server reached through Xylem's
# passthrough gateway MCP. Not a real URL: ``create_mcp_session`` resolves it,
# and anything else handed one (a bare httpx call) fails loudly instead of
# reaching a ``/roots/*`` route the gateway does not publish.
ROOTS_PASSTHROUGH_SCHEME = "xylem-passthrough"


def roots_passthrough_url(server_id: str) -> str:
    """The address of a roots MCP server behind Xylem's passthrough gateway.

    Args:
        server_id: The server's id in Xylem's registry, e.g. ``roots-platform-analytics``.

    Returns:
        ``xylem-passthrough://<server_id>``. Appending ``/mcp`` is allowed, so
        tests written against the old direct-route URLs keep working.
    """
    return f"{ROOTS_PASSTHROUGH_SCHEME}://{server_id}"


# Service configurations - all routed through gateway
SERVICES = {
    "keycloak": ServiceConfig(
        name="Keycloak",
        gateway_path="",  # Direct access, not through gateway
        health_endpoint="/realms/fangorn",
    ),
    "xylem": ServiceConfig(
        name="Xylem",
        gateway_path="/xylem",
    ),
    "warden": ServiceConfig(
        name="Warden",
        gateway_path="/warden",
    ),
    "entmoot": ServiceConfig(
        name="Entmoot",
        gateway_path="/entmoot",
    ),
    "roots_geospatial_esri_1": ServiceConfig(
        name="ESRI Server 1",
        gateway_path="/roots/esri-1",
        health_endpoint="/mcp",
    ),
    "roots_geospatial_esri_2": ServiceConfig(
        name="ESRI Server 2",
        gateway_path="/roots/esri-2",
        health_endpoint="/mcp",
    ),
    "ogc_usgs": ServiceConfig(
        name="OGC USGS",
        gateway_path="/roots/ogc-usgs",
        health_endpoint="/mcp",
    ),
    "ogc_noaa": ServiceConfig(
        name="OGC NOAA",
        gateway_path="/roots/ogc-noaa",
        health_endpoint="/mcp",
    ),
    "roots_geospatial_geoprocessing": ServiceConfig(
        name="Roots Geospatial",
        gateway_path="/roots/geospatial",
        health_endpoint="/mcp",
    ),
    "roots_platform_analytics": ServiceConfig(
        name="Roots Analytics",
        gateway_path="/roots/analytics",
        health_endpoint="/mcp",
    ),
    "roots_platform_artifacts": ServiceConfig(
        name="Roots Artifacts",
        gateway_path="/roots/artifacts",
        health_endpoint="/mcp",
    ),
    "roots_geospatial_location": ServiceConfig(
        name="Roots Location",
        gateway_path="/roots/location",
        health_endpoint="/mcp",
    ),
    "roots_text_documents": ServiceConfig(
        name="Roots Text Analysis",
        gateway_path="/roots/text-analysis",
        health_endpoint="/mcp",
    ),
    "roots_mlops_training": ServiceConfig(
        name="Roots MLOps",
        gateway_path="/roots/mlops",
        health_endpoint="/mcp",
    ),
    "roots_mlops_kserve": ServiceConfig(
        name="Roots KServe",
        gateway_path="/roots/kserve",
        health_endpoint="/mcp",
    ),
    "roots_mlops_capabilities": ServiceConfig(
        name="Roots Capabilities",
        gateway_path="/roots/capabilities",
        health_endpoint="/mcp",
    ),
    "roots_geospatial_stac": ServiceConfig(
        name="Roots STAC",
        gateway_path="/roots/stac",
        health_endpoint="/mcp",
    ),
    "roots_connectors_openapi": ServiceConfig(
        name="Roots OpenAPI",
        gateway_path="/roots/openapi",
        health_endpoint="/mcp",
    ),
    "mlflow": ServiceConfig(
        name="MLflow",
        gateway_path="/mlflow",
        health_endpoint="/health",
    ),
    "grafana": ServiceConfig(
        name="Grafana",
        gateway_path="/grafana",
        health_endpoint="/api/health",
    ),
}


def get_service_url(service_key: str) -> str:
    """Get the full URL for a service through the gateway.

    Args:
        service_key: Key in SERVICES dict

    Returns:
        Full URL including gateway base and service path
    """
    if service_key == "keycloak":
        return KEYCLOAK_URL
    return f"{GATEWAY_URL}{SERVICES[service_key].gateway_path}"


async def check_service_health(
    client: httpx.AsyncClient,
    service: ServiceConfig,
    base_url: str | None = None,
    retry_attempts: int = _HEALTH_RETRY_ATTEMPTS,
) -> tuple[bool, str]:
    """Check if a service is healthy.

    Args:
        client: HTTP client
        service: Service configuration
        base_url: Override base URL (for keycloak)
        retry_attempts: How many times to retry a transient not-ready signal
            (503 / timeout / connection-refused) before giving up. Defaults to
            the per-check budget; the require_* gate passes the larger
            ``_REQUIRE_GATE_RETRY_ATTEMPTS`` to wait out a cold deploy.

    Returns:
        Tuple of (is_healthy, message)
    """
    if not service.health_endpoint:
        return True, f"{service.name}: No HTTP health check (assumed healthy)"

    try:
        if base_url:
            url = f"{base_url}{service.health_endpoint}"
        else:
            url = f"{GATEWAY_URL}{service.gateway_path}{service.health_endpoint}"

        # Retry transient not-yet-ready signals across the warmup/reschedule
        # window. Two distinct causes, both transient:
        #   * 503 — a replica rescheduling (Karpenter drains a node, PDB keeps
        #     quorum, the just-started replica isn't Ready yet).
        #   * timeout / connection-refused — the Roots MCP servers have NO
        #     readiness probe (#685), so a pod is marked Ready on process-start
        #     and routed to before its tool surface + Warden auth path are warm;
        #     a GET on /mcp in that window HANGS (times out) or is refused rather
        #     than 503-ing. roots-mlops-capabilities (dynamic tool construction,
        #     HPA-excluded per #574) is the slowest to warm and the one that
        #     flaked here. The old loop only retried 503, so a timeout fell
        #     straight through to a hard failure and failed the whole suite even
        #     though the service was up seconds later.
        # A genuinely-down service stays timing-out/refusing/503 across ALL
        # attempts and still fails, so this doesn't mask a real outage.
        response = None
        last_exc: Exception | None = None
        for attempt in range(retry_attempts):
            try:
                response = await client.get(url, timeout=_HEALTH_TIMEOUT_SECONDS)
                last_exc = None
                if response.status_code != 503:
                    break
            except (httpx.TimeoutException, httpx.ConnectError) as e:
                # Transient during warmup — retry rather than fail immediately.
                last_exc = e
                response = None
            if attempt < retry_attempts - 1:
                await asyncio.sleep(_HEALTH_RETRY_DELAY_SECONDS)

        # Exhausted retries still not responding → report the last transport error.
        if response is None:
            if isinstance(last_exc, httpx.ConnectError):
                return False, f"{service.name}: connection refused"
            return False, f"{service.name}: timeout"

        # MCP servers return various codes for GET on /mcp
        # 401 is expected when auth is enforced (fail_on_auth_error=True)
        if service.health_endpoint == "/mcp":
            is_healthy = response.status_code in [200, 400, 401, 405, 406]
        else:
            is_healthy = response.status_code == 200
        status = "healthy" if is_healthy else f"unhealthy ({response.status_code})"
        return is_healthy, f"{service.name}: {status}"
    except Exception as e:
        return False, f"{service.name}: {type(e).__name__}: {e}"


async def check_registered_server_health(
    client: httpx.AsyncClient,
    server_id: str,
    name: str,
    headers: dict[str, str],
    retry_attempts: int = _HEALTH_RETRY_ATTEMPTS,
) -> tuple[bool, str]:
    """Check a roots MCP server through Xylem's server registry.

    ``GET /gateway/servers/{id}/health`` makes Xylem probe the server on its
    in-cluster URL — the path every tool call takes — so it needs no direct
    gateway route. Anything but ``healthy`` is retried over the same window as
    ``check_service_health``: a cold server reports degraded or unreachable,
    and a just-deployed one may not be registered yet (404).

    Args:
        client: HTTP client
        server_id: The server's id in Xylem's registry
        name: Display name for the message
        headers: Authorization and workspace headers; the route requires both
        retry_attempts: How many times to ask before giving up

    Returns:
        Tuple of (is_healthy, message)
    """
    url = f"{GATEWAY_URL}/xylem/api/v1/gateway/servers/{server_id}/health"
    last = "no answer"
    for attempt in range(retry_attempts):
        try:
            response = await client.get(
                url, headers=headers, timeout=_HEALTH_TIMEOUT_SECONDS
            )
        except httpx.ConnectError:
            last = "Xylem connection refused"
        except httpx.TimeoutException:
            last = "Xylem timeout"
        else:
            if response.status_code == 200:
                status = response.json().get("status")
                if status == "healthy":
                    return True, f"{name}: healthy"
                last = f"Xylem reports {status}"
            elif response.status_code == 404:
                last = "not registered in Xylem"
            elif response.status_code in (401, 403):
                # Not transient: the probe's own credentials were refused.
                return False, f"{name}: health probe refused ({response.text})"
            else:
                last = f"Xylem returned {response.status_code}"
        if attempt < retry_attempts - 1:
            await asyncio.sleep(_HEALTH_RETRY_DELAY_SECONDS)
    return False, f"{name}: {last}"


# =============================================================================
# Service URL Fixtures
# =============================================================================


@pytest.fixture
def gateway_url() -> str:
    """Get the Envoy Gateway base URL."""
    return GATEWAY_URL


@pytest.fixture
def xylem_url() -> str:
    """Get the Xylem service API URL (via gateway, includes /api/v1 prefix)."""
    return f"{GATEWAY_URL}/xylem/api/v1"


@pytest.fixture(scope="session")
def xylem_storage_config() -> dict[str, str]:
    """Resolve Xylem S3 storage config from infrastructure config.

    An explicitly configured bucket (XYLEM_S3_BUCKET / S3_BUCKET, set in .env
    and passed to Helm by the Makefile via --set objectStorage.bucket) always
    wins — tests must reference the same bucket the running services read from.
    Only when none is set do we fall back to the deploy-target naming
    convention (fangorn-{target}-data) from components.yaml, driven by TARGET.

    FANGORN_ENV is deliberately NOT consulted: it is a generic runtime label
    (logging/tracing/CORS), not a deploy target. Treating it as one made local
    dev resolve "fangorn-development-data", which the xylem cross-tenant guard
    rejects with 403.
    """
    from fixtures.components import _load_raw  # noqa: PLC0415

    raw = _load_raw()
    storage = raw.get("storage") or {}
    prefix = storage.get("prefix", "xylem")

    bucket = os.getenv("XYLEM_S3_BUCKET") or os.getenv("S3_BUCKET") or ""
    if not bucket:
        from pathlib import Path  # noqa: PLC0415

        env_file = Path(__file__).resolve().parents[4] / ".env"
        if env_file.exists():
            for line in env_file.read_text().splitlines():
                if line.startswith("S3_BUCKET="):
                    bucket = line.split("=", 1)[1].strip()
                    break

    if not bucket:
        target = os.getenv("TARGET")
        if target:
            bucket_pattern = storage.get("bucketPattern", "fangorn-{target}-data")
            bucket = bucket_pattern.format(target=target)

    if not bucket:
        raise RuntimeError(
            "Cannot determine Xylem S3 bucket. Set TARGET (CI) or "
            "S3_BUCKET (local dev in .env) environment variable."
        )

    return {"bucket": bucket, "prefix": prefix}


@pytest.fixture
def xylem_s3_bucket(xylem_storage_config: dict[str, str]) -> str:
    """The S3 bucket Xylem is configured with — resolved from infrastructure config."""
    return xylem_storage_config["bucket"]


@pytest.fixture
def xylem_s3_prefix(xylem_storage_config: dict[str, str]) -> str:
    """The S3 key prefix Xylem is configured with — resolved from infrastructure config."""
    return xylem_storage_config["prefix"]


# Credential variables a local `.env` may carry for dev. Only these are read
# back into the environment — never anything else in the file.
_AWS_CRED_KEYS = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
)


@pytest.fixture
def s3_client():
    """A boto3 S3 client for reading the bucket directly.

    A handful of tests must observe S3 independently of the services — a REST
    status code cannot distinguish "deleted the right key" from "deleted a key
    that never existed", because S3 returns success either way. That means the
    *runner* needs credentials of its own; the services get theirs from a k8s
    secret the test cannot see.

    The bucket name already comes from ``.env`` (see ``xylem_storage_config``),
    and for local dev the matching ``AWS_*`` values live in the same file, so
    read them from there when the shell has none. That keeps ``uv run pytest``
    working straight after ``make dev`` without a separate ``export``.

    **Fails** when no credentials resolve anywhere, following the same rule as
    ``require_reachable``. Skipping here would be worse than useless: the only
    consumers are the tests that catch the silent-orphan delete bug, so a skip
    turns the acceptance gate green while proving nothing, and a key-derivation
    regression would ship undetected. ``FANGORN_ALLOW_MISSING=true`` downgrades
    it to a skip for a deliberately-partial local stack; CI must never set it.
    """
    import boto3  # noqa: PLC0415
    from botocore.exceptions import ClientError, NoCredentialsError  # noqa: PLC0415

    if not os.getenv("AWS_ACCESS_KEY_ID"):
        from pathlib import Path  # noqa: PLC0415

        env_file = Path(__file__).resolve().parents[4] / ".env"
        if env_file.exists():
            for line in env_file.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, _, value = line.partition("=")
                name = name.strip()
                if name in _AWS_CRED_KEYS and value.strip():
                    os.environ.setdefault(name, value.strip())

    client = boto3.client("s3")
    try:
        # Force credential resolution now, so a credential-less environment is
        # reported up front instead of failing mid-test with litter left behind.
        client.list_buckets()
    except NoCredentialsError:
        require_reachable(
            False,
            "No AWS credentials for the test runner. This test reads S3 "
            "directly to prove a delete removed the real object, which no REST "
            "status code can show; set AWS_* in .env or the shell "
            "(see 'make refresh-creds')",
        )
    except ClientError:
        # Credentials exist but cannot list buckets — fine, object-level access
        # to the one configured bucket is all these tests need.
        pass
    return client


def s3_object_exists(s3, bucket: str, key: str) -> bool:
    """True if the key is present in the bucket.

    Only a genuine 404 counts as absent. A 403 is deliberately left to raise:
    it means the runner cannot see the key, not that the key is gone, and
    treating it as absent would let a post-delete assertion pass on a
    permissions problem — the exact false green these checks exist to prevent.
    """
    from botocore.exceptions import ClientError  # noqa: PLC0415

    try:
        s3.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] in ("404", "NoSuchKey"):
            return False
        raise


def split_s3_uri(uri: str) -> tuple[str, str]:
    """Split an ``s3://bucket/key`` URI into its bucket and key."""
    assert uri.startswith("s3://"), f"Not an S3 URI: {uri}"
    bucket, _, key = uri[len("s3://") :].partition("/")
    assert bucket and key, f"S3 URI missing bucket or key: {uri}"
    return bucket, key


@pytest.fixture
def xylem_mcp_url() -> str:
    """Get the Xylem MCP endpoint URL (via gateway).

    Note: Trailing slash required due to FastAPI mount behavior.
    """
    return f"{GATEWAY_URL}/xylem/mcp/"


@pytest.fixture
def warden_url() -> str:
    """Get the Warden service URL (via gateway)."""
    return f"{GATEWAY_URL}/warden"


@pytest.fixture
def entmoot_url() -> str:
    """Get the Entmoot service API URL (via gateway, includes /api/v1 prefix)."""
    return f"{GATEWAY_URL}/entmoot/api/v1"


@pytest.fixture
def keycloak_url() -> str:
    """Get the Keycloak URL (direct, not via gateway)."""
    return KEYCLOAK_URL


@pytest.fixture
def ogc_usgs_url() -> str:
    """Get the OGC USGS server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-geospatial-ogc-usgs")


@pytest.fixture
def ogc_noaa_url() -> str:
    """Get the OGC NOAA server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-geospatial-ogc-noaa")


@pytest.fixture
def esri_server_1_url() -> str:
    """Get the ESRI Server 1 address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-geospatial-esri-1")


@pytest.fixture
def esri_server_2_url() -> str:
    """Get the ESRI Server 2 address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-geospatial-esri-2")


@pytest.fixture
def roots_geospatial_url() -> str:
    """Get the Roots Geospatial server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-geospatial-geoprocessing")


@pytest.fixture
def roots_analytics_url() -> str:
    """Get the Roots Analytics server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-platform-analytics")


@pytest.fixture
def roots_analytics_mcp_url() -> str:
    """Get the Roots Analytics MCP endpoint address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-platform-analytics") + "/mcp"


@pytest.fixture
def roots_location_url() -> str:
    """Get the Roots Location server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-geospatial-location")


@pytest.fixture
def roots_location_mcp_url() -> str:
    """Get the Roots Location MCP endpoint address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-geospatial-location") + "/mcp"


@pytest.fixture
def roots_text_analysis_url() -> str:
    """Get the Roots Text Analysis server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-text-documents")


@pytest.fixture
def roots_text_analysis_mcp_url() -> str:
    """Get the Roots Text Analysis MCP endpoint address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-text-documents") + "/mcp"


# =============================================================================
# Service Availability Fixtures
# =============================================================================


@pytest.fixture
async def require_gateway(http_client: httpx.AsyncClient) -> None:
    """Fail if Envoy Gateway (always-required entry point) is not available."""
    try:
        # Gateway should return something (UI catch-all or 404)
        response = await http_client.get(f"{GATEWAY_URL}/health", timeout=5.0)
        # Any response < 500 means the gateway is up (even 404 = no route match).
        require_reachable(
            response.status_code < 500, f"Gateway error: {response.status_code}"
        )
    except httpx.ConnectError:
        require_reachable(False, "Gateway not available: connection refused")
    except httpx.TimeoutException:
        require_reachable(False, "Gateway not available: timeout")


# -----------------------------------------------------------------------------
# require_* polarity: unreachable-but-expected = FAIL, not skip
# -----------------------------------------------------------------------------
# A green pipeline must mean "everything that SHOULD work, works". The old
# behaviour skipped whenever a service was unreachable — so a broken/missing
# service produced a green run with invisible gaps. The rule now:
#
#   * Core services (gateway/xylem/warden/entmoot/keycloak) are ALWAYS required
#     -> unreachable = FAIL.
#   * An MCP component that components.yaml says is ENABLED but is unreachable
#     = FAIL. A component that is DISABLED in components.yaml = skip (that
#     capability is genuinely not part of this deployment).
#
# Local-dev escape hatch: FANGORN_ALLOW_MISSING=true downgrades these failures
# to skips, for iterating on a deliberately-partial stack. CI must NOT set it.
#
# ``require_reachable`` lives in the fixture-free fixtures/_health.py and is
# imported at the top of this module — NOT defined here. A plain helper defined
# alongside the @pytest.fixture-decorated require_* functions gets misresolved
# by pytest-asyncio's auto mode as a fixture when an async fixture calls it
# ("Fixture called directly").


@pytest.fixture
async def require_xylem(http_client: httpx.AsyncClient) -> None:
    """Fail if Xylem (always-required core service) is not available."""
    is_healthy, msg = await probe_once_per_session(
        "xylem", lambda: check_service_health(http_client, SERVICES["xylem"])
    )
    require_reachable(is_healthy, f"Xylem not available: {msg}")


@pytest.fixture
async def require_warden(http_client: httpx.AsyncClient) -> None:
    """Fail if Warden (always-required core service) is not available."""
    is_healthy, msg = await probe_once_per_session(
        "warden", lambda: check_service_health(http_client, SERVICES["warden"])
    )
    require_reachable(is_healthy, f"Warden not available: {msg}")


@pytest.fixture
async def require_entmoot(http_client: httpx.AsyncClient) -> None:
    """Fail if Entmoot (always-required core service) is not available."""
    is_healthy, msg = await probe_once_per_session(
        "entmoot", lambda: check_service_health(http_client, SERVICES["entmoot"])
    )
    require_reachable(is_healthy, f"Entmoot not available: {msg}")


@pytest.fixture
async def require_keycloak(http_client: httpx.AsyncClient) -> None:
    """Require an IdP to be available — Keycloak locally, Cognito in CI.

    This gate means "auth works", not "Keycloak specifically is up". CI
    pipelines use Cognito (no Keycloak pod), and the auth_provider transparently
    issues Cognito tokens there — so in a Cognito env this is a no-op pass and
    the test runs against Cognito. Only when we expect Keycloak (non-Cognito
    env) does an unreachable Keycloak fail. Tests that need Keycloak-SPECIFIC
    behaviour (e.g. service-account flows) carry the ``requires_keycloak`` marker
    and are auto-skipped in Cognito by ``pytest_collection_modifyitems``.
    """
    from fixtures.auth_provider import _is_cognito_env  # noqa: PLC0415

    if _is_cognito_env():
        return  # Cognito provides auth; no Keycloak pod expected.
    is_healthy, msg = await probe_once_per_session(
        "keycloak",
        lambda: check_service_health(
            http_client, SERVICES["keycloak"], base_url=KEYCLOAK_URL
        ),
    )
    require_reachable(is_healthy, f"Keycloak not available: {msg}")


# -----------------------------------------------------------------------------
# MCP server require_* fixtures
# -----------------------------------------------------------------------------
# Each MCP server needs a require_<service_key> fixture that (a) skips if the
# component is disabled in components.yaml, (b) fails if Xylem cannot reach it.
# The body is identical across all servers, so a factory keeps the fixture
# set in sync as we add or rename connectors.
#
# (service_key, component_name) — service_key matches SERVICES dict keys
# (underscored), component_name matches components.yaml keys (hyphenated). The
# component name is also the server's id in Xylem's registry and the prefix of
# its passthrough tool names (``roots-platform-analytics_RunSQLQuery``).
_MCP_SERVERS: tuple[tuple[str, str], ...] = (
    ("ogc_usgs", "roots-geospatial-ogc-usgs"),
    ("ogc_noaa", "roots-geospatial-ogc-noaa"),
    ("roots_geospatial_esri_1", "roots-geospatial-esri-1"),
    ("roots_geospatial_esri_2", "roots-geospatial-esri-2"),
    ("roots_geospatial_geoprocessing", "roots-geospatial-geoprocessing"),
    ("roots_platform_analytics", "roots-platform-analytics"),
    ("roots_platform_artifacts", "roots-platform-artifacts"),
    ("roots_geospatial_location", "roots-geospatial-location"),
    ("roots_text_documents", "roots-text-documents"),
    ("roots_mlops_training", "roots-mlops-training"),
    ("roots_mlops_kserve", "roots-mlops-kserve"),
    ("roots_mlops_capabilities", "roots-mlops-capabilities"),
    ("roots_geospatial_stac", "roots-geospatial-stac"),
    ("roots_connectors_openapi", "roots-connectors-openapi"),
)


# Components the chart only renders when the EFFECTIVE MLOps switch is on
# (``fangorn.mlopsEnabled`` = features.mlops AND mlops.enabled, _helpers.tpl).
# For these, presence in components.yaml is necessary but NOT sufficient, so the
# feature must be checked before the health probe — otherwise we'd fail on a
# server the chart was never asked to deploy.
#
# roots-mlops-capabilities belongs here alongside roots-mlops-training/roots-mlops-kserve: both its
# Deployment (mcp-servers.yaml) and its gateway registry entry (configmaps.yaml)
# are guarded by ``fangorn.mlopsEnabled``, because it wraps trained KServe
# endpoints and builds a KServeEndpointVerifier at startup.
_MLOPS_GATED_COMPONENTS = {
    "roots-mlops-training",
    "roots-mlops-kserve",
    "roots-mlops-capabilities",
}


# components.yaml name for each service key, so the reusable gate below can be
# called with the service key alone rather than both halves of the pair.
_COMPONENT_BY_SERVICE_KEY: dict[str, str] = dict(_MCP_SERVERS)


async def _require_component_reachable(
    client: httpx.AsyncClient,
    service_key: str,
    components_config: dict,
    features_config: dict,
    auth_provider: "AuthProvider",
) -> None:
    """The one skip-vs-FAIL gate policy, shared by every ``require_*`` fixture.

    Kept as a plain coroutine rather than a fixture body so the function-scoped
    per-server fixtures and the module-scoped ``require_component_module`` gate
    cannot drift — there must never be two copies of this rule.

    The probe goes through Xylem's server registry, not the server's own
    ``/mcp``: tests reach roots servers only through Xylem's passthrough, and
    the gateway has no direct route to probe.
    """
    from fixtures.auth import ensure_personal_workspace  # noqa: PLC0415 — fixtures.auth imports fixtures.services (cycle)

    component_name = _COMPONENT_BY_SERVICE_KEY[service_key]
    service = SERVICES[service_key]
    # DISABLED in components.yaml -> this capability is genuinely not part
    # of the deployment; skipping is correct.
    if component_name in _MLOPS_GATED_COMPONENTS:
        if not feature_enabled(features_config, "mlops"):
            pytest.skip(f"{component_name} skipped: mlops disabled in components.yaml")
    if not component_enabled(components_config, component_name):
        pytest.skip(f"{component_name} disabled in components.yaml")

    # ENABLED in components.yaml but unreachable -> the deployment is
    # broken. FAIL so a green pipeline cannot hide a missing component
    # the config says should be running.
    #
    # Gate check: wait out a cold (re)deploy of a probe-less single-replica
    # service with the larger budget before declaring the deployment broken.
    async def _probe() -> tuple[bool, str]:
        token = await auth_provider.get_token("analyst")
        workspace = await ensure_personal_workspace(
            client, token, error_subject=f"{service.name} health probe"
        )
        return await check_registered_server_health(
            client,
            component_name,
            service.name,
            {
                "Authorization": f"Bearer {token}",
                "X-Fangorn-Workspace": workspace["id"],
            },
            retry_attempts=_REQUIRE_GATE_RETRY_ATTEMPTS,
        )

    is_healthy, msg = await probe_once_per_session(component_name, _probe)
    require_reachable(
        is_healthy,
        f"{service.name} is enabled in components.yaml but not available: {msg}",
    )


def _make_require_fixture(service_key: str):
    """Build the function-scoped ``require_<service_key>`` gate fixture."""

    @pytest.fixture
    async def require_fixture(
        http_client: httpx.AsyncClient,
        components_config: dict,
        features_config: dict,
        auth_provider: "AuthProvider",
    ) -> None:
        await _require_component_reachable(
            http_client, service_key, components_config, features_config, auth_provider
        )

    return require_fixture


@pytest.fixture(scope="module")
async def require_component_module(
    components_config: dict,
    features_config: dict,
    auth_provider: "AuthProvider",
):
    """Module-scoped gate any module-scoped setup fixture can reuse.

    Exists because pytest instantiates **higher**-scoped fixtures FIRST: a
    function-scoped ``require_*`` gate requested by a test runs *after* a
    ``scope="module"`` setup fixture has already called the missing server, so
    the module fixture errors before the gate can skip. Depend on this instead
    and await it as the first statement of that setup fixture::

        @pytest.fixture(scope="module")
        async def deployed_thing(require_component_module, ...):
            await require_component_module("roots_mlops_training", "roots_mlops_kserve")

    One reusable gate rather than a generated ``require_<key>_module`` per
    server: any number of components can be named in a single call, and a new
    connector needs no new fixture. A module-scoped fixture cannot depend on the
    function-scoped ``http_client``, so it owns a client for the probe;
    ``components_config`` / ``features_config`` are session-scoped and safe to
    request from any scope, as is ``auth_provider``.
    """

    async def _require(*service_keys: str) -> None:
        async with httpx.AsyncClient() as client:
            for service_key in service_keys:
                await _require_component_reachable(
                    client,
                    service_key,
                    components_config,
                    features_config,
                    auth_provider,
                )

    return _require


# Register require_<service_key> at module scope so pytest can discover them
# exactly as if each had been written out by hand.
for _service_key, _component_name in _MCP_SERVERS:
    globals()[f"require_{_service_key}"] = _make_require_fixture(_service_key)


@pytest.fixture
def roots_mlops_url() -> str:
    """Get the Roots MLOps server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-mlops-training")


@pytest.fixture
def roots_mlops_mcp_url() -> str:
    """Get the Roots MLOps MCP endpoint address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-mlops-training") + "/mcp"


@pytest.fixture
def roots_kserve_url() -> str:
    """Get the Roots KServe server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-mlops-kserve")


@pytest.fixture
def roots_kserve_mcp_url() -> str:
    """Get the Roots KServe MCP endpoint address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-mlops-kserve") + "/mcp"


# require_roots_mlops_capabilities is generated by the _make_require_fixture factory
# above (see _MCP_SERVERS) — do NOT redefine it here. Explicit definitions would
# shadow the factory and become a maintenance trap when the factory changes.


@pytest.fixture
def roots_capabilities_url() -> str:
    """Get the Roots Capabilities server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-mlops-capabilities")


@pytest.fixture
def roots_capabilities_mcp_url() -> str:
    """Get the Roots Capabilities MCP endpoint address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-mlops-capabilities") + "/mcp"


@pytest.fixture
def roots_stac_url() -> str:
    """Get the Roots STAC server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-geospatial-stac")


@pytest.fixture
def roots_stac_mcp_url() -> str:
    """Get the Roots STAC MCP endpoint address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-geospatial-stac") + "/mcp"


@pytest.fixture
def roots_openapi_url() -> str:
    """Get the Roots OpenAPI server address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-connectors-openapi")


@pytest.fixture
def roots_openapi_mcp_url() -> str:
    """Get the Roots OpenAPI MCP endpoint address (via Xylem passthrough)."""
    return roots_passthrough_url("roots-connectors-openapi") + "/mcp"


@pytest.fixture
def mlflow_url() -> str:
    """Get the MLflow URL (via gateway with ext_authz)."""
    return f"{GATEWAY_URL}/mlflow"


async def _probe_status_below_500(
    client: httpx.AsyncClient, url: str
) -> tuple[bool, str]:
    """Probe ``url`` and report reachable when it answers with status < 500.

    Used by ``require_mlflow``/``require_grafana``: a connection error, timeout,
    or 5xx means the service the deployment claims to run is unavailable; any
    sub-500 status (including an ext_authz 401/403 on the unauthenticated leg)
    proves the route is live. Returns (is_reachable, message).
    """
    try:
        response = await client.get(url, timeout=5.0)
    except httpx.ConnectError:
        return False, "connection refused"
    except httpx.TimeoutException:
        return False, "timeout"
    if response.status_code >= 500:
        return False, f"upstream returned {response.status_code}"
    return True, f"reachable ({response.status_code})"


@pytest.fixture
async def require_mlflow(
    http_client: httpx.AsyncClient,
    authenticated_client: httpx.AsyncClient,
    features_config: dict,
) -> None:
    """Require MLflow when mlops is enabled; skip only when mlops is disabled.

    Gates on features.mlops in components.yaml first. If mlops is DISABLED, the
    capability is genuinely not part of this deployment -> skip. If mlops is
    ENABLED but MLflow is unreachable (connection error, timeout, or a 5xx from
    the upstream) the deployment is broken -> FAIL via ``require_reachable`` so a
    green pipeline cannot hide a missing MLflow the config says should run.
    Responses below 500 (incl. ext_authz 401/403 on the unauthenticated probe)
    count as reachable. ``FANGORN_ALLOW_MISSING=true`` downgrades to a skip for a
    deliberately-partial local stack; CI must never set it.
    """
    if not feature_enabled(features_config, "mlops"):
        pytest.skip("MLflow skipped: mlops disabled in components.yaml")

    url = f"{GATEWAY_URL}/mlflow/health"
    is_reachable, msg = await _probe_status_below_500(http_client, url)
    require_reachable(
        is_reachable,
        f"MLflow is enabled in components.yaml but the gateway route is "
        f"unavailable: {msg}",
    )

    # The authenticated probe passes ext_authz and reaches the MLflow upstream;
    # a 5xx here means MLflow itself is deployed-but-broken (vs. gateway down).
    is_deployed, msg = await _probe_status_below_500(authenticated_client, url)
    require_reachable(
        is_deployed,
        f"MLflow is enabled in components.yaml but the upstream is not "
        f"deployed/healthy: {msg}",
    )


@pytest.fixture
def grafana_url() -> str:
    """Get the Grafana URL (via gateway with ext_authz)."""
    return f"{GATEWAY_URL}/grafana"


@pytest.fixture
async def require_grafana(
    http_client: httpx.AsyncClient,
    admin_client: httpx.AsyncClient,
    features_config: dict,
) -> None:
    """Require Grafana when observability is enabled; skip only when disabled.

    Mirrors ``require_mlflow``: observability DISABLED in components.yaml -> skip
    (not part of this deployment); ENABLED but unreachable -> FAIL via
    ``require_reachable``, so a broken Grafana deploy cannot green the suite by
    skipping. ``FANGORN_ALLOW_MISSING=true`` downgrades to a skip for a partial
    local stack; CI must never set it.

    The upstream probe goes out as the **platform admin**, not the analyst:
    Grafana sits behind the ``/platform-admin`` ext_authz gate, so an analyst is
    refused with a 403 that never reaches Grafana at all. Since
    ``_probe_status_below_500`` counts that 403 as reachable, an analyst probe
    would pass against a crash-looping Grafana. The admin is the only caller
    whose response can prove the upstream itself is up.
    """
    if not feature_enabled(features_config, "observability"):
        pytest.skip("Grafana skipped: observability disabled in components.yaml")

    url = f"{GATEWAY_URL}/grafana/api/health"
    is_reachable, msg = await _probe_status_below_500(http_client, url)
    require_reachable(
        is_reachable,
        f"Grafana is enabled in components.yaml but the gateway route is "
        f"unavailable: {msg}",
    )

    is_deployed, msg = await _probe_status_below_500(admin_client, url)
    require_reachable(
        is_deployed,
        f"Grafana is enabled in components.yaml but the upstream is not "
        f"deployed/healthy: {msg}",
    )


# =============================================================================
# Composite Service Fixtures
# =============================================================================


@pytest.fixture
async def require_core_stack(
    require_xylem: None,
    require_warden: None,
    require_keycloak: None,
) -> None:
    """Skip test if core stack (Xylem, Warden, Keycloak) is not available."""
    pass


@pytest.fixture
async def require_full_stack(
    require_core_stack: None,
    require_entmoot: None,
) -> None:
    """Skip test if full stack (core + Entmoot) is not available."""
    pass
