"""Route coverage for the artifact lineage endpoint.

``POST /lineage/artifact`` is the "items from an Entmoot call" path: the
orchestrator records an artifact's lineage explicitly after the save, passing
ONLY the artifact id. The route derives the parents server-side from the objects
this session actually READ (``read_dataset_ids``, recorded when each call handed
the data back), never from the caller or from LLM output, and attaches them as
input edges of the invocation that already saved the artifact — so one save is
one node in the lineage graph.

Provenance is what running code produced, so recording it needs ``execute``:
a scheduled run records it, a viewer does not.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.models.delegation import SCHEDULED_EXECUTION_SCOPES
from fangorn.xylem.api.rest.dependencies import (
    get_lineage_service,
    get_metadata_store,
    get_request_context,
)
from fangorn.xylem.api.rest.routes.lineage import router
from fangorn.xylem.domain.exceptions import LineageBusyError


@pytest.fixture
def mock_context() -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        workspace_id="ws-1",
        execution_id="exec-1",
        auth_token="token",
        scopes=["read", "write", "execute"],
    )


@pytest.fixture
def mock_lineage_service() -> AsyncMock:
    service = AsyncMock()
    service.record = AsyncMock(return_value=None)
    # Default: the session read two objects.
    service.read_dataset_ids = AsyncMock(return_value=["ds-1", "ds-2"])
    # Default: the gateway already recorded the SaveArtifact call.
    service.producing_invocation_id = AsyncMock(return_value="cedar-save")
    return service


@pytest.fixture
def mock_metadata_store() -> AsyncMock:
    """A store where the artifact exists — the endpoint's precondition."""
    store = AsyncMock()
    store.get_dataset = AsyncMock(return_value=MagicMock(id="doc-1"))
    return store


def _client(
    context: RequestContext, lineage_service: AsyncMock, metadata_store: AsyncMock
) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_request_context] = lambda: context
    app.dependency_overrides[get_lineage_service] = lambda: lineage_service
    app.dependency_overrides[get_metadata_store] = lambda: metadata_store

    @app.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = context
        return await call_next(request)

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client(mock_context, mock_lineage_service, mock_metadata_store) -> TestClient:
    return _client(mock_context, mock_lineage_service, mock_metadata_store)


