"""Regression tests: Warden's identity CRUD routes are for the UI's auth service.

The users, sessions, accounts and verifications routers back the UI's
better-auth adapter, which calls them with a client_credentials token for the
UI's own IdP client. Only that client — a service principal named in
``identity_store_principals`` — is admitted: interactive users and every other
machine identity (another IdP client, a Kubernetes ServiceAccount's execution
token) are refused on every route, and the stored ``role`` is only ever
written by role resolution, never by a caller-supplied field.

The one exception is ``GET /users/search``, the members view's directory
search: open to any signed-in user, it returns only who a user is.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood.testing import iter_api_routes
from fangorn.warden.api.main import create_app
from fangorn.warden.api.routes import (
    accounts,
    sessions,
    test_seed,
    users,
    verifications,
)
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.config import WardenConfig

SERVICE_PRINCIPAL = JWTClaims(
    sub="service-account-fangorn-ui",
    preferred_username="service-account-fangorn-ui",
    exp=9999999999,
    iss="http://keycloak/realms/fangorn",
)
OTHER_KEYCLOAK_CLIENT = JWTClaims(
    sub="service-account-other",
    preferred_username="service-account-other",
    exp=9999999999,
    iss="http://keycloak/realms/fangorn",
)
INTERACTIVE_USER = JWTClaims(
    sub="user-1",
    preferred_username="user@example.com",
    email="user@example.com",
    exp=9999999999,
    iss="http://keycloak/realms/fangorn",
)
COGNITO_MACHINE_CLIENT = JWTClaims(
    sub="machine-client-id",
    client_id="machine-client-id",
    exp=9999999999,
    iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc",
)
OTHER_COGNITO_CLIENT = JWTClaims(
    sub="other-client-id",
    client_id="other-client-id",
    exp=9999999999,
    iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc",
)
COGNITO_USER_ACCESS_TOKEN = JWTClaims(
    sub="a1b2c3d4-uuid-cognito",
    client_id="ui-client-id",
    token_use="access",
    exp=9999999999,
    iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc",
)
WORKER_SERVICE_ACCOUNT = "system:serviceaccount:fangorn-platform:fangorn-entmoot-worker"
#: The UI's client on each provider, as Helm names it to Warden.
UI_PRINCIPALS = ["service-account-fangorn-ui", "machine-client-id"]
AUTH_HEADER = {"Authorization": "Bearer token"}
IDENTITY_ROUTERS = (users, sessions, accounts, verifications)
#: Reviewed: open to any signed-in user, returning id, email and name only.
OPEN_TO_USERS = {("GET", "/api/v1/users/search")}
SEEDED_ROLE_PATH = "/api/v1/user/{user_id}/seeded-role"


def _user_row(role: str = "user") -> dict:
    now = datetime.now(UTC)
    return {
        "id": "user-1",
        "email": "user@example.com",
        "name": "User",
        "image": None,
        "email_verified": True,
        "role": role,
        "banned": False,
        "ban_reason": None,
        "ban_expires": None,
        "created_at": now,
        "updated_at": now,
    }


@pytest.fixture
def mock_pool():
    pool = MagicMock()
    pool.fetchrow = AsyncMock(return_value=None)
    pool.fetch = AsyncMock(return_value=[])
    pool.fetchval = AsyncMock(return_value=None)
    pool.execute = AsyncMock(return_value="DELETE 0")
    return pool


def _config(principals: list[str] | None = None) -> MagicMock:
    config = MagicMock()
    config.system_workspace_subject_prefixes = [
        "service-account-",
        "system:serviceaccount:",
    ]
    config.identity_store_principals = (
        UI_PRINCIPALS if principals is None else principals
    )
    return config


def _make_app(
    pool,
    claims: JWTClaims,
    *,
    principals: list[str] | None = None,
    token_signer: TokenSigner | None = None,
) -> FastAPI:
    app = FastAPI()
    for module in (*IDENTITY_ROUTERS, test_seed):
        app.include_router(module.router, prefix="/api/v1")
    validator = MagicMock()
    validator.validate_async = AsyncMock(return_value=claims)
    app.state.jwt_validator = validator
    app.state.jwks_ready = True
    app.state.token_signer = token_signer
    app.state.db_pool = pool
    app.state.token_encryption = MagicMock()
    app.state.config = _config(principals)
    return app


def _identity_routes() -> list[tuple[str, str]]:
    app = FastAPI()
    for module in (*IDENTITY_ROUTERS, test_seed):
        app.include_router(module.router, prefix="/api/v1")
    routes = []
    for methods, path, _ in iter_api_routes(app):
        for method in sorted(methods - {"HEAD", "OPTIONS"}):
            if (method, path) in OPEN_TO_USERS:
                continue
            routes.append((method, path.replace("{", "").replace("}", "")))
    return routes


IDENTITY_ROUTES = _identity_routes()


def _call(client: TestClient, method: str, path: str):
    body = {} if method in {"POST", "PATCH"} else None
    if path.endswith("/seeded-role"):
        body = {"role": "user"}
    return client.request(method, path, headers=AUTH_HEADER, json=body)


def _assert_store_untouched(pool) -> None:
    pool.fetchrow.assert_not_called()
    pool.fetch.assert_not_called()
    pool.fetchval.assert_not_called()
    pool.execute.assert_not_called()


class TestOnlyTheUisClientIsAdmitted:
    @pytest.mark.parametrize(("method", "path"), IDENTITY_ROUTES)
    @pytest.mark.parametrize(
        "claims",
        [INTERACTIVE_USER, OTHER_KEYCLOAK_CLIENT, OTHER_COGNITO_CLIENT],
        ids=["interactive-user", "other-keycloak-client", "other-cognito-client"],
    )
    def test_any_other_principal_gets_403(self, mock_pool, claims, method, path):
        client = TestClient(_make_app(mock_pool, claims), raise_server_exceptions=False)
        response = _call(client, method, path)
        assert response.status_code == 403, (
            f"{method} {path} returned {response.status_code} to {claims.sub}; "
            "identity routes must be limited to the UI's own client"
        )
        _assert_store_untouched(mock_pool)

    @pytest.mark.parametrize(("method", "path"), IDENTITY_ROUTES)
    def test_service_account_execution_token_gets_403(self, mock_pool, method, path):
        """A /token/service execution token is a service principal, but not
        the UI's client."""
        signer = TokenSigner()
        token = signer.sign(WORKER_SERVICE_ACCOUNT, "system", ["worker:execute"])
        app = _make_app(mock_pool, INTERACTIVE_USER, token_signer=signer)
        client = TestClient(app, raise_server_exceptions=False)
        body = {"role": "user"} if path.endswith("/seeded-role") else None
        if method in {"POST", "PATCH"}:
            body = body or {}
        response = client.request(
            method, path, headers={"Authorization": f"Bearer {token}"}, json=body
        )
        assert response.status_code == 403
        app.state.jwt_validator.validate_async.assert_not_called()
        _assert_store_untouched(mock_pool)

    @pytest.mark.parametrize(("method", "path"), IDENTITY_ROUTES)
    @pytest.mark.parametrize(
        "claims",
        [SERVICE_PRINCIPAL, COGNITO_MACHINE_CLIENT],
        ids=["keycloak-ui-client", "cognito-ui-client"],
    )
    def test_the_uis_client_is_not_refused(self, mock_pool, claims, method, path):
        client = TestClient(_make_app(mock_pool, claims), raise_server_exceptions=False)
        response = _call(client, method, path)
        assert response.status_code not in (401, 403, 503)

    @pytest.mark.parametrize(("method", "path"), IDENTITY_ROUTES)
    def test_empty_allowlist_admits_no_one(self, mock_pool, method, path):
        app = _make_app(mock_pool, SERVICE_PRINCIPAL, principals=[])
        client = TestClient(app, raise_server_exceptions=False)
        response = _call(client, method, path)
        assert response.status_code == 403
        _assert_store_untouched(mock_pool)

    def test_a_listed_name_must_still_be_a_service_principal(self, mock_pool):
        """An interactive user whose username is the listed name is refused."""
        impostor = INTERACTIVE_USER.model_copy(
            update={"preferred_username": "machine-client-id"}
        )
        client = TestClient(_make_app(mock_pool, impostor))
        response = client.get("/api/v1/sessions", headers=AUTH_HEADER)
        assert response.status_code == 403
        mock_pool.fetch.assert_not_called()

    def test_cognito_user_access_token_is_refused(self, mock_pool):
        """No email, a client_id — but the subject is the user, not the client."""
        client = TestClient(_make_app(mock_pool, COGNITO_USER_ACCESS_TOKEN))
        response = client.get("/api/v1/sessions", headers=AUTH_HEADER)
        assert response.status_code == 403
        mock_pool.fetch.assert_not_called()


