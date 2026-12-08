"""Auth-perimeter guard for Warden.

Warden has no AuthMiddleware (it is the auth service); each route guards itself
with a dependency (``get_current_user`` / ``require_workspace_*``) or validates a
token/cookie in-handler. So the perimeter is the *set of routes with no guard
dependency*. This test pins that set to a reviewed allowlist, so a new unguarded
route fails CI — and it proves the deleted ``/api/v1/roles/resolve`` oracle stays
gone.
"""

from fangorn.heartwood.testing import iter_api_routes, route_guard_dependencies
from fangorn.warden.api.main import create_app
from fangorn.warden.config import WardenConfig

# Dependencies that constitute "this route is authenticated".
AUTH_GUARD_DEPS = {
    "get_current_user",
    "get_current_user_claims",
    "require_service_principal",
    "require_workspace_member",
    "require_workspace_owner",
    "require_workspace_manager",
}

# Every optional router mounted, so the guard sees the whole route table.
_ALL_ROUTERS = WardenConfig(
    database_url="postgresql://localhost/test", test_seed_enabled=True
)

# FastAPI's own docs/spec endpoints — not auth-relevant to this guard.
DOCS_PATHS = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}

# Reviewed: reachable without a dependency guard because they self-validate a
# token/cookie in-handler (authorize, token/*, ext-authz) or are unauthenticated
# by design (health, ready). roles/resolve was DELETED and must NOT reappear.
EXPECTED_UNGUARDED = {
    ("GET", "/health"),
    ("GET", "/ready"),
    ("GET", "/.well-known/jwks.json"),
    ("POST", "/api/v1/authorize"),
    ("POST", "/api/v1/token/exchange"),
    ("POST", "/api/v1/token/service"),
    ("POST", "/api/v1/token/sessions"),
    ("*", "/api/v1/ext-authz{path:path}"),
}


def _representative_method(methods: frozenset[str]) -> str:
    real = methods - {"HEAD", "OPTIONS"}
    if not real or len(real) > 3:  # catch-all proxy → all methods
        return "*"
    return sorted(real)[0]


def _unguarded_routes() -> set[tuple[str, str]]:
    app = create_app(_ALL_ROUTERS)
    unguarded = set()
    for methods, path, route in iter_api_routes(app):
        if path in DOCS_PATHS:
            continue
        if route_guard_dependencies(route) & AUTH_GUARD_DEPS:
            continue
        unguarded.add((_representative_method(methods), path))
    return unguarded


def test_no_unreviewed_unguarded_routes():
    unguarded = _unguarded_routes()
    assert unguarded == EXPECTED_UNGUARDED, (
        "Routes reachable without an auth-guard dependency that are not in the "
        f"reviewed set: {sorted(unguarded ^ EXPECTED_UNGUARDED)}"
    )


def test_roles_resolve_oracle_stays_deleted():
    paths = {path for _m, path, _r in iter_api_routes(create_app(_ALL_ROUTERS))}
    assert "/api/v1/roles/resolve" not in paths


def test_route_flattener_sees_the_real_route_table():
    # Sentinel: a FastAPI upgrade that breaks the _IncludedRouter walk would make
    # the guard above pass hollow (empty enumeration). Fail loudly instead.
    paths = {path for _m, path, _r in iter_api_routes(create_app(_ALL_ROUTERS))}
    assert "/api/v1/authorize" in paths and len(paths) > 20
