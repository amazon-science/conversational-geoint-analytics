"""Tests for the StartDocumentAnalysis / GetDocumentAnalysis MCP handlers.

Handlers are invoked in-process against a mocked context (every parameter
passed explicitly — the decorated function does not resolve Field defaults).
"""

from __future__ import annotations

import inspect
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.shared.exceptions import McpError

os.environ.setdefault("ROOTS_TEXT_ANALYSIS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_TEXT_ANALYSIS_WARDEN_URL", "http://warden:8010")
os.environ.setdefault("ROOTS_TEXT_ANALYSIS_AWS_REGION", "us-east-1")

from botocore.exceptions import ClientError  # noqa: E402

from fangorn.heartwood.enums import DataStructure  # noqa: E402
from fangorn.heartwood.exceptions import ErrorCode  # noqa: E402
from fangorn.heartwood.mcp import WorkerContext  # noqa: E402
from fangorn.heartwood.models import WorkspaceObject  # noqa: E402
from fangorn.heartwood.utils.context import RequestContext  # noqa: E402
from fangorn.roots.text.documents.app import app, config  # noqa: E402
from fangorn.roots.text.documents.clients import ObjectTooLargeError  # noqa: E402
from fangorn.roots.text.documents.services import split_pages  # noqa: E402
from fangorn.roots.text.documents.tools._helpers import (  # noqa: E402
    translate_textract_error,
)
from fangorn.roots.text.documents.tools.analyze_document import (  # noqa: E402
    analyze_document_tool,
)
from fangorn.roots.text.documents.tools.get_document_analysis import (  # noqa: E402
    get_document_analysis_tool,
)
from fangorn.roots.text.documents.tools.start_document_analysis import (  # noqa: E402
    start_document_analysis_tool,
)

from ._documents import make_pdf, make_tiff  # noqa: E402

_ONE_PAGE_PDF = make_pdf([(100, 100)])


def _request_context(**overrides) -> RequestContext:
    defaults = {
        "principal_id": "user-123",
        "principal_type": "user",
        "workspace_id": "ws-test-abc",
        "scopes": ["read", "write", "execute"],
        "auth_token": "test-jwt-token",
        "execution_id": "exec-000",
    }
    defaults.update(overrides)
    return RequestContext(**defaults)


def _init_state() -> tuple[AsyncMock, AsyncMock]:
    """Populate app.state the tool-scope builder reads; return (textract, storage)."""
    textract = AsyncMock()
    textract.start_document_analysis = AsyncMock(return_value={"JobId": "job-123"})
    storage = AsyncMock()
    storage.persist_and_respond = AsyncMock(return_value=[MagicMock()])
    storage.empty_result = MagicMock(return_value=[MagicMock()])
    app.state.textract_client = textract
    app.state.storage = storage
    return textract, storage


def _patch_ctx():
    worker = WorkerContext(
        workspace_id="ws-test-abc",
        tool_call_id="tc-test",
        execution_id="exec-000",
        request_context=_request_context(),
    )
    return patch(
        "fangorn.heartwood.mcp.tool.get_worker_context",
        return_value=worker,
    )


def _document(**overrides) -> WorkspaceObject:
    defaults = {
        "id": "doc-1",
        "workspace_id": "ws-test-abc",
        "title": "Uploaded report",
        "structure": DataStructure.BLOB,
        "mime_type": "application/pdf",
        "location": "s3://test-bucket/xylem/ws-test-abc/upload/doc-1.pdf",
    }
    defaults.update(overrides)
    return WorkspaceObject(**defaults)


