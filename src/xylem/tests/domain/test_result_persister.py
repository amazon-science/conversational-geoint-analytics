"""Tests for ToolResultPersister.

Persistence routing (labeled dataset vs mime document vs passthrough) and
WorkspaceObject recognition used to live (twice, divergently) on
ObjectCatalogueService and InvocationService. These tests exercise the
single source against a mocked catalogue.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.xylem.domain.exceptions import ResultRegistrationError
from fangorn.xylem.domain.models import ToolResultPersistence
from fangorn.xylem.domain.services.result_persister import ToolResultPersister


@pytest.fixture
def catalogue():
    mock = AsyncMock()
    mock.register_output = AsyncMock()
    mock.put_document = AsyncMock()
    return mock


@pytest.fixture
def persister(catalogue):
    return ToolResultPersister(catalogue=catalogue)


def _content(text=None, label=None, mime_type=None, data=None, content_type="text"):
    """Build a mock MCP content item with the given annotations."""
    item = MagicMock()
    item.type = content_type
    item.text = text
    item.data = data
    if label is None and mime_type is None:
        item.annotations = None
    else:
        item.annotations = MagicMock()
        item.annotations.label = label
        item.annotations.mime_type = mime_type
    return item


def _result(content):
    result = MagicMock()
    result.content = content
    return result


class TestIsWorkspaceObject:
    def test_valid(self):
        data = {
            "id": "ds-1",
            "workspace_id": "ws-1",
            "structure": "structured",
        }
        assert ToolResultPersister._is_workspace_object(data) is True

    def test_rejects_legacy_without_structure(self):
        data = {"id": "ds-1", "workspace_id": "ws-1", "location": "s3://b/k"}
        assert ToolResultPersister._is_workspace_object(data) is False

    def test_rejects_missing_workspace_id(self):
        assert (
            ToolResultPersister._is_workspace_object({
                "id": "ds-1",
                "structure": "structured",
            })
            is False
        )

    def test_rejects_non_dict(self):
        assert ToolResultPersister._is_workspace_object([1, 2, 3]) is False
        assert ToolResultPersister._is_workspace_object("string") is False
        assert ToolResultPersister._is_workspace_object(None) is False

    def test_rejects_geojson(self):
        geojson = {"type": "FeatureCollection", "features": []}
        assert ToolResultPersister._is_workspace_object(geojson) is False


class TestPersist:
    async def test_no_content_returns_none(self, persister):
        assert await persister.persist(_result([]), "tool", "server", "ws-1") is None

    async def test_labeled_dataset_registers_and_returns_dto(
        self, persister, catalogue
    ):
        data = {
            "id": "out-1",
            "workspace_id": "ws-1",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "title": "Output",
            "location": "s3://bucket/out",
            "size": 50,
            "table_format": "parquet",
        }
        result = _result([_content(text=json.dumps(data), label="dataset")])

        # The persister validates the payload into a real WorkspaceObject and
        # registers it via the catalogue; the object's .ref drives the artifact.
        catalogue.register_output.return_value = None

        persisted = await persister.persist(result, "tool", "roots-x", "ws-1")
        assert isinstance(persisted, ToolResultPersistence)
        assert persisted.datastore_ref == "out-1"
        assert persisted.result_summary  # compact summary present
        catalogue.register_output.assert_called_once()

    async def test_a_capped_dataset_keeps_its_cap_on_the_artifact(
        self, persister, catalogue
    ):
        data = _dataset_payload(truncated=True, row_cap=2000, size=2000)
        result = _result([_content(text=json.dumps(data), label="dataset")])
        catalogue.register_output.return_value = None

        persisted = await persister.persist(result, "tool", "roots-x", "ws-1")

        assert persisted.artifact["truncated"] is True
        assert persisted.artifact["row_cap"] == 2000

    async def test_non_dataset_text_passes_through(self, persister):
        result = _result([_content(text="just text")])
        assert await persister.persist(result, "tool", "server", "ws-1") is None

    async def test_mime_content_persisted_as_document(self, persister, catalogue):
        meta = MagicMock()
        meta.size = 123
        catalogue.put_document.return_value = meta

        result = _result([_content(text="<html>", mime_type="text/html")])
        persisted = await persister.persist(result, "render", "roots-x", "ws-1")

        assert isinstance(persisted, ToolResultPersistence)
        assert persisted.datastore_ref.startswith("doc-roots-x-render-")
        assert persisted.artifact["mime_type"] == "text/html"
        catalogue.put_document.assert_called_once()

    async def test_declared_parents_from_provenance(self, persister, catalogue):
        data = {
            "id": "out-1",
            "workspace_id": "ws-1",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "title": "Output",
            "location": "s3://bucket/out",
            "table_format": "parquet",
            "provenance": {"source": "roots-x", "parent_ids": ["p-1", "p-2"]},
        }
        result = _result([_content(text=json.dumps(data), label="dataset")])
        persisted = await persister.persist(result, "tool", "roots-x", "ws-1")
        assert persisted.declared_parents == ["p-1", "p-2"]

    async def test_registration_failure_raises_not_swallowed(
        self, persister, catalogue
    ):
        catalogue.register_output.side_effect = Exception("db down")
        data = {
            "id": "out-1",
            "workspace_id": "ws-1",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "title": "Output",
            "location": "s3://bucket/out",
            "table_format": "parquet",
        }
        result = _result([_content(text=json.dumps(data), label="dataset")])
        # A swallowed failure left the agent holding an id the catalogue cannot
        # resolve, so it propagates for the invocation service to flag.
        with pytest.raises(ResultRegistrationError) as exc:
            await persister.persist(result, "tool", "roots-x", "ws-1")
        assert "out-1" in str(exc.value)
        assert exc.value.error_code == ErrorCode.SERVICE_UNAVAILABLE

    async def test_invalid_worker_payload_is_not_retryable(self, persister, catalogue):
        data = {
            "id": "out-1",
            "workspace_id": "ws-1",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "title": "Output",
            "location": "s3://bucket/out",
            "table_format": "parquet",
            "size": "not-a-number",
        }
        result = _result([_content(text=json.dumps(data), label="dataset")])

        with pytest.raises(ResultRegistrationError) as exc:
            await persister.persist(result, "tool", "roots-x", "ws-1")

        assert exc.value.error_code == ErrorCode.INVOCATION_ERROR
        catalogue.register_output.assert_not_called()


def _dataset_payload(**overrides) -> dict:
    data = {
        "id": "out-1",
        "workspace_id": "ws-1",
        "structure": "structured",
        "mime_type": "application/vnd.apache.parquet",
        "title": "Output",
        "location": "s3://bucket/out",
        "size": 2,
        "table_format": "parquet",
    }
    data.update(overrides)
    return data


class TestPreviewCollection:
    """Preview selection is by PREVIEW label, never by guessing at size."""

    async def test_preview_labeled_block_is_kept(self, persister):
        """A PREVIEW-labeled block survives persistence so the agent sees it."""
        result = _result([
            _content(text="rows: A=11.91, B=25.52", label="preview"),
            _content(text=json.dumps(_dataset_payload()), label="dataset"),
        ])
        persisted = await persister.persist(result, "RunSQLQuery", "roots-x", "ws-1")
        assert [b["text"] for b in persisted.preview] == ["rows: A=11.91, B=25.52"]

    async def test_unlabeled_block_is_dropped_regardless_of_size(self, persister):
        """An unlabeled assistant dump is stripped even when small.

        This is the core win over a size heuristic: selection is by label, so
        a small-but-unlabeled raw payload never leaks into the LLM context.
        """
        result = _result([
            _content(text="small unlabeled dump"),
            _content(text=json.dumps(_dataset_payload()), label="dataset"),
        ])
        persisted = await persister.persist(result, "tool", "roots-x", "ws-1")
        assert persisted.preview == []

    async def test_a_data_block_reaches_the_persister_and_stays_out_of_it(
        self, persister
    ):
        """The persister still receives the DATA block, and must ignore it.

        Row routing happens on ``content_items``, not on ``result.content``, so
        ``persist()`` is handed all three blocks a real producer emits. Two label
        checks keep the rows out of the record: preview selection skips a
        non-PREVIEW block, and the document fallback walks every non-DATASET
        index — so a DATA block picked up by either would put the rows in the
        catalogue, which is the one outcome this boundary exists to prevent.
        """
        rows = json.dumps([{"a": 1}, {"a": 2}])
        result = _result([
            _content(text="rows: A=11.91", label="preview"),
            _content(text=json.dumps(_dataset_payload()), label="dataset"),
            _content(text=rows, label="data"),
        ])

        persisted = await persister.persist(result, "RunSQLQuery", "roots-x", "ws-1")

        assert [b["text"] for b in persisted.preview] == ["rows: A=11.91"]
        assert rows not in json.dumps(persisted.model_dump(), default=str)

    async def test_oversized_preview_is_dropped_by_backstop(self, persister):
        """A PREVIEW block over the cap is dropped (mislabel backstop)."""
        from fangorn.xylem.domain.services.result_persister import (
            _DEFAULT_MAX_PREVIEW_CHARS,
        )

        result = _result([
            _content(text="x" * (_DEFAULT_MAX_PREVIEW_CHARS + 1), label="preview"),
            _content(text=json.dumps(_dataset_payload()), label="dataset"),
        ])
        persisted = await persister.persist(result, "tool", "roots-x", "ws-1")
        assert persisted.preview == []

    async def test_preview_cap_is_configurable(self, catalogue):
        """A lower configured cap drops a block the default would have kept."""
        preview_text = "x" * 100
        tight = ToolResultPersister(catalogue=catalogue, max_preview_chars=50)
        result = _result([
            _content(text=preview_text, label="preview"),
            _content(text=json.dumps(_dataset_payload()), label="dataset"),
        ])
        persisted = await tight.persist(result, "tool", "roots-x", "ws-1")
        assert persisted.preview == []

    async def test_dataset_json_block_is_never_a_preview(self, persister):
        """The DATASET payload block is never surfaced as a preview."""
        ds_json = json.dumps(_dataset_payload())
        result = _result([_content(text=ds_json, label="dataset")])
        persisted = await persister.persist(result, "tool", "roots-x", "ws-1")
        assert persisted.preview == []


class TestDocumentLineagePassthrough:
    """The mime-document persist path forwards parent datasets when given them.

    This is the generic fallback for raw mime content (e.g. an image blob).
    Agent-authored artifacts do NOT flow through here — they return as labeled
    WorkspaceObjects and their lineage is recorded by entmoot's
    POST /lineage/artifact call — so these tests exercise the passthrough with
    a neutral mime-content tool, not SaveArtifact.
    """

    async def test_document_forwards_parents_when_provided(self, persister, catalogue):
        meta = MagicMock()
        meta.size = 10
        catalogue.put_document.return_value = meta

        result = _result([_content(text="<html>", mime_type="text/html")])
        persisted = await persister.persist(
            result,
            "RenderImage",
            "roots-x",
            "ws-1",
            parent_dataset_ids=["p-1", "p-2"],
        )

        assert catalogue.put_document.call_args.kwargs["parent_dataset_ids"] == [
            "p-1",
            "p-2",
        ]
        assert persisted.declared_parents == ["p-1", "p-2"]

    async def test_document_with_no_parents_declares_none(self, persister, catalogue):
        meta = MagicMock()
        meta.size = 10
        catalogue.put_document.return_value = meta

        result = _result([_content(text="<html>", mime_type="text/html")])
        persisted = await persister.persist(result, "RenderImage", "roots-x", "ws-1")

        assert catalogue.put_document.call_args.kwargs["parent_dataset_ids"] is None
        assert persisted.declared_parents == []

    async def test_structured_dataset_lineage_from_provenance(
        self, persister, catalogue
    ):
        # The labeled-dataset path derives declared_parents from provenance —
        # same first-class lineage treatment artifacts now get.
        data = {
            "id": "out-1",
            "workspace_id": "ws-1",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "title": "Output",
            "location": "s3://bucket/out",
            "size": 50,
            "table_format": "parquet",
            "provenance": {"source": "roots-x", "parent_ids": ["p-1", "p-2"]},
        }
        result = _result([_content(text=json.dumps(data), label="dataset")])
        persisted = await persister.persist(result, "tool", "roots-x", "ws-1")
        assert persisted.declared_parents == ["p-1", "p-2"]
