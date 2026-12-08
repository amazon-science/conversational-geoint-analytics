"""Tests for upload REST API endpoints.

The routes are thin: they translate a request into one ``UploadService`` call
and its refusals into status codes. So these drive a *real* ``UploadService``
over mocked ports rather than a mocked service — a mock would assert only that
the route called something, which is the part least likely to break. What is
worth pinning here is the wire contract itself: what each request may carry,
what each response exposes, and which status each refusal becomes.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from fangorn.heartwood.enums import DatasetStatus
from fangorn.xylem.api.rest.routes.upload import router
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services import ObjectCatalogueService, UploadService

WS = "ws-test-upload"
BUCKET = "bucket"


class _InjectAuthContextMiddleware(BaseHTTPMiddleware):
    """Inject auth_context into request state for require_scope checks."""

    def __init__(self, app, context):
        super().__init__(app)
        self._context = context

    async def dispatch(self, request, call_next):
        request.state.auth_context = self._context
        return await call_next(request)


def _key_for(meta) -> str:
    return f"xylem/{meta.workspace_id}/{meta.source}/{meta.id}.md"


@pytest.fixture
def rows() -> dict:
    return {}


@pytest.fixture
def mock_handler():
    """Create a mock object storage handler."""
    handler = MagicMock()
    handler.bucket = BUCKET
    handler.get_location = MagicMock(
        side_effect=lambda meta: f"s3://{BUCKET}/{_key_for(meta)}"
    )
    handler.generate_presigned_put_url = AsyncMock(
        side_effect=lambda dataset, **_: (
            "https://s3.example.com/presigned-url",
            _key_for(dataset),
        )
    )
    handler.content_length = AsyncMock(return_value=1024)
    return handler


@pytest.fixture
def mock_metadata(rows):
    """A metadata port whose atomic_update rolls back when the mutator raises."""

    async def put(workspace_id, meta):
        rows[(workspace_id, meta.id)] = meta.model_copy(deep=True)

    async def get(workspace_id, dataset_id):
        row = rows.get((workspace_id, dataset_id))
        return row.model_copy(deep=True) if row else None

    async def atomic(workspace_id, dataset_id, mutate):
        row = rows.get((workspace_id, dataset_id))
        if row is None:
            return None
        updated = await mutate(row.model_copy(deep=True))
        rows[(workspace_id, dataset_id)] = updated
        return updated

    metadata = MagicMock()
    metadata.put_dataset = AsyncMock(side_effect=put)
    metadata.get_dataset = AsyncMock(side_effect=get)
    metadata.atomic_update = AsyncMock(side_effect=atomic)
    return metadata


@pytest.fixture
def upload_service(mock_handler, mock_metadata):
    return UploadService(
        handler=mock_handler,
        catalogue=ObjectCatalogueService(
            handler=mock_handler, metadata_store=mock_metadata
        ),
        ttl_seconds=3600,
        grace_seconds=900,
    )


@pytest.fixture
def mock_context():
    """Create a mock request context."""
    ctx = MagicMock()
    ctx.workspace_id = WS
    ctx.scopes = ["read", "write"]
    return ctx


@pytest.fixture
def app(upload_service, mock_context):
    """Create a test FastAPI app with upload routes."""
    test_app = FastAPI()
    test_app.include_router(router, prefix="/api/v1")

    from fangorn.xylem.api.rest.dependencies import get_upload_service

    test_app.dependency_overrides[get_upload_service] = lambda: upload_service

    from fangorn.warden.client import get_request_context

    test_app.dependency_overrides[get_request_context] = lambda: mock_context

    # Add middleware so require_scope can find auth_context on request.state
    test_app.add_middleware(_InjectAuthContextMiddleware, context=mock_context)

    return test_app


@pytest.fixture
def client(app):
    return TestClient(app)


def _presign(client, **overrides):
    body = {"title": "Test Upload", "mime_type": "text/markdown"}
    body.update(overrides)
    return client.post("/api/v1/upload/presign", json=body)


class TestPresignEndpoint:
    """Tests for POST /upload/presign."""

    def test_creates_the_object_and_answers_201(self, client, rows):
        response = _presign(client)

        assert response.status_code == 201
        ref_id = response.json()["ref"]["id"]
        assert rows[(WS, ref_id)].status == DatasetStatus.PENDING

    def test_response_is_url_ttl_key_and_ref(self, client):
        data = _presign(client).json()

        assert set(data) == {"upload_url", "expires_in", "s3_key", "ref"}
        assert data["expires_in"] == 3600
        assert data["ref"]["id"].startswith("upload-")
        assert data["ref"]["mime_type"] == "text/markdown"

    def test_the_ref_carries_no_location(self, client):
        """s3_key is the one place the storage path appears in the flow."""
        ref = _presign(client).json()["ref"]

        assert "location" not in ref

    def test_the_workspace_comes_from_the_request_context(self, client, rows):
        ref_id = _presign(client).json()["ref"]["id"]

        assert (WS, ref_id) in rows

    def test_language_is_declared_at_presign(self, client, rows):
        """Complete takes only an id, so presign is the one place a code
        document's syntax language can be set — and it must reach the row."""
        ref_id = _presign(client, mime_type="text/x-python", language="python").json()[
            "ref"
        ]["id"]

        assert rows[(WS, ref_id)].language == "python"

    def test_source_is_not_accepted(self, client, rows):
        """Provenance is a key segment and the marker complete trusts, so a
        caller must not be able to choose it — and must be told it cannot,
        rather than have it silently ignored."""
        response = _presign(client, source="my-tool")

        assert response.status_code == 422
        assert rows == {}

    def test_signs_the_declared_mime_type(self, client, mock_handler):
        _presign(client, mime_type="image/png")

        kwargs = mock_handler.generate_presigned_put_url.call_args.kwargs
        assert kwargs["content_type"] == "image/png"

    def test_a_signing_failure_is_500_and_strands_no_usable_object(
        self, client, mock_handler, rows
    ):
        """The object is opened before the URL is signed, so a signing failure
        leaves it PENDING — never COMPLETE and unreadable."""
        mock_handler.generate_presigned_put_url = AsyncMock(
            side_effect=RuntimeError("no credentials")
        )

        response = _presign(client)

        assert response.status_code == 500
        assert response.json()["detail"] == "Failed to generate upload URL"
        assert [row.status for row in rows.values()] == [DatasetStatus.PENDING]

    def test_a_structured_upload_is_parquet(self, client):
        ref = _presign(client, structure="structured").json()["ref"]

        assert ref["table_format"] == "parquet"

    @pytest.mark.parametrize("structure", ["unstructured", "blob"])
    def test_a_non_structured_upload_has_no_table_format(self, client, structure):
        ref = _presign(client, structure=structure).json()["ref"]

        assert ref["table_format"] is None


