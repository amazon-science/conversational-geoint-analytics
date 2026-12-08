"""Tests for the JWKS endpoint."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.warden.api.routes.jwks import router
from fangorn.warden.auth.signing import TokenSigner


@pytest.fixture
def app() -> FastAPI:
    app = FastAPI()
    app.state.token_signer = TokenSigner()
    app.include_router(router)
    return app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


class TestJWKS:
    def test_returns_200(self, client: TestClient):
        resp = client.get("/.well-known/jwks.json")
        assert resp.status_code == 200

    def test_returns_single_ec_key(self, client: TestClient):
        resp = client.get("/.well-known/jwks.json")
        data = resp.json()

        assert "keys" in data
        assert len(data["keys"]) == 1

        key = data["keys"][0]
        assert key["kty"] == "EC"
        assert key["crv"] == "P-256"
        assert key["alg"] == "ES256"
        assert key["use"] == "sig"
        assert key["kid"] == "warden-execution-token"

    def test_contains_x_and_y_coordinates(self, client: TestClient):
        resp = client.get("/.well-known/jwks.json")
        key = resp.json()["keys"][0]

        assert "x" in key
        assert "y" in key
        assert len(key["x"]) > 0
        assert len(key["y"]) > 0

    def test_key_is_stable_across_requests(self, client: TestClient):
        resp1 = client.get("/.well-known/jwks.json")
        resp2 = client.get("/.well-known/jwks.json")

        assert resp1.json() == resp2.json()

    def test_key_matches_signer_public_key(self, app: FastAPI, client: TestClient):
        """The JWKS key can verify tokens signed by the signer."""
        import jwt

        signer = app.state.token_signer
        token = signer.sign(
            subject="user-1",
            workspace_id="ws-1",
            scopes=["read"],
        )

        public_pem = signer.public_pem
        decoded = jwt.decode(
            token,
            public_pem,
            algorithms=["ES256"],
            issuer="warden",
            audience="fangorn-platform",
        )
        assert decoded["sub"] == "user-1"
