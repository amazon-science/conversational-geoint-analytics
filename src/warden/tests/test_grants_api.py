"""Tests for the scheduled-execution minting route.

Verifies POST /executions/scheduled: the service-scope trust gate, derived
authority from the owner's live membership, scope ceiling enforcement, and the
claims of the minted token itself.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fangorn.warden.api.routes.grants import router as grants_router
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.models.grants import MAX_SCOPES, ScheduledExecutionRequest


@pytest.fixture
def mock_jwt_validator():
    validator = MagicMock()
    validator.validate.return_value = JWTClaims(
        sub="user-1",
        exp=9999999999,
        iss="http://keycloak/realms/fangorn",
    )

    async def _validate_async(token):
        return validator.validate(token)

    validator.validate_async = AsyncMock(side_effect=_validate_async)
    return validator


@pytest.fixture
def mock_workspace_store():
    store = MagicMock()
    # Default: owner role (has all scopes)
    store.get_user_role = AsyncMock(return_value="owner")
    return store


@pytest.fixture
def token_signer():
    return TokenSigner()


@pytest.fixture
def audit_store():
    store = MagicMock()
    store.record_decision_background = MagicMock()
    return store


@pytest.fixture
def app(mock_jwt_validator, mock_workspace_store, token_signer, audit_store):
    app = FastAPI()
    app.include_router(grants_router, prefix="/api/v1")
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.workspace_store = mock_workspace_store
    app.state.token_signer = token_signer
    app.state.audit_store = audit_store
    app.state.config = MagicMock(
        service_token_allowed_accounts=["service-account-fangorn-api"],
        service_token_account_scopes={
            "service-account-fangorn-api": [
                "scheduler:read",
                "worker:execute",
            ]
        },
        execution_token_ttl=3600,
    )
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


class TestCreateScheduledExecution:
    """Tests for POST /executions/scheduled (grant-free, derived authority)."""

    def _service_token(self, token_signer, scopes):
        return token_signer.sign(
            subject="service-account-fangorn-api",
            workspace_id="system",
            scopes=scopes,
        )

    def _body(self, **overrides):
        body = {
            "workspace_id": "ws-test",
            "principal_id": "analyst",
            "scopes": ["read", "execute"],
            "resource_type": "script",
            "resource_id": "script-1",
        }
        body.update(overrides)
        return body

    def test_mints_for_member_owner(self, client, token_signer, mock_workspace_store):
        """A worker:execute service caller mints a token for a member owner.

        The token acts AS the declared owner (subject), never the service; no
        grant is created or read.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")
        response = client.post(
            "/api/v1/executions/scheduled",
            json=self._body(),
            headers={
                "Authorization": f"Bearer "
                f"{self._service_token(token_signer, ['worker:execute'])}"
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["principal_id"] == "analyst"
        assert data["workspace_id"] == "ws-test"
        assert data["delegate_id"] == "entmoot-scheduler"
        assert not any("grant" in key for key in data)
        # The token is the only security artifact this endpoint produces, and its
        # claims — not the echoed body — are what /authorize acts on. Decode it
        # and pin them: it acts AS the owner (sub), in the owner's workspace, as
        # the scheduler delegate, with exactly the requested scopes and NO
        # grant claim (authority is re-derived from live membership downstream).
        claims = token_signer.verify(data["token"])
        assert claims["sub"] == "analyst"
        assert claims["warden:workspace_id"] == "ws-test"
        assert claims["warden:delegate_id"] == "entmoot-scheduler"
        assert set(claims["warden:scopes"]) == {"read", "execute"}
        assert not any("grant" in key for key in claims)
        # TTL comes from the operator knob (execution_token_ttl), not the signer
        # default — this endpoint must not diverge from _authorize_and_sign.
        assert claims["exp"] - claims["iat"] == 3600
        # Authorized against the OWNER's live membership, not the caller's.
        mock_workspace_store.get_user_role.assert_awaited_once_with(
            "ws-test", "analyst"
        )

    def test_mints_the_callers_run_id_into_the_token(
        self, client, token_signer, mock_workspace_store
    ):
        """The run id the caller names is what the token audits under.

        This is the join between the two identities in play: the caller proves
        itself with its own service credential, the token acts as the owner, and
        the run id travels inside it so every downstream decision lands in the
        audit log against the owner, under the one run.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")
        response = client.post(
            "/api/v1/executions/scheduled",
            json=self._body(execution_id="sched-deadbeef"),
            headers={
                "Authorization": f"Bearer "
                f"{self._service_token(token_signer, ['worker:execute'])}"
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["execution_id"] == "sched-deadbeef"
        claims = token_signer.verify(data["token"])
        assert claims["warden:execution_id"] == "sched-deadbeef"
        # Still the owner's identity, not the caller's.
        assert claims["sub"] == "analyst"

    def test_omitting_the_run_id_mints_an_unbound_token(
        self, client, token_signer, mock_workspace_store
    ):
        """A worker from the previous release keeps minting through a deploy.

        It sends no execution_id, so the claim is absent and /authorize falls
        back to a per-call id — the behaviour before the run id was carried.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")
        response = client.post(
            "/api/v1/executions/scheduled",
            json=self._body(),
            headers={
                "Authorization": f"Bearer "
                f"{self._service_token(token_signer, ['worker:execute'])}"
            },
        )
        assert response.status_code == 200
        assert response.json()["execution_id"] is None
        assert "warden:execution_id" not in token_signer.verify(
            response.json()["token"]
        )

    def test_every_outcome_lands_in_the_decision_log(
        self, client, token_signer, mock_workspace_store, audit_store
    ):
        """The mint leaves queryable evidence, not just a log line.

        The delegation_grants row this endpoint replaces was the durable answer
        to "what unattended authority existed"; with the table dropped, a log
        line answers it only for as long as logs are retained. Each row is
        attributed to the OWNER with the calling workload as the delegate, which
        is the same shape the run's downstream /authorize rows carry — so they
        join on principal, workspace and execution id.
        """
        header = {
            "Authorization": f"Bearer "
            f"{self._service_token(token_signer, ['worker:execute'])}"
        }
        body = self._body(execution_id="sched-deadbeef")

        mock_workspace_store.get_user_role = AsyncMock(return_value="member")
        assert (
            client.post(
                "/api/v1/executions/scheduled", json=body, headers=header
            ).status_code
            == 200
        )
        mock_workspace_store.get_user_role = AsyncMock(return_value=None)
        assert (
            client.post(
                "/api/v1/executions/scheduled", json=body, headers=header
            ).status_code
            == 403
        )

        recorded = [
            call.kwargs
            for call in audit_store.record_decision_background.call_args_list
        ]
        assert [r["decision"] for r in recorded] == ["allowed", "denied"]
        for row in recorded:
            assert row["principal_id"] == "analyst"
            assert row["delegate_id"] == "entmoot-scheduler"
            assert row["workspace_id"] == "ws-test"
            assert row["resource"] == "script:script-1"
            assert row["execution_id"] == "sched-deadbeef"
            assert row["metadata"]["caller"] == "service-account-fangorn-api"

    def test_an_untrusted_caller_is_audited_too(
        self, client, token_signer, audit_store
    ):
        """The trust-gate deny is the one an operator most needs to find."""
        response = client.post(
            "/api/v1/executions/scheduled",
            json=self._body(),
            headers={
                "Authorization": f"Bearer "
                f"{self._service_token(token_signer, ['scheduler:read'])}"
            },
        )

        assert response.status_code == 403
        row = audit_store.record_decision_background.call_args.kwargs
        assert row["decision"] == "denied"
        assert "service scope" in row["reason"]

    def test_rejects_scopes_beyond_a_scheduled_run(
        self, client, token_signer, mock_workspace_store
    ):
        """The owner's role is not the only ceiling — nor a sufficient one.

        An owner holds `manage`, so ceilinging on the role alone let a
        `worker:execute` caller mint a managing token acting as them, from an
        endpoint whose runs only ever need read+execute. Refused before the
        membership lookup, so an over-broad ask costs no database round trip.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="owner")

        response = client.post(
            "/api/v1/executions/scheduled",
            json=self._body(scopes=["read", "execute", "manage"]),
            headers={
                "Authorization": f"Bearer "
                f"{self._service_token(token_signer, ['worker:execute'])}"
            },
        )

        assert response.status_code == 403, response.text
        assert "manage" in response.json()["detail"], response.text
        # Refused ahead of the role lookup.
        mock_workspace_store.get_user_role.assert_not_awaited()

    def test_rejects_caller_without_service_scope(self, client, token_signer):
        """A service subject lacking worker:execute cannot mint (the trust gate)."""
        response = client.post(
            "/api/v1/executions/scheduled",
            json=self._body(),
            headers={
                "Authorization": f"Bearer "
                f"{self._service_token(token_signer, ['scheduler:read'])}"
            },
        )
        assert response.status_code == 403

    def test_rejects_non_member_or_archived_owner(
        self, client, token_signer, mock_workspace_store
    ):
        """None role (owner removed OR workspace archived) is refused — this is
        the whole point: authority is live, so a dead workspace stops running."""
        mock_workspace_store.get_user_role = AsyncMock(return_value=None)
        response = client.post(
            "/api/v1/executions/scheduled",
            json=self._body(),
            headers={
                "Authorization": f"Bearer "
                f"{self._service_token(token_signer, ['worker:execute'])}"
            },
        )
        assert response.status_code == 403
        # WHICH 403: the endpoint has three, and a drifted allowlist would make
        # the trust gate fire first and still green this test without ever
        # reaching the membership check it is named for.
        assert response.json()["detail"] == (
            "Schedule owner is not a member of an active workspace"
        ), response.text

    def test_ceilings_scopes_by_owner_role(
        self, client, token_signer, mock_workspace_store
    ):
        """A viewer owner cannot yield an execute-scoped token."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="viewer")
        response = client.post(
            "/api/v1/executions/scheduled",
            json=self._body(scopes=["read", "execute"]),
            headers={
                "Authorization": f"Bearer "
                f"{self._service_token(token_signer, ['worker:execute'])}"
            },
        )
        assert response.status_code == 403
        # The role ceiling specifically — it is the only thing stopping a
        # viewer-owned schedule from getting `execute`, so name it.
        assert "execute" in response.json()["detail"], response.text

    def test_request_model_rejects_empty_and_oversize_scopes(self):
        """The mint request bounds its scope list (1..MAX_SCOPES).

        An empty list is a caller bug (a scheduled run always needs a scope), and
        an oversize list is the fan-out guard the deleted grant model carried.
        """
        fields = {
            "workspace_id": "ws-test",
            "principal_id": "analyst",
            "resource_type": "script",
            "resource_id": "script-1",
        }
        with pytest.raises(ValidationError):
            ScheduledExecutionRequest(scopes=[], **fields)
        with pytest.raises(ValidationError):
            ScheduledExecutionRequest(scopes=["read"] * (MAX_SCOPES + 1), **fields)
