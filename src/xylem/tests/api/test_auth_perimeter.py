"""Auth-perimeter guard for Xylem.

Xylem is deny-by-default: the Warden ``AuthMiddleware`` guards every route not in
``AUTH_EXCLUDE_PATHS``, so a newly added route is authenticated automatically.
These tests pin the exclusion allowlist to an exact reviewed set and prove the
middleware is actually wired with it, so an exclusion cannot be added silently.
The prefix-coverage test guards the one gap in that model: ``_is_excluded``
matches by prefix, so a sensitive sub-route landing under a broad exclude prefix
would be unauthenticated without the constant ever changing.
"""

from fangorn.heartwood.exceptions.auth import (
    AuthorizationError,
    WardenThrottledError,
    WardenUnavailableError,
)
from fangorn.heartwood.testing import iter_api_routes
from fangorn.warden.client import AuthMiddleware
from fangorn.xylem.api.rest.main import AUTH_EXCLUDE_PATHS, create_app

# Every path here is intentionally reachable without a Warden JWT:
# health/readiness probes, the docs + spec (authenticated at the gateway via
# ext_authz — see main.py), and the MCP mounts (own MCPHttpAuthMiddleware).
EXPECTED_EXCLUDE_PATHS = {
    "/health",
    "/ready",
    "/docs",
    "/openapi.json",
    "/redoc",
    "/mcp",
    "/api/v1/datasets/mcp",
    "/api/v1/gateway/mcp",
}

# APIRoutes reachable without auth purely because their path falls under a broad
# exclude prefix (not because the exact path is in the set above). Must stay a
# reviewed set — empty today. (MCP mounts are Starlette Mounts, not APIRoutes,
# so their sub-routes are not enumerated here; they self-guard.)
EXPECTED_ROUTES_UNDER_EXCLUDE_PREFIXES: set[str] = set()


def _covered_by_prefix(path: str) -> bool:
    return any(
        path == excl or path.startswith(excl + "/") for excl in AUTH_EXCLUDE_PATHS
    )


def test_exclude_paths_match_reviewed_set():
    assert set(AUTH_EXCLUDE_PATHS) == EXPECTED_EXCLUDE_PATHS


def test_exclude_paths_have_no_duplicates():
    assert len(AUTH_EXCLUDE_PATHS) == len(set(AUTH_EXCLUDE_PATHS))


def test_middleware_wired_with_the_reviewed_set():
    app = create_app()
    matches = [mw for mw in app.user_middleware if mw.cls is AuthMiddleware]
    assert len(matches) == 1, "expected exactly one AuthMiddleware"
    assert set(matches[0].kwargs["exclude_paths"]) == EXPECTED_EXCLUDE_PATHS


def test_no_unreviewed_route_under_a_broad_exclude_prefix():
    app = create_app()
    covered = {
        path
        for _methods, path, _route in iter_api_routes(app)
        if path not in EXPECTED_EXCLUDE_PATHS and _covered_by_prefix(path)
    }
    assert covered == EXPECTED_ROUTES_UNDER_EXCLUDE_PREFIXES, (
        "Routes unauthenticated by exclude-prefix match that are not in the "
        f"reviewed set: {sorted(covered - EXPECTED_ROUTES_UNDER_EXCLUDE_PREFIXES)}"
    )


def test_route_flattener_sees_the_real_route_table():
    # Sentinel: if a FastAPI upgrade breaks the _IncludedRouter walk, the
    # enumeration silently yields nothing and the guard above passes hollow.
    paths = {path for _m, path, _r in iter_api_routes(create_app())}
    assert "/api/v1/datasets" in paths and len(paths) > 15


def test_route_level_warden_errors_have_handlers():
    # A grant check inside a route raises these; unhandled they would be a 500
    handlers = create_app().exception_handlers
    for error_type in (
        AuthorizationError,
        WardenThrottledError,
        WardenUnavailableError,
    ):
        assert error_type in handlers
