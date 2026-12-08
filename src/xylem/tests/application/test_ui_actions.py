"""Tests for the ``open_document`` validation rules, called directly.

The rules about what counts as a viewable document and what a table must carry to
place blocks live in the use case, not the MCP handler. The MCP-level behaviour
(report lines, workspace context) is covered in ``tests/mcp/test_ui_action_tool.py``;
these exercise the rules with a stubbed catalogue so a regression is pinned to the
module that owns them.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import (
    TEXT_EXTRACTION_TRANSFORMATION,
    VIEWABLE_DOCUMENT_MIME_TYPES,
    Dimensions,
    TabularInfo,
)
from fangorn.xylem.application.use_cases.ui_actions import (
    OPEN_DOCUMENT_ACTION,
    validate_open_document,
)
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services import ObjectCatalogueService

CHUNK_COLUMNS = (
    "block_id",
    "document_id",
    "page",
    "text",
    "bbox_left",
    "bbox_top",
    "bbox_width",
    "bbox_height",
)


def blob(object_id: str, mime_type: str | None = "application/pdf"):
    return WorkspaceObjectMeta(
        id=object_id,
        workspace_id="ws-1",
        structure=DataStructure.BLOB,
        source="user-upload",
        title=object_id,
        location=f"s3://bucket/{object_id}",
        mime_type=mime_type,
    )


def table(
    object_id: str,
    columns: tuple[str, ...] = CHUNK_COLUMNS,
    *,
    parents: list[str] | None = None,
    transformation: str | None = None,
):
    return WorkspaceObjectMeta(
        id=object_id,
        workspace_id="ws-1",
        structure=DataStructure.STRUCTURED,
        source="roots-text-documents",
        title=object_id,
        location=f"s3://bucket/{object_id}.parquet",
        dimensions=Dimensions(
            tabular=TabularInfo(
                columns=[{"name": c, "type": "VARCHAR"} for c in columns],
                identity_column="block_id" if "block_id" in columns else None,
            )
        ),
        parent_dataset_ids=parents or [],
        transformation=transformation,
    )


def catalogue(**by_id) -> MagicMock:
    async def lookup(_ws, object_id):
        return by_id.get(object_id)

    store = MagicMock(spec=ObjectCatalogueService)
    store.get_meta_hydrated = AsyncMock(side_effect=lookup)
    return store


def context() -> MagicMock:
    ctx = MagicMock()
    ctx.workspace_id = "ws-1"
    return ctx


async def check(store, **item) -> str | None:
    return await validate_open_document(
        store, context(), {"action": OPEN_DOCUMENT_ACTION, **item}
    )


class TestSharedDefinitions:
    def test_the_action_name_is_the_one_the_sdk_sends(self):
        assert OPEN_DOCUMENT_ACTION == "open_document"

    def test_tiff_is_not_viewable(self):
        """Textract reads it, but browsers cannot display it."""
        assert "image/tiff" not in VIEWABLE_DOCUMENT_MIME_TYPES


@pytest.mark.asyncio
class TestDocument:
    @pytest.mark.parametrize("mime", sorted(VIEWABLE_DOCUMENT_MIME_TYPES))
    async def test_each_viewable_type_is_accepted(self, mime):
        assert await check(catalogue(doc=blob("doc", mime)), document_id="doc") is None

    @pytest.mark.parametrize("mime", ["image/tiff", "text/csv", None])
    async def test_anything_else_is_refused(self, mime):
        reason = await check(catalogue(doc=blob("doc", mime)), document_id="doc")

        assert reason is not None and "cannot render" in reason

    async def test_a_table_is_not_a_document(self):
        reason = await check(catalogue(t=table("t")), document_id="t")

        assert reason is not None and "not an uploaded file" in reason

    async def test_a_missing_document_is_refused(self):
        reason = await check(catalogue(), document_id="gone")

        assert reason is not None and "not found" in reason

    @pytest.mark.parametrize("page", [0, -1, "3", 1.5, True])
    async def test_a_bad_page_is_refused_before_any_lookup(self, page):
        store = catalogue(doc=blob("doc"))

        reason = await check(store, document_id="doc", page=page)

        assert reason is not None and "positive integer" in reason
        store.get_meta_hydrated.assert_not_awaited()


@pytest.mark.asyncio
class TestTable:
    async def test_an_extraction_of_this_document_is_accepted(self):
        store = catalogue(
            doc=blob("doc"),
            t=table(
                "t", parents=["doc"], transformation=TEXT_EXTRACTION_TRANSFORMATION
            ),
        )

        assert await check(store, document_id="doc", dataset_id="t") is None

    async def test_a_query_without_document_id_is_accepted(self):
        columns = tuple(c for c in CHUNK_COLUMNS if c != "document_id")
        store = catalogue(doc=blob("doc"), t=table("t", columns))

        assert await check(store, document_id="doc", dataset_id="t") is None

    @pytest.mark.parametrize(
        "missing",
        ["block_id", "page", "bbox_left", "bbox_top", "bbox_width", "bbox_height"],
    )
    async def test_each_missing_block_column_is_named(self, missing):
        columns = tuple(c for c in CHUNK_COLUMNS if c != missing)
        store = catalogue(doc=blob("doc"), t=table("t", columns))

        reason = await check(store, document_id="doc", dataset_id="t")

        assert reason is not None and f"has no {missing} column" in reason

    async def test_a_structured_table_with_no_recorded_schema_is_refused(self):
        bare = WorkspaceObjectMeta(
            id="t",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            source="rest",
            title="Registered by hand",
            location="s3://bucket/t.parquet",
        )

        reason = await check(
            catalogue(doc=blob("doc"), t=bare), document_id="doc", dataset_id="t"
        )

        assert reason is not None
        assert "no recorded column schema" in reason
        assert "is not a table" not in reason

    async def test_a_non_table_is_refused(self):
        store = catalogue(doc=blob("doc"), other=blob("other"))

        reason = await check(store, document_id="doc", dataset_id="other")

        assert reason is not None and "is not a table" in reason

    async def test_another_documents_extraction_is_refused(self):
        store = catalogue(
            doc=blob("doc"),
            t=table(
                "t",
                parents=["elsewhere"],
                transformation=TEXT_EXTRACTION_TRANSFORMATION,
            ),
        )

        reason = await check(store, document_id="doc", dataset_id="t")

        assert reason is not None and "different document" in reason

    async def test_block_ids_need_a_table(self):
        reason = await check(
            catalogue(doc=blob("doc")), document_id="doc", block_ids=["b"]
        )

        assert reason is not None and "needs 'dataset_id'" in reason

    async def test_a_lookup_that_raises_is_reported_not_raised(self):
        store = MagicMock(spec=ObjectCatalogueService)
        store.get_meta_hydrated = AsyncMock(side_effect=RuntimeError("db down"))

        reason = await check(store, document_id="doc")

        assert reason is not None and "db down" in reason
