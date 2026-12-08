"""Auth-perimeter guard for Entmoot.

Entmoot is deny-by-default: the Warden ``AuthMiddleware`` guards every route not
in ``AUTH_EXCLUDE_PATHS``. These tests pin the exclusion allowlist to an exact
reviewed set, prove the middleware is wired with it, and assert that no API route
is reachable merely by matching an exclude *prefix* — every entry is an exact
path, so a new sub-route can never inherit an exemption.
"""

from fangorn.entmoot.api.main import AUTH_EXCLUDE_PATHS, create_app
from fangorn.heartwood.exceptions.auth import (
    AuthorizationError,
    WardenThrottledError,
    WardenUnavailableError,
)
from fangorn.heartwood.testing import iter_api_routes
from fangorn.warden.client import AuthMiddleware

# Intentionally reachable without a Warden JWT: health/readiness and the docs +
# spec (authenticated at the gateway via ext_authz).
EXPECTED_EXCLUDE_PATHS = {
    "/health",
    "/ready",
    "/docs",
    "/openapi.json",
    "/redoc",
}

# No API route may be exempt purely by prefix match. Every exclusion above is an
# exact path, so this stays empty — a new sub-route cannot inherit an exemption
# without someone reviewing it here.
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
        "Routes unauthenticated by exclude-prefix match not in the reviewed set: "
        f"{sorted(covered ^ EXPECTED_ROUTES_UNDER_EXCLUDE_PREFIXES)}"
    )


def test_route_flattener_sees_the_real_route_table():
    paths = {path for _m, path, _r in iter_api_routes(create_app())}
    assert "/api/v1/executions" in paths and len(paths) > 15


def test_route_level_warden_errors_have_handlers():
    # A grant check inside a route raises these; unhandled they would be a 500
    handlers = create_app().exception_handlers
    for error_type in (
        AuthorizationError,
        WardenThrottledError,
        WardenUnavailableError,
    ):
        assert error_type in handlers
