"""API docs must be reachable through the gateway's /warden prefix.

The gateway strips /warden before the app sees a request, so the docs pages
and the OpenAPI spec must emit *gateway-prefixed* URLs — the FastAPI defaults
(root-relative "/openapi.json") resolve against the gateway origin and land
on the UI catch-all. FastAPI's root_path is deliberately not used: starlette
Mounts fold root_path into child scopes, which 404s mounted sub-apps.
"""

import pytest
from fastapi.testclient import TestClient

from fangorn.warden.api.main import create_app
from fangorn.warden.config import WardenConfig


@pytest.fixture(scope="module")
def client():
    # No lifespan: the docs endpoints must not depend on runtime resources.
    return TestClient(
        create_app(WardenConfig(database_url="postgresql://localhost/test"))
    )


class TestDocsUrls:
    def test_no_root_path_is_set(self, client):
        # root_path would break mounted sub-apps (see module docstring).
        assert client.app.root_path == ""

    def test_swagger_ui_references_the_prefixed_spec(self, client):
        response = client.get("/docs")
        assert response.status_code == 200
        assert "'/warden/openapi.json'" in response.text

    def test_redoc_references_the_prefixed_spec(self, client):
        response = client.get("/redoc")
        assert response.status_code == 200
        assert '"/warden/openapi.json"' in response.text

    def test_openapi_servers_point_at_the_gateway_prefix(self, client):
        response = client.get("/openapi.json")
        assert response.status_code == 200
        servers = response.json()["servers"]
        assert [s["url"] for s in servers] == ["/warden"]

    def test_api_routes_stay_unprefixed(self, client):
        # The spec's paths are what the app actually serves post-rewrite;
        # none of them may carry the gateway prefix.
        paths = client.get("/openapi.json").json()["paths"]
        assert paths, "no API paths in the spec"
        assert not [p for p in paths if p.startswith("/warden")]