class TestStartDocumentAnalysisHandler:
    @pytest.mark.asyncio
    async def test_starts_job_and_returns_job_id(self):
        textract, _ = _init_state()
        with _patch_ctx():
            response = await start_document_analysis_tool(
                ctx=MagicMock(),
                document=_document(),
                feature_types=["TABLES", "FORMS"],
            )

        textract.start_document_analysis.assert_awaited_once_with(
            s3_bucket="test-bucket",
            s3_key="xylem/ws-test-abc/upload/doc-1.pdf",
            feature_types=["TABLES", "FORMS"],
        )
        payload = json.loads(response[0].text)
        assert payload["job_id"] == "job-123"
        assert payload["status"] == "IN_PROGRESS"
        assert payload["document_id"] == "doc-1"

    def test_layout_is_a_default_feature(self):
        default = (
            inspect
            .signature(start_document_analysis_tool)
            .parameters["feature_types"]
            .default.default
        )
        assert default == ["TABLES", "FORMS", "LAYOUT"]

    @pytest.mark.asyncio
    async def test_rejects_unsupported_mime_type(self):
        textract, _ = _init_state()
        with _patch_ctx():
            with pytest.raises(McpError):
                await start_document_analysis_tool(
                    ctx=MagicMock(),
                    document=_document(
                        mime_type="application/vnd.apache.parquet",
                    ),
                    feature_types=["TABLES"],
                )
        textract.start_document_analysis.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_invalid_feature_type(self):
        textract, _ = _init_state()
        with _patch_ctx():
            with pytest.raises(McpError):
                await start_document_analysis_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    feature_types=["TABLES", "QUERIES_ARE_NOT_SUPPORTED"],
                )
        textract.start_document_analysis.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_non_s3_location(self):
        textract, _ = _init_state()
        with _patch_ctx():
            with pytest.raises(McpError):
                await start_document_analysis_tool(
                    ctx=MagicMock(),
                    document=_document(location="https://example.com/doc.pdf"),
                    feature_types=["TABLES"],
                )
        textract.start_document_analysis.assert_not_called()


