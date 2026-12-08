"""Unit tests for fangorn.heartwood.testing.route_call_sites.

Each service's route-call-site guard is only as honest as this matcher: a match
that's too loose lets an untested route pass, one that's too strict fails a
build over a route that is tested. Both directions are pinned here.
"""

import pytest
from fastapi import APIRouter, FastAPI

from fangorn.heartwood.testing import untested_routes
from fangorn.heartwood.testing.route_call_sites import is_called, path_regex, route_keys


@pytest.fixture
def app():
    """An app with a prefixed router, a nested path, and a multi-verb route."""
    app = FastAPI()
    router = APIRouter()

    @router.get("/user/{user_id}")
    async def get_user(user_id: str) -> dict:
        return {}

    @router.post("/user")
    async def create_user() -> dict:
        return {}

    @router.api_route("/proxy{path:path}", methods=["GET", "POST", "PUT"])
    async def proxy(path: str) -> dict:
        return {}

    app.include_router(router, prefix="/api/v1")
    return app


class TestPathRegex:
    @pytest.mark.parametrize(
        "text",
        [
            'client.get("/api/v1/user/u-1")',
            'client.get(f"/api/v1/user/{user_id}")',
            'http.get(f"{WARDEN_URL}/api/v1/user/{uid}")',
            'client.get("/user/abc")',
            'client.get(f"{base}/user/{uid}?x=1")',
            'client.get("/api/v1/user/u-1/")',
            "this.http.get(`/user/${encodeURIComponent(id)}`)",
        ],
    )
    def test_matches_call_sites(self, text):
        assert path_regex("/api/v1/user/{user_id}").search(text)

    @pytest.mark.parametrize(
        "text",
        [
            'client.get("/api/v1/users")',
            'client.get("/api/v1/user/u-1/logout")',
            'client.get("/api/v1/userx/1")',
            'client.get("/api/v1/sessions/user/1")',
        ],
    )
    def test_rejects_other_paths(self, text):
        assert not path_regex("/api/v1/user/{user_id}").search(text)

    def test_path_converter_is_catch_all(self):
        regex = path_regex("/api/v1/proxy{path:path}")
        assert regex.search('client.get("/api/v1/proxy/xylem/api/v1/x")')


class TestIsCalled:
    def test_verb_must_match(self):
        sources = ['client.post("/api/v1/user", json={})']
        assert is_called("POST", "/api/v1/user", sources)
        assert not is_called("GET", "/api/v1/user", sources)

    def test_generic_request_reads_the_quoted_verb(self):
        sources = ['client.request("PATCH", "/api/v1/user/1")']
        assert is_called("PATCH", "/api/v1/user/{user_id}", sources)
        assert not is_called("DELETE", "/api/v1/user/{user_id}", sources)

    def test_no_visible_verb_counts_as_called(self):
        assert is_called("GET", "/api/v1/user", ['URL = "/api/v1/user"\n'])

    def test_multi_verb_route_matches_any_verb(self):
        sources = ['client.put("/api/v1/proxy/a/b")']
        assert is_called("*", "/api/v1/proxy{path:path}", sources)


class TestRouteKeys:
    def test_keys_by_declared_verb_and_full_path(self, app):
        assert route_keys(app) == {
            ("GET", "/api/v1/user/{user_id}"),
            ("POST", "/api/v1/user"),
            ("*", "/api/v1/proxy{path:path}"),
        }


class TestUntestedRoutes:
    def test_reports_only_routes_no_file_calls(self, app, tmp_path):
        (tmp_path / "test_users.py").write_text(
            'def test_get(client):\n    client.get("/api/v1/user/u-1")\n'
        )
        (tmp_path / "client.test.ts").write_text(
            "await http.put(`/api/v1/proxy/${path}`);\n"
        )
        assert untested_routes(app, [tmp_path]) == {("POST", "/api/v1/user")}

    def test_ignores_node_modules(self, app, tmp_path):
        vendored = tmp_path / "node_modules" / "pkg"
        vendored.mkdir(parents=True)
        (vendored / "index.ts").write_text('client.post("/api/v1/user")\n')
        assert ("POST", "/api/v1/user") in untested_routes(app, [tmp_path])

    def test_excluded_file_is_not_a_call_site(self, app, tmp_path):
        guard = tmp_path / "test_route_call_sites.py"
        guard.write_text('BASELINE = {("POST", "/api/v1/user")}\n')
        assert ("POST", "/api/v1/user") not in untested_routes(app, [tmp_path])
        assert ("POST", "/api/v1/user") in untested_routes(
            app, [tmp_path], exclude=[guard]
        )