class TestRecordArtifactLineageRoute:
    def test_parents_are_what_the_session_read(
        self, client: TestClient, mock_lineage_service: AsyncMock
    ):
        """Parents come from the session's recorded edges, not the request."""
        response = client.post(
            "/api/v1/lineage/artifact",
            json={"artifact_id": "doc-1"},
        )
        assert response.status_code == 202
        assert response.json()["status"] == "recorded"

        # The read set is computed for this execution, excluding the artifact.
        mock_lineage_service.read_dataset_ids.assert_awaited_once()
        read_kwargs = mock_lineage_service.read_dataset_ids.await_args
        # The caller's own workspace only.
        assert read_kwargs.args[0] == ["ws-1"]
        # execution ids are a LIST (session-scoped); no session ids in the body
        # → just this request's own execution.
        assert read_kwargs.args[1] == ["exec-1"]
        assert read_kwargs.kwargs["exclude"] == "doc-1"

        mock_lineage_service.record.assert_awaited_once()
        kwargs = mock_lineage_service.record.await_args.kwargs
        assert kwargs["workspace_id"] == "ws-1"
        assert kwargs["execution_id"] == "exec-1"
        assert kwargs["input_dataset_ids"] == ["ds-1", "ds-2"]
        assert kwargs["output_dataset_ids"] == ["doc-1"]

    def test_parents_attach_to_the_invocation_that_saved_the_artifact(
        self, client: TestClient, mock_lineage_service: AsyncMock
    ):
        """One save is one node.

        The gateway already recorded the SaveArtifact call when it registered the
        artifact, so the parents go onto THAT invocation. Keying a fresh
        invocation off the artifact id drew the same save twice in the lineage
        graph — the parented one plus a childless duplicate.
        """
        response = client.post(
            "/api/v1/lineage/artifact",
            json={"artifact_id": "doc-1"},
        )
        assert response.status_code == 202

        producer_args = mock_lineage_service.producing_invocation_id.await_args
        # Scoped to the writing workspace — the edges are written there.
        assert producer_args.args == (["ws-1"], "doc-1")

        kwargs = mock_lineage_service.record.await_args.kwargs
        assert kwargs["invocation_id"] == "cedar-save"
        assert kwargs["invocation_id"] != "doc-1"

    def test_falls_back_to_the_artifact_id_when_no_producer_recorded(
        self, client: TestClient, mock_lineage_service: AsyncMock
    ):
        """Gateway lineage recording is best-effort, so the row can be missing.

        Provenance still gets recorded — keyed by the artifact id, as before.
        """
        mock_lineage_service.producing_invocation_id = AsyncMock(return_value=None)
        response = client.post(
            "/api/v1/lineage/artifact",
            json={"artifact_id": "doc-1"},
        )
        assert response.status_code == 202
        kwargs = mock_lineage_service.record.await_args.kwargs
        assert kwargs["invocation_id"] == "doc-1"
        assert kwargs["input_dataset_ids"] == ["ds-1", "ds-2"]

    def test_nothing_read_records_empty_parents(
        self, client: TestClient, mock_lineage_service: AsyncMock
    ):
        """A document authored from prose alone read nothing — truthful []."""
        mock_lineage_service.read_dataset_ids = AsyncMock(return_value=[])
        response = client.post(
            "/api/v1/lineage/artifact",
            json={"artifact_id": "doc-1"},
        )
        assert response.status_code == 202
        kwargs = mock_lineage_service.record.await_args.kwargs
        assert kwargs["input_dataset_ids"] == []
        assert kwargs["output_dataset_ids"] == ["doc-1"]

    def test_request_cannot_supply_parents(
        self, client: TestClient, mock_lineage_service: AsyncMock
    ):
        """A caller-supplied parent_ids is ignored — provenance is server-derived.

        Even if a client sends the old ``parent_ids`` field, the route derives
        parents from the recorded call graph, so those never reach ``record``.
        """
        response = client.post(
            "/api/v1/lineage/artifact",
            json={"artifact_id": "doc-1", "parent_ids": ["forged-1", "forged-2"]},
        )
        assert response.status_code == 202
        kwargs = mock_lineage_service.record.await_args.kwargs
        assert kwargs["input_dataset_ids"] == ["ds-1", "ds-2"]

    def test_session_execution_ids_are_unioned_with_this_execution(
        self, client: TestClient, mock_lineage_service: AsyncMock
    ):
        """Session scope: the source lookup spans every turn of the chat.

        The orchestrator supplies the session's execution ids; the route unions
        them with this request's own (deduped, order-preserving) so an artifact
        saved in a later turn still credits datasets fetched in earlier turns.
        """
        response = client.post(
            "/api/v1/lineage/artifact",
            json={
                "artifact_id": "doc-1",
                # turn-1 and turn-2 executions; exec-1 (this turn) also present.
                "execution_ids": ["exec-0", "exec-1"],
            },
        )
        assert response.status_code == 202
        read_args = mock_lineage_service.read_dataset_ids.await_args
        # exec-0 (earlier turn) + exec-1 (this turn), deduped — not just exec-1.
        assert read_args.args[1] == ["exec-0", "exec-1"]

    def test_an_artifact_that_does_not_exist_is_rejected(
        self,
        client: TestClient,
        mock_lineage_service: AsyncMock,
        mock_metadata_store: AsyncMock,
    ):
        """Provenance for an object that was never created is meaningless.

        Recording it anyway wrote an invocation row and edges hanging off
        nothing, for any id a caller cared to claim.
        """
        mock_metadata_store.get_dataset = AsyncMock(return_value=None)

        response = client.post(
            "/api/v1/lineage/artifact",
            json={"artifact_id": "never-saved"},
        )

        assert response.status_code == 404
        mock_lineage_service.record.assert_not_awaited()
        mock_lineage_service.read_dataset_ids.assert_not_awaited()

    def test_existence_is_checked_in_the_writing_workspace(
        self, client: TestClient, mock_metadata_store: AsyncMock
    ):
        """Another workspace's object is not this workspace's to annotate."""
        client.post("/api/v1/lineage/artifact", json={"artifact_id": "doc-1"})
        assert mock_metadata_store.get_dataset.await_args.args == ("ws-1", "doc-1")

    def test_service_failure_is_swallowed(
        self, client: TestClient, mock_lineage_service: AsyncMock
    ):
        """A record failure must not fail the caller — the artifact is saved."""
        mock_lineage_service.record = AsyncMock(side_effect=RuntimeError("no table"))
        response = client.post(
            "/api/v1/lineage/artifact",
            json={"artifact_id": "doc-1"},
        )
        assert response.status_code == 202
        assert response.json()["status"] == "error"


