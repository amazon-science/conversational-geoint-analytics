"""``is_workspace_artifact`` against the record Xylem really returns.

The predicate reads ``workspace_id``, ``provenance.source`` and ``location`` off
Xylem's ``GET /api/v1/datasets/{id}`` body. The other artifact tests hand it a
dict, so a renamed or re-nested field in Xylem's response model would make it
fail closed, breaking Get, Update and Delete for every artifact, with unit CI
still green. This drives the real chain instead: the payload
``DocumentStorage`` emits, Xylem's catalogue mapping, the dataset GET's
response model, then JSON as FastAPI serialises it.

Imports Xylem in a test only; ``roots`` itself still never imports it.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.encoders import jsonable_encoder

from fangorn.heartwood.enums import ContentLabels, DatasetStatus
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.core.storage import DocumentStorage
from fangorn.roots.platform.artifacts.services.ownership import is_workspace_artifact
from fangorn.xylem.api.rest.routes.datasets import WorkspaceObjectResponse, _to_response
from fangorn.xylem.domain.services.catalogue import ObjectCatalogueService

WS = "ws-caller"


@pytest.fixture
def storage() -> DocumentStorage:
    return DocumentStorage(
        bucket="b", prefix="xylem", source_name="roots-platform-artifacts"
    )


async def _xylem_get_body(storage: DocumentStorage) -> dict:
    """Save an artifact and return the JSON body Xylem's GET would serve."""
    cm = AsyncMock()
    cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    cm.__aexit__ = AsyncMock(return_value=False)
    with patch("fangorn.roots.core.storage.document.aws_client", return_value=cm):
        blocks = await storage.persist_and_respond(
            workspace_id=WS,
            artifact_id="art-1",
            title="Report",
            content="# Report",
            description="An artifact",
            summary="Saved",
            mime_type="text/markdown",
        )
    dataset_block = next(
        b for b in blocks if ContentLabels.of(b) is ContentLabels.DATASET
    )
    output = WorkspaceObject.model_validate(json.loads(dataset_block.text))

    meta = ObjectCatalogueService._meta_from_object(
        output, WS, status=DatasetStatus.COMPLETE
    )
    response = _to_response(meta)
    assert isinstance(response, WorkspaceObjectResponse)
    return jsonable_encoder(response)


class TestPredicateAcceptsRealXylemRecords:
    @pytest.mark.asyncio
    async def test_own_saved_artifact_is_accepted(self, storage):
        body = await _xylem_get_body(storage)

        assert is_workspace_artifact(body, WS, storage)

    @pytest.mark.asyncio
    async def test_location_is_where_the_predicate_reads_it(self, storage):
        """A missing ``location`` reads as "no bytes" and is accepted, so a
        renamed field would pass the check above without being checked."""
        body = await _xylem_get_body(storage)

        assert body["location"] == storage.get_output_location(
            WS, "art-1", "text/markdown"
        )

    @pytest.mark.asyncio
    async def test_same_record_from_another_workspace_is_refused(self, storage):
        body = await _xylem_get_body(storage)

        assert not is_workspace_artifact(body, "ws-other", storage)