class TestRoleIsNotCallerWritable:
    def test_role_only_patch_has_nothing_to_update(self, mock_pool):
        mock_pool.fetchrow.return_value = _user_row()
        client = TestClient(_make_app(mock_pool, SERVICE_PRINCIPAL))
        response = client.patch(
            "/api/v1/user/user-1", json={"role": "admin"}, headers=AUTH_HEADER
        )
        assert response.status_code == 400
        mock_pool.fetchrow.assert_not_called()

    def test_create_ignores_a_supplied_role(self, mock_pool):
        mock_pool.fetchrow.return_value = _user_row()
        client = TestClient(_make_app(mock_pool, SERVICE_PRINCIPAL))
        response = client.post(
            "/api/v1/user",
            json={"id": "user-1", "email": "user@example.com", "role": "admin"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 201
        query, *params = mock_pool.fetchrow.call_args.args
        assert "role" not in query
        assert "admin" not in params


class TestRefusalWithoutBearerOrConfig:
    def test_missing_bearer_is_401(self, mock_pool):
        client = TestClient(_make_app(mock_pool, SERVICE_PRINCIPAL))
        response = client.get("/api/v1/sessions")
        assert response.status_code == 401
        mock_pool.fetch.assert_not_called()

    def test_missing_config_is_503(self, mock_pool):
        app = _make_app(mock_pool, SERVICE_PRINCIPAL)
        app.state.config = None
        response = TestClient(app).get("/api/v1/sessions", headers=AUTH_HEADER)
        assert response.status_code == 503
        _assert_store_untouched(mock_pool)


class TestDirectorySearch:
    def test_interactive_user_may_search(self, mock_pool):
        mock_pool.fetch.return_value = [_user_row(role="admin")]
        client = TestClient(_make_app(mock_pool, INTERACTIVE_USER))
        response = client.get(
            "/api/v1/users/search", params={"q": "user"}, headers=AUTH_HEADER
        )
        assert response.status_code == 200
        entry = response.json()["users"][0]
        assert set(entry) == {"id", "email", "name"}

    def test_short_query_is_refused(self, mock_pool):
        client = TestClient(_make_app(mock_pool, INTERACTIVE_USER))
        response = client.get(
            "/api/v1/users/search", params={"q": " ab "}, headers=AUTH_HEADER
        )
        assert response.status_code == 422
        mock_pool.fetch.assert_not_called()

    def test_wildcards_are_escaped(self, mock_pool):
        client = TestClient(_make_app(mock_pool, INTERACTIVE_USER))
        client.get("/api/v1/users/search", params={"q": "a%_b"}, headers=AUTH_HEADER)
        assert mock_pool.fetch.call_args.args[1] == "%a\\%\\_b%"

    def test_list_users_ignores_search_parameter(self, mock_pool):
        client = TestClient(_make_app(mock_pool, SERVICE_PRINCIPAL))
        client.get("/api/v1/user", params={"q": "user"}, headers=AUTH_HEADER)
        assert "ILIKE" not in mock_pool.fetch.call_args.args[0]


def _composed_app(*, test_seed_enabled: bool) -> FastAPI:
    return create_app(
        WardenConfig(
            database_url="postgresql://localhost/test",
            test_seed_enabled=test_seed_enabled,
        )
    )


class TestSeededRoleRouteIsComposedIn:
    def test_absent_from_app_and_openapi_by_default(self):
        app = _composed_app(test_seed_enabled=False)
        paths = {path for _m, path, _r in iter_api_routes(app)}
        assert SEEDED_ROLE_PATH not in paths
        assert (
            SEEDED_ROLE_PATH not in TestClient(app).get("/openapi.json").json()["paths"]
        )

    def test_present_when_enabled(self):
        app = _composed_app(test_seed_enabled=True)
        paths = {path for _m, path, _r in iter_api_routes(app)}
        assert SEEDED_ROLE_PATH in paths
        assert SEEDED_ROLE_PATH in TestClient(app).get("/openapi.json").json()["paths"]


class TestSeededRole:
    def test_seeds_role(self, mock_pool):
        mock_pool.fetchval.return_value = "admin"
        response = TestClient(_make_app(mock_pool, SERVICE_PRINCIPAL)).put(
            "/api/v1/user/user-1/seeded-role",
            json={"role": "admin"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 200
        assert response.json() == {"role": "admin"}
        assert mock_pool.fetchval.call_args.args[1:] == ("admin", "user-1")

    def test_unknown_role_is_refused(self, mock_pool):
        response = TestClient(_make_app(mock_pool, SERVICE_PRINCIPAL)).put(
            "/api/v1/user/user-1/seeded-role",
            json={"role": "owner"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 422
        mock_pool.fetchval.assert_not_called()

    def test_unknown_user_is_404(self, mock_pool):
        response = TestClient(_make_app(mock_pool, SERVICE_PRINCIPAL)).put(
            "/api/v1/user/nobody/seeded-role",
            json={"role": "user"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 404