class TestAnalyzeDocumentHandler:
    @pytest.mark.asyncio
    async def test_analyzes_and_persists_flattened_blocks(self):
        textract, storage = _init_state()
        textract.analyze_document = AsyncMock(
            return_value={
                "DocumentMetadata": {"Pages": 1},
                "Blocks": [
                    {"Id": "b-1", "BlockType": "PAGE", "Page": 1},
                    {
                        "Id": "b-2",
                        "BlockType": "LINE",
                        "Page": 1,
                        "Text": "Hello",
                        "Confidence": 99.0,
                    },
                ],
            }
        )
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=_ONE_PAGE_PDF),
            ) as read_bytes,
        ):
            await analyze_document_tool(
                ctx=MagicMock(),
                document=_document(),
                output_title="Report blocks",
                feature_types=["TABLES", "FORMS"],
            )

        # Both bounds come from config, not module constants. The cap applied
        # while reading is the *source* cap, not the per-request one.
        read_bytes.assert_awaited_once_with(
            "us-east-1",
            "test-bucket",
            "xylem/ws-test-abc/upload/doc-1.pdf",
            workspace_id="ws-test-abc",
            max_bytes=config.max_source_document_bytes,
            chunk_bytes=config.read_chunk_bytes,
        )
        textract.analyze_document.assert_awaited_once_with(
            document_bytes=_ONE_PAGE_PDF,
            feature_types=["TABLES", "FORMS"],
        )
        kwargs = storage.persist_and_respond.call_args.kwargs
        assert kwargs["title"] == "Report blocks"
        assert kwargs["identity_column"] == "block_id"
        gdf = kwargs["gdf"]
        assert list(gdf["block_id"]) == ["b-1", "b-2"]
        assert list(gdf["block_type"]) == ["PAGE", "LINE"]

    @pytest.mark.asyncio
    async def test_persisted_chunks_carry_text_and_the_document_id(self):
        """Layout paragraphs reach the frame readable, tagged with their document."""
        textract, storage = _init_state()
        textract.analyze_document = AsyncMock(
            return_value={
                "DocumentMetadata": {"Pages": 1},
                "Blocks": [
                    {"Id": "l-1", "BlockType": "LINE", "Page": 1, "Text": "Berth 7"},
                    {"Id": "l-2", "BlockType": "LINE", "Page": 1, "Text": "corroded"},
                    {
                        "Id": "p-1",
                        "BlockType": "LAYOUT_TEXT",
                        "Page": 1,
                        "Relationships": [{"Type": "CHILD", "Ids": ["l-1", "l-2"]}],
                    },
                ],
            }
        )
        document = _document()
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=_ONE_PAGE_PDF),
            ),
        ):
            await analyze_document_tool(
                ctx=MagicMock(),
                document=document,
                output_title="Report blocks",
                feature_types=["LAYOUT"],
            )

        gdf = storage.persist_and_respond.call_args.kwargs["gdf"]
        chunk = gdf[gdf["block_id"] == "p-1"].iloc[0]
        assert chunk["text"] == "Berth 7 corroded"
        assert set(gdf["document_id"]) == {document.id}

    def test_layout_is_a_default_feature(self):
        default = (
            inspect
            .signature(analyze_document_tool)
            .parameters["feature_types"]
            .default.default
        )
        assert default == ["TABLES", "FORMS", "LAYOUT"]

    @pytest.mark.asyncio
    async def test_output_is_labelled_and_described_by_the_document(self):
        """The output names its transformation and the document's title.

        The lineage parent is inferred by Xylem from the `document` argument,
        so the tool supplies only the label inference cannot.
        """
        textract, storage = _init_state()
        textract.analyze_document = AsyncMock(
            return_value={
                "DocumentMetadata": {"Pages": 1},
                "Blocks": [{"Id": "b-1", "BlockType": "PAGE", "Page": 1}],
            }
        )
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=_ONE_PAGE_PDF),
            ),
        ):
            await analyze_document_tool(
                ctx=MagicMock(),
                document=_document(id="doc-42", title="Q3 Inspection Report"),
                output_title="Report blocks",
                feature_types=["TABLES"],
            )

        kwargs = storage.persist_and_respond.call_args.kwargs
        assert kwargs["transformation"] == "textract_analysis"
        assert "Q3 Inspection Report" in kwargs["description"]

    @pytest.mark.asyncio
    async def test_oversized_document_rejected_without_textract_call(self):
        textract, storage = _init_state()
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(side_effect=ObjectTooLargeError(25 * 1024 * 1024)),
            ),
        ):
            with pytest.raises(
                McpError, match="source document limit.*StartDocumentAnalysis"
            ):
                await analyze_document_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    output_title="Report blocks",
                    feature_types=["TABLES"],
                )
        textract.analyze_document.assert_not_called()
        storage.persist_and_respond.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejects_unsupported_mime_type_before_reading(self):
        textract, _ = _init_state()
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(),
            ) as read_bytes,
        ):
            with pytest.raises(McpError):
                await analyze_document_tool(
                    ctx=MagicMock(),
                    document=_document(
                        mime_type="application/vnd.apache.parquet",
                    ),
                    output_title="Report blocks",
                    feature_types=["TABLES"],
                )
        read_bytes.assert_not_called()
        textract.analyze_document.assert_not_called()

    @pytest.mark.asyncio
    async def test_multi_page_pdf_is_analysed_once_per_page_with_original_pages(self):
        textract, storage = _init_state()
        calls: list[bytes] = []

        async def analyze(document_bytes, feature_types):
            calls.append(document_bytes)
            # A single-page response always says Page 1.
            return {
                "DocumentMetadata": {"Pages": 1},
                "Blocks": [
                    {"Id": f"line-{len(calls)}", "BlockType": "LINE", "Page": 1}
                ],
            }

        textract.analyze_document = analyze
        pdf = make_pdf([(100, 100), (200, 200), (300, 300)])
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=pdf),
            ),
        ):
            await analyze_document_tool(
                ctx=MagicMock(),
                document=_document(),
                output_title="Report blocks",
                feature_types=["TABLES"],
            )

        assert len(calls) == 3
        kwargs = storage.persist_and_respond.call_args.kwargs
        assert list(kwargs["gdf"]["page"]) == [1, 2, 3]
        assert "3 page(s)" in kwargs["summary"]

    @pytest.mark.asyncio
    async def test_multi_page_tiff_is_split_into_frames(self):
        textract, storage = _init_state()
        textract.analyze_document = AsyncMock(
            side_effect=lambda **_: {
                "Blocks": [{"Id": "b", "BlockType": "LINE", "Page": 1}]
            }
        )
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=make_tiff([(20, 20), (20, 20)])),
            ),
        ):
            await analyze_document_tool(
                ctx=MagicMock(),
                document=_document(mime_type="image/tiff"),
                output_title="Scan blocks",
                feature_types=["TABLES"],
            )

        assert textract.analyze_document.await_count == 2
        assert list(storage.persist_and_respond.call_args.kwargs["gdf"]["page"]) == [
            1,
            2,
        ]

    @pytest.mark.asyncio
    async def test_failed_page_fails_the_call_naming_the_page_and_persists_nothing(
        self,
    ):
        textract, storage = _init_state()

        async def analyze(document_bytes, feature_types):
            if document_bytes == pages[1]:
                raise ClientError(
                    {"Error": {"Code": "BadDocumentException", "Message": "bad"}},
                    "AnalyzeDocument",
                )
            return {"Blocks": [{"Id": "ok", "BlockType": "LINE"}]}

        textract.analyze_document = analyze
        pdf = make_pdf([(100, 100), (200, 200)])
        pages = split_pages(pdf, "application/pdf")
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=pdf),
            ),
        ):
            with pytest.raises(McpError, match="Page 2: Invalid request") as raised:
                await analyze_document_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    output_title="Report blocks",
                    feature_types=["TABLES"],
                )

        assert "QUERY_ERROR" in str(raised.value)
        storage.persist_and_respond.assert_not_called()
        storage.empty_result.assert_not_called()

    @pytest.mark.asyncio
    async def test_page_over_the_request_cap_fails_before_any_textract_call(self):
        textract, storage = _init_state()
        pdf = make_pdf([(100, 100), (200, 200)])
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=pdf),
            ),
            patch.object(config, "max_sync_request_bytes", 10),
        ):
            with pytest.raises(McpError, match="Page 1 is .* byte limit"):
                await analyze_document_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    output_title="Report blocks",
                    feature_types=["TABLES"],
                )

        textract.analyze_document.assert_not_called()
        storage.persist_and_respond.assert_not_called()

    @pytest.mark.asyncio
    async def test_block_ceiling_fails_the_call_and_persists_nothing(self):
        textract, storage = _init_state()
        textract.analyze_document = AsyncMock(
            side_effect=lambda **_: {
                "Blocks": [{"Id": f"b{i}", "BlockType": "LINE"} for i in range(5)]
            }
        )
        pdf = make_pdf([(100, 100)] * 3)
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=pdf),
            ),
            patch.object(config, "max_result_blocks", 12),
        ):
            with pytest.raises(McpError, match="more than 12 blocks") as raised:
                await analyze_document_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    output_title="Report blocks",
                    feature_types=["TABLES"],
                )

        assert "QUERY_ERROR" in str(raised.value)
        storage.persist_and_respond.assert_not_called()

    @pytest.mark.asyncio
    async def test_more_pages_than_the_block_ceiling_fails_before_any_call(self):
        textract, _ = _init_state()
        pdf = make_pdf([(100, 100)] * 3)
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=pdf),
            ),
            patch.object(config, "max_result_blocks", 2),
        ):
            with pytest.raises(McpError, match="3 pages"):
                await analyze_document_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    output_title="Report blocks",
                    feature_types=["TABLES"],
                )

        textract.analyze_document.assert_not_called()

    @pytest.mark.asyncio
    async def test_unreadable_document_is_a_query_error(self):
        textract, _ = _init_state()
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=b"not a pdf"),
            ),
        ):
            with pytest.raises(McpError, match="PDF could not be read"):
                await analyze_document_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    output_title="Report blocks",
                    feature_types=["TABLES"],
                )

        textract.analyze_document.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_blocks_returns_empty_result(self):
        textract, storage = _init_state()
        textract.analyze_document = AsyncMock(
            return_value={"DocumentMetadata": {"Pages": 1}, "Blocks": []}
        )
        with (
            _patch_ctx(),
            patch(
                "fangorn.roots.text.documents.tools.analyze_document.read_object_bytes",
                AsyncMock(return_value=_ONE_PAGE_PDF),
            ),
        ):
            await analyze_document_tool(
                ctx=MagicMock(),
                document=_document(),
                output_title="Report blocks",
                feature_types=["TABLES"],
            )

        storage.empty_result.assert_called_once()
        storage.persist_and_respond.assert_not_called()


