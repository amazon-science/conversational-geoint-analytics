"""Tests for POST /token/service — k8s TokenReview-authenticated service tokens.

The endpoint lets an in-cluster service mint an execution token by presenting
its projected ServiceAccount token (validated via TokenReview) instead of
holding an IdP client secret. These tests mock the TokenReview validator and
assert the endpoint's authn/authz gating around the shared signing path.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.warden.api.routes.token_exchange import router
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.auth.token_review import ServiceAccountIdentity, TokenReviewError

_ALLOWED_SA = "system:serviceaccount:fangorn-platform:fangorn-platform"


@pytest.fixture
def token_signer():
    return TokenSigner()


@pytest.fixture
def mock_workspace_store():
    store = MagicMock()
    store.get_user_role = AsyncMock(return_value="member")
    store.touch_workspace_access = AsyncMock()
    return store


def _make_app(token_signer, workspace_store, validator, *, enabled=True):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.token_signer = token_signer
    app.state.workspace_store = workspace_store
    app.state.token_review_validator = validator
    config = MagicMock()
    config.execution_token_ttl = 3600
    config.system_workspace_subject_prefixes = [
        "service-account-",
        "system:serviceaccount:",
    ]
    config.service_token_enabled = enabled
    config.service_token_allowed_accounts = [_ALLOWED_SA]
    config.service_token_account_scopes = {_ALLOWED_SA: ["scheduler:read"]}
    app.state.config = config
    return app


def _validator(identity=None, error=None):
    v = MagicMock()
    if error is not None:
        v.validate = AsyncMock(side_effect=error)
    else:
        v.validate = AsyncMock(return_value=identity)
    return v


class TestServiceTokenEndpoint:
    def test_valid_sa_token_mints_system_token(
        self, token_signer, mock_workspace_store
    ):
        """An allowlisted SA gets a signed service token bound to its identity."""
        validator = _validator(
            ServiceAccountIdentity(username=_ALLOWED_SA, audiences=["warden"])
        )
        app = _make_app(token_signer, mock_workspace_store, validator)
        client = TestClient(app)

        resp = client.post(
            "/api/v1/token/service",
            json={"scope": ["scheduler:read"], "workspace_id": "system"},
            headers={"Authorization": "Bearer projected-sa-token"},
        )
        assert resp.status_code == 200, resp.text
        claims = token_signer.verify(resp.json()["access_token"])
        assert claims["sub"] == _ALLOWED_SA
        assert claims["warden:workspace_id"] == "system"
        assert claims["warden:scopes"] == ["scheduler:read"]
        validator.validate.assert_awaited_once_with("projected-sa-token")

    def test_lower_case_bearer_is_accepted(self, token_signer, mock_workspace_store):
        """The auth scheme is case-insensitive (RFC 7235)."""
        validator = _validator(
            ServiceAccountIdentity(username=_ALLOWED_SA, audiences=["warden"])
        )
        client = TestClient(_make_app(token_signer, mock_workspace_store, validator))

        resp = client.post(
            "/api/v1/token/service",
            json={"scope": ["scheduler:read"], "workspace_id": "system"},
            headers={"Authorization": "bearer projected-sa-token"},
        )

        assert resp.status_code == 200, resp.text
        validator.validate.assert_awaited_once_with("projected-sa-token")

    def test_scope_escalation_is_rejected(self, token_signer, mock_workspace_store):
        validator = _validator(
            ServiceAccountIdentity(username=_ALLOWED_SA, audiences=["warden"])
        )
        app = _make_app(token_signer, mock_workspace_store, validator)

        response = TestClient(app).post(
            "/api/v1/token/service",
            json={
                "scope": ["scheduler:read", "worker:execute"],
                "workspace_id": "system",
            },
            headers={"Authorization": "Bearer projected-sa-token"},
        )

        assert response.status_code == 403
        assert "requested scopes" in response.json()["detail"]

    def test_disabled_returns_503(self, token_signer, mock_workspace_store):
        validator = _validator(
            ServiceAccountIdentity(username=_ALLOWED_SA, audiences=["warden"])
        )
        app = _make_app(token_signer, mock_workspace_store, validator, enabled=False)
        resp = TestClient(app).post(
            "/api/v1/token/service",
            json={"workspace_id": "system"},
            headers={"Authorization": "Bearer t"},
        )
        assert resp.status_code == 503

    def test_missing_token_returns_401(self, token_signer, mock_workspace_store):
        app = _make_app(token_signer, mock_workspace_store, _validator())
        resp = TestClient(app).post(
            "/api/v1/token/service", json={"workspace_id": "system"}
        )
        assert resp.status_code == 401

    def test_unauthenticated_sa_token_returns_403(
        self, token_signer, mock_workspace_store
    ):
        """TokenReview says the token isn't valid → 403."""
        app = _make_app(token_signer, mock_workspace_store, _validator(identity=None))
        resp = TestClient(app).post(
            "/api/v1/token/service",
            json={"workspace_id": "system"},
            headers={"Authorization": "Bearer bad"},
        )
        assert resp.status_code == 403

    def test_non_allowlisted_sa_denied(self, token_signer, mock_workspace_store):
        """A validly-authenticated but NON-allowlisted SA is rejected (fail closed)."""
        validator = _validator(
            ServiceAccountIdentity(
                username="system:serviceaccount:default:sneaky",
                audiences=["warden"],
            )
        )
        app = _make_app(token_signer, mock_workspace_store, validator)
        resp = TestClient(app).post(
            "/api/v1/token/service",
            json={"workspace_id": "system"},
            headers={"Authorization": "Bearer projected-sa-token"},
        )
        assert resp.status_code == 403
        assert "not authorized" in resp.json()["detail"].lower()

    def test_tokenreview_infra_failure_returns_503(
        self, token_signer, mock_workspace_store
    ):
        """If TokenReview itself can't run, fail closed with 503 (retryable),
        not a hard 403."""
        app = _make_app(
            token_signer,
            mock_workspace_store,
            _validator(error=TokenReviewError("api server down")),
        )
        resp = TestClient(app).post(
            "/api/v1/token/service",
            json={"workspace_id": "system"},
            headers={"Authorization": "Bearer t"},
        )
        assert resp.status_code == 503

    def test_service_account_cannot_mint_user_scopes_directly(
        self, token_signer, mock_workspace_store
    ):
        """A service mint cannot grant workspace-user scopes directly.

        Scheduled runs acquire owner-derived authority via
        ``/api/v1/executions/scheduled``, not by a raw ``/token/service`` mint.
        """
        validator = _validator(
            ServiceAccountIdentity(username=_ALLOWED_SA, audiences=["warden"])
        )
        app = _make_app(token_signer, mock_workspace_store, validator)

        resp = TestClient(app).post(
            "/api/v1/token/service",
            json={
                "scope": ["read"],
                "workspace_id": "ws-private",
                "delegate_id": "entmoot-scheduler",
            },
            headers={"Authorization": "Bearer projected-sa-token"},
        )
        assert resp.status_code == 403