class TestCompleteEndpoint:
    """Tests for POST /upload/complete."""

    def test_completes_by_id_alone(self, client, rows):
        ref_id = _presign(client).json()["ref"]["id"]

        response = client.post("/api/v1/upload/complete", json={"id": ref_id})

        assert response.status_code == 200
        assert response.json()["id"] == ref_id
        assert rows[(WS, ref_id)].status == DatasetStatus.COMPLETE

    def test_answers_with_a_ref_and_no_location(self, client):
        ref_id = _presign(client).json()["ref"]["id"]

        data = client.post("/api/v1/upload/complete", json={"id": ref_id}).json()

        assert "location" not in data
        assert data["structure"] == "unstructured"
        assert data["size"] == 1024  # from the HEAD, not the client

    def test_refuses_a_redescription_of_the_object(self, client, rows):
        """structure/mime_type/source are declared at presign and live on the
        row. Re-declaring them could change the derived key and strand a good
        PUT, so the request refuses them outright."""
        ref_id = _presign(client).json()["ref"]["id"]

        response = client.post(
            "/api/v1/upload/complete",
            json={"id": ref_id, "structure": "blob", "source": "elsewhere"},
        )

        assert response.status_code == 422
        assert rows[(WS, ref_id)].status == DatasetStatus.PENDING

    def test_an_unknown_id_is_404(self, client):
        response = client.post("/api/v1/upload/complete", json={"id": "upload-nope"})

        assert response.status_code == 404

    def test_an_existing_non_upload_object_is_409_and_untouched(self, client, rows):
        """Complete only ever closes a pending upload; any other object's row
        is left exactly as it was."""
        existing = WorkspaceObjectMeta(
            id="esri-result-1",
            workspace_id=WS,
            source="roots-geospatial-esri",
            structure="structured",
            title="Features",
            status=DatasetStatus.PENDING,
            location=f"s3://{BUCKET}/xylem/{WS}/roots-geospatial-esri/esri-result-1.parquet",
        )
        rows[(WS, existing.id)] = existing
        before = existing.model_dump()

        response = client.post("/api/v1/upload/complete", json={"id": "esri-result-1"})

        assert response.status_code == 409
        assert "not an upload" in response.json()["detail"]
        assert rows[(WS, "esri-result-1")].model_dump() == before

    def test_completing_twice_is_409(self, client):
        ref_id = _presign(client).json()["ref"]["id"]
        client.post("/api/v1/upload/complete", json={"id": ref_id})

        response = client.post("/api/v1/upload/complete", json={"id": ref_id})

        assert response.status_code == 409
        assert "not pending" in response.json()["detail"]

    def test_missing_bytes_are_409_with_an_actionable_detail(
        self, client, mock_handler, rows
    ):
        """409, not 404: the ref is real and still completable, which a client
        needs to tell apart from an id that names nothing."""
        mock_handler.content_length = AsyncMock(return_value=None)
        ref_id = _presign(client).json()["ref"]["id"]

        response = client.post("/api/v1/upload/complete", json={"id": ref_id})

        assert response.status_code == 409
        assert "PUT the file" in response.json()["detail"]
        assert rows[(WS, ref_id)].status == DatasetStatus.PENDING


class TestUploadServiceUnavailable:
    """The route fails closed when the service was never wired up."""

    def test_presign_is_503_without_an_upload_service(self, mock_context):
        # No app.state.upload_service, and no dependency override — the real
        # get_upload_service runs. Handing out a write credential from an ad-hoc
        # service the app never configured is worse than refusing.
        test_app = FastAPI()
        test_app.include_router(router, prefix="/api/v1")

        from fangorn.warden.client import get_request_context

        test_app.dependency_overrides[get_request_context] = lambda: mock_context
        test_app.add_middleware(_InjectAuthContextMiddleware, context=mock_context)

        response = TestClient(test_app).post(
            "/api/v1/upload/presign",
            json={"title": "Test", "mime_type": "text/plain"},
        )
        assert response.status_code == 503
        assert response.json()["detail"] == "Upload service not initialized"