class TestGetDocumentAnalysisHandler:
    @pytest.mark.asyncio
    async def test_in_progress_returns_status_without_persisting(self):
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            return_value={"JobStatus": "IN_PROGRESS"}
        )
        with _patch_ctx():
            response = await get_document_analysis_tool(
                ctx=MagicMock(),
                document=_document(),
                job_id="job-123",
                output_title="Report blocks",
            )

        payload = json.loads(response[0].text)
        assert payload["status"] == "IN_PROGRESS"
        storage.persist_and_respond.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_job_raises(self):
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            return_value={"JobStatus": "FAILED", "StatusMessage": "bad document"}
        )
        with _patch_ctx():
            with pytest.raises(McpError):
                await get_document_analysis_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    job_id="job-123",
                    output_title="Report blocks",
                )
        storage.persist_and_respond.assert_not_called()

    @pytest.mark.asyncio
    async def test_succeeded_persists_flattened_blocks(self):
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            return_value={
                "JobStatus": "SUCCEEDED",
                "DocumentMetadata": {"Pages": 1},
                "Blocks": [
                    {"Id": "b-1", "BlockType": "PAGE", "Page": 1},
                    {
                        "Id": "b-2",
                        "BlockType": "LINE",
                        "Page": 1,
                        "Text": "Hello",
                        "Confidence": 99.0,
                    },
                ],
            }
        )
        with _patch_ctx():
            await get_document_analysis_tool(
                ctx=MagicMock(),
                document=_document(),
                job_id="job-123",
                output_title="Report blocks",
            )

        kwargs = storage.persist_and_respond.call_args.kwargs
        assert kwargs["workspace_id"] == "ws-test-abc"
        assert kwargs["title"] == "Report blocks"
        assert kwargs["identity_column"] == "block_id"
        gdf = kwargs["gdf"]
        assert list(gdf["block_id"]) == ["b-1", "b-2"]
        assert list(gdf["block_type"]) == ["PAGE", "LINE"]

    @pytest.mark.asyncio
    async def test_succeeded_rows_carry_the_document_id_and_lineage_labels(self):
        """The job's document is on every row, like AnalyzeDocument's output."""
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            return_value={
                "JobStatus": "SUCCEEDED",
                "DocumentMetadata": {"Pages": 1},
                "Blocks": [
                    {"Id": "l-1", "BlockType": "LINE", "Text": "Berth 7"},
                    {
                        "Id": "p-1",
                        "BlockType": "LAYOUT_TEXT",
                        "Relationships": [{"Type": "CHILD", "Ids": ["l-1"]}],
                    },
                ],
            }
        )
        with _patch_ctx():
            await get_document_analysis_tool(
                ctx=MagicMock(),
                document=_document(title="Q3 Inspection Report"),
                job_id="job-123",
                output_title="Report blocks",
            )

        kwargs = storage.persist_and_respond.call_args.kwargs
        gdf = kwargs["gdf"]
        assert set(gdf["document_id"]) == {"doc-1"}
        assert gdf[gdf["block_id"] == "p-1"].iloc[0]["text"] == "Berth 7"
        assert kwargs["transformation"] == "textract_analysis"
        assert "Q3 Inspection Report" in kwargs["description"]

    @pytest.mark.asyncio
    async def test_succeeded_drains_all_result_pages(self):
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            side_effect=[
                {
                    "JobStatus": "SUCCEEDED",
                    "DocumentMetadata": {"Pages": 2},
                    "Blocks": [{"Id": "b-1", "BlockType": "PAGE", "Page": 1}],
                    "NextToken": "tok-1",
                },
                {
                    "JobStatus": "SUCCEEDED",
                    "DocumentMetadata": {"Pages": 2},
                    "Blocks": [{"Id": "b-2", "BlockType": "PAGE", "Page": 2}],
                },
            ]
        )
        with _patch_ctx():
            await get_document_analysis_tool(
                ctx=MagicMock(),
                document=_document(),
                job_id="job-123",
                output_title="Report blocks",
            )

        assert textract.get_document_analysis.await_count == 2
        gdf = storage.persist_and_respond.call_args.kwargs["gdf"]
        assert list(gdf["block_id"]) == ["b-1", "b-2"]

    @pytest.mark.asyncio
    async def test_page_count_comes_from_the_first_response(self):
        """DocumentMetadata is read before the drain loop rebinds `response`.

        Textract is not documented to repeat DocumentMetadata on continuation
        pages. Reading it after the loop rendered "across None page(s)".
        """
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            side_effect=[
                {
                    "JobStatus": "SUCCEEDED",
                    "DocumentMetadata": {"Pages": 7},
                    "Blocks": [{"Id": "b-1", "BlockType": "PAGE", "Page": 1}],
                    "NextToken": "tok-1",
                },
                # No DocumentMetadata on the continuation page.
                {
                    "JobStatus": "SUCCEEDED",
                    "Blocks": [{"Id": "b-2", "BlockType": "PAGE", "Page": 2}],
                },
            ]
        )
        with _patch_ctx():
            await get_document_analysis_tool(
                ctx=MagicMock(),
                document=_document(),
                job_id="job-123",
                output_title="Report blocks",
            )

        summary = storage.persist_and_respond.call_args.kwargs["summary"]
        assert "7 page(s)" in summary
        assert "None page(s)" not in summary

    @pytest.mark.asyncio
    async def test_page_ceiling_raises_and_does_not_persist(self):
        """A result set past the page ceiling fails instead of truncating."""
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            return_value={
                "JobStatus": "SUCCEEDED",
                "DocumentMetadata": {"Pages": 900},
                "Blocks": [{"Id": "b-1", "BlockType": "PAGE", "Page": 1}],
                # Never exhausted — every page offers another token.
                "NextToken": "tok-next",
            }
        )
        with _patch_ctx(), patch.object(config, "max_result_pages", 3):
            with pytest.raises(McpError) as excinfo:
                await get_document_analysis_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    job_id="job-123",
                    output_title="Report blocks",
                )

        assert "drain limits" in str(excinfo.value)
        assert textract.get_document_analysis.await_count == 3
        storage.persist_and_respond.assert_not_called()
        storage.empty_result.assert_not_called()

    @pytest.mark.asyncio
    async def test_block_ceiling_raises_and_does_not_persist(self):
        """Dense pages hit the block ceiling even under the page ceiling.

        Guards the case the page ceiling alone misses: fewer pages than the
        page limit, but enough blocks per page to exhaust pod memory.
        """
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            return_value={
                "JobStatus": "SUCCEEDED",
                "DocumentMetadata": {"Pages": 5},
                "Blocks": [
                    {"Id": f"b-{i}", "BlockType": "WORD", "Page": 1} for i in range(50)
                ],
                "NextToken": "tok-next",
            }
        )
        with (
            _patch_ctx(),
            patch.object(config, "max_result_pages", 1000),
            patch.object(config, "max_result_blocks", 120),
        ):
            with pytest.raises(McpError) as excinfo:
                await get_document_analysis_tool(
                    ctx=MagicMock(),
                    document=_document(),
                    job_id="job-123",
                    output_title="Report blocks",
                )

        assert "drain limits" in str(excinfo.value)
        # Stops as soon as the accumulated blocks cross the ceiling.
        assert textract.get_document_analysis.await_count == 3
        storage.persist_and_respond.assert_not_called()

    @pytest.mark.asyncio
    async def test_partial_success_persists_but_names_the_degradation(self):
        """PARTIAL_SUCCESS is persisted and marked, not silently equated."""
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            return_value={
                "JobStatus": "PARTIAL_SUCCESS",
                "StatusMessage": "page 3 was unreadable",
                "DocumentMetadata": {"Pages": 3},
                "Blocks": [
                    {
                        "Id": "b-1",
                        "BlockType": "LINE",
                        "Page": 1,
                        "Text": "Hello",
                        "Confidence": 99.0,
                    }
                ],
            }
        )
        with _patch_ctx():
            await get_document_analysis_tool(
                ctx=MagicMock(),
                document=_document(),
                job_id="job-123",
                output_title="Report blocks",
            )

        kwargs = storage.persist_and_respond.call_args.kwargs
        # Still persisted — partial blocks are useful.
        assert list(kwargs["gdf"]["block_id"]) == ["b-1"]
        # ...but an analyst and the agent can both see it is incomplete.
        assert "PARTIAL_SUCCESS" in kwargs["description"]
        assert "page 3 was unreadable" in kwargs["description"]
        assert "INCOMPLETE" in kwargs["summary"]
        assert "page 3 was unreadable" in kwargs["summary"]

    @pytest.mark.asyncio
    async def test_succeeded_summary_is_not_marked_incomplete(self):
        """The degraded wording must not leak onto a clean SUCCEEDED job."""
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            return_value={
                "JobStatus": "SUCCEEDED",
                "DocumentMetadata": {"Pages": 1},
                "Blocks": [
                    {
                        "Id": "b-1",
                        "BlockType": "LINE",
                        "Page": 1,
                        "Text": "Hello",
                        "Confidence": 99.0,
                    }
                ],
            }
        )
        with _patch_ctx():
            await get_document_analysis_tool(
                ctx=MagicMock(),
                document=_document(),
                job_id="job-123",
                output_title="Report blocks",
            )

        kwargs = storage.persist_and_respond.call_args.kwargs
        assert "complete" in kwargs["summary"]
        assert "INCOMPLETE" not in kwargs["summary"]
        assert "PARTIAL_SUCCESS" not in kwargs["description"]

    @pytest.mark.asyncio
    async def test_succeeded_with_no_blocks_returns_empty_result(self):
        textract, storage = _init_state()
        textract.get_document_analysis = AsyncMock(
            return_value={"JobStatus": "SUCCEEDED", "Blocks": []}
        )
        with _patch_ctx():
            await get_document_analysis_tool(
                ctx=MagicMock(),
                document=_document(),
                job_id="job-123",
                output_title="Report blocks",
            )

        storage.empty_result.assert_called_once()
        storage.persist_and_respond.assert_not_called()