class TestGetLineageTimeout:
    """The xylem pool's 10 s command_timeout (#18) bounds the lineage traversal.

    The audit (docs/investigations/db-command-timeout-audit.md) measured the
    ``direction=both`` walk at up to a minute on a busy graph, so under the
    default it can time out. The client must get a 504 that says so, not a
    generic 500.
    """

    @pytest.mark.parametrize(
        "error",
        [TimeoutError(), asyncpg.exceptions.QueryCanceledError("canceled")],
        ids=["command_timeout", "statement_timeout"],
    )
    def test_timeout_is_a_504_with_a_message(
        self, client: TestClient, mock_lineage_service: AsyncMock, error: Exception
    ):
        mock_lineage_service.get_lineage_graph = AsyncMock(side_effect=error)

        response = client.get("/api/v1/lineage/ds-1")

        assert response.status_code == 504
        detail = response.json()["detail"]
        assert "timed out" in detail
        assert "depth" in detail

    def test_other_failures_stay_500(
        self, client: TestClient, mock_lineage_service: AsyncMock
    ):
        mock_lineage_service.get_lineage_graph = AsyncMock(
            side_effect=RuntimeError("boom")
        )

        response = client.get("/api/v1/lineage/ds-1")

        assert response.status_code == 500


class TestGetLineageBusy:
    """Traversals are capped per process (PostgresLineageStore) so they cannot
    take every connection of the pool the gateway shares; a refused one is a
    retryable 503, not a 500 or a 504."""

    def test_busy_is_a_503_with_retry_after(
        self, client: TestClient, mock_lineage_service: AsyncMock
    ):
        mock_lineage_service.get_lineage_graph = AsyncMock(
            side_effect=LineageBusyError()
        )

        response = client.get("/api/v1/lineage/ds-1")

        assert response.status_code == 503
        assert response.headers["Retry-After"] == "2"
        assert "Retry" in response.json()["detail"]


class TestWhoMayRecordLineage:
    def test_a_scheduled_run_records_it(
        self, mock_context, mock_lineage_service, mock_metadata_store
    ):
        run = mock_context.model_copy(
            update={"scopes": sorted(SCHEDULED_EXECUTION_SCOPES)}
        )

        response = _client(run, mock_lineage_service, mock_metadata_store).post(
            "/api/v1/lineage/artifact", json={"artifact_id": "doc-1"}
        )

        assert response.status_code == 202, response.text
        mock_lineage_service.record.assert_awaited_once()

    def test_a_viewer_is_refused(
        self, mock_context, mock_lineage_service, mock_metadata_store
    ):
        viewer = mock_context.model_copy(update={"scopes": ["read"]})

        response = _client(viewer, mock_lineage_service, mock_metadata_store).post(
            "/api/v1/lineage/artifact", json={"artifact_id": "doc-1"}
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "Missing required scope: execute"
        mock_lineage_service.record.assert_not_awaited()