# ============================================================================
# Textract error -> platform ErrorCode mapping
# ============================================================================


class _RaiseErrorRecorder:
    """Stands in for the tool context, capturing the ErrorCode it is given.

    ``translate_textract_error`` is declared NoReturn and communicates only
    through ``tc.raise_error``, so the mapping can only be observed by
    recording that call. Raising keeps the real control flow — the function
    must not fall through to its generic branch after a matched code.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, ErrorCode]] = []

    def raise_error(self, message: str, error_code: ErrorCode):
        self.calls.append((message, error_code))
        raise _Recorded

    def log_context(self) -> dict:
        return {}


class _Recorded(Exception):
    """Sentinel marking that raise_error was reached."""


def _client_error(code: str) -> ClientError:
    """A botocore-shaped ClientError, as aiobotocore actually raises."""
    return ClientError(
        {"Error": {"Code": code, "Message": f"{code} happened"}},
        "AnalyzeDocument",
    )


class TestTranslateTextractError:
    """The agent acts on these codes, so each branch is pinned.

    RATE_LIMITED tells the agent to retry; CAPABILITY_UNAVAILABLE tells it the
    pod identity lacks Textract and retrying is pointless; QUERY_ERROR tells it
    the input is wrong. A mis-typed code here is a silent behavioural bug.
    """

    @pytest.mark.parametrize(
        ("code", "expected"),
        [
            # Throttling and quota exhaustion — transient, worth a retry.
            ("ThrottlingException", ErrorCode.RATE_LIMITED),
            ("ProvisionedThroughputExceededException", ErrorCode.RATE_LIMITED),
            ("LimitExceededException", ErrorCode.RATE_LIMITED),
            # Bad input — the caller must change the request, not retry it.
            ("InvalidS3ObjectException", ErrorCode.QUERY_ERROR),
            ("UnsupportedDocumentException", ErrorCode.QUERY_ERROR),
            ("DocumentTooLargeException", ErrorCode.QUERY_ERROR),
            ("BadDocumentException", ErrorCode.QUERY_ERROR),
            ("InvalidParameterException", ErrorCode.QUERY_ERROR),
            ("InvalidJobIdException", ErrorCode.QUERY_ERROR),
            # Missing IAM grant — an operator has to fix it.
            ("AccessDeniedException", ErrorCode.CAPABILITY_UNAVAILABLE),
            # Anything Textract adds later falls through as generic.
            ("SomeFutureTextractException", ErrorCode.INVOCATION_ERROR),
        ],
    )
    def test_client_error_codes_map_to_expected_error_code(self, code, expected):
        recorder = _RaiseErrorRecorder()
        with pytest.raises(_Recorded):
            translate_textract_error(recorder, _client_error(code), "AnalyzeDocument")

        assert len(recorder.calls) == 1, "matched branch must not fall through"
        message, error_code = recorder.calls[0]
        assert error_code is expected
        assert code in message

    def test_bare_exception_is_a_generic_invocation_error(self):
        """No .response at all — a transport failure, not an API error."""
        recorder = _RaiseErrorRecorder()
        with pytest.raises(_Recorded):
            translate_textract_error(
                recorder, RuntimeError("connection reset"), "GetDocumentAnalysis"
            )

        message, error_code = recorder.calls[0]
        assert error_code is ErrorCode.INVOCATION_ERROR
        assert "GetDocumentAnalysis" in message
        assert "connection reset" in message

    def test_response_without_an_error_key_is_generic(self):
        """A .response that carries no Error block must not be indexed blindly."""
        recorder = _RaiseErrorRecorder()
        error = RuntimeError("odd shape")
        error.response = {"ResponseMetadata": {"HTTPStatusCode": 500}}

        with pytest.raises(_Recorded):
            translate_textract_error(recorder, error, "AnalyzeDocument")

        assert recorder.calls[0][1] is ErrorCode.INVOCATION_ERROR

    def test_error_block_without_a_code_is_generic(self):
        """Missing Code falls to the generic branch rather than KeyError."""
        recorder = _RaiseErrorRecorder()
        error = RuntimeError("no code")
        error.response = {"Error": {"Message": "something"}}

        with pytest.raises(_Recorded):
            translate_textract_error(recorder, error, "AnalyzeDocument")

        assert recorder.calls[0][1] is ErrorCode.INVOCATION_ERROR
