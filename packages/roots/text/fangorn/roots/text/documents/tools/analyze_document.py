"""AnalyzeDocument tool."""

from __future__ import annotations

import asyncio
from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode, ScopedStorageUnavailableError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import TEXT_EXTRACTION_TRANSFORMATION, WorkspaceObject
from fangorn.roots.text.documents.app import app, tool_scope
from fangorn.roots.text.documents.clients import (
    ObjectTooLargeError,
    read_object_bytes,
)
from fangorn.roots.text.documents.services import (
    DocumentLimitError,
    DocumentSplitError,
    PageAnalysisError,
    analyze_pages,
    check_page_limits,
    split_pages,
)
from fangorn.roots.text.documents.tools._helpers import (
    normalize_feature_types,
    persist_blocks,
    translate_textract_error,
    validated_document_s3,
)

# The byte caps, the read granularity, and the concurrency/retry knobs all live
# on TextAnalysisWorkerConfig, so an operator can tune them for a memory-tight
# pod or a small Textract quota without a code change and an image rebuild.
# The source cap is enforced while streaming the object out of S3, so an
# oversized document fails before the full payload is buffered.


@app.tool(
    name="AnalyzeDocument",
    description=dedent("""
        Analyze a document with Amazon Textract synchronously.

        Use this tool to extract text, tables, and form key-value pairs from
        a document (PDF, TIFF, PNG, or JPEG) already in the workspace.
        Multi-page PDF and TIFF documents are split into pages and analysed
        one page at a time; results are returned immediately, with no job
        polling. The whole call fails, naming the page, if any page fails.
        This is the default route; use StartDocumentAnalysis /
        GetDocumentAnalysis only for a document over the server's
        source-document limit (25 MiB by default), or hundreds of documents
        in one task.

        The extracted blocks (pages, lines, words, tables, cells, form
        key-value pairs, layout paragraphs) are saved as a tabular dataset
        for SQL analysis: block_id, document_id, block_type, page, text,
        confidence, entity_types, row_index/column_index, and bbox_*
        page-relative coordinates. `page` is the page number in the
        original document. Layout paragraphs (LAYOUT_*), tables, and
        form fields carry their assembled, readable text, and each has one
        bounding box, so filter on block_type LIKE 'LAYOUT_%' to search or
        cite whole paragraphs rather than single lines.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def analyze_document_tool(
    ctx: Context,
    document: WorkspaceObject = Field(
        description=("Workspace document to analyze (PDF, TIFF, PNG, or JPEG BLOB).")
    ),
    output_title: str = Field(description="Title for the output dataset"),
    feature_types: list[str] = Field(
        default=["TABLES", "FORMS", "LAYOUT"],
        description=(
            "Textract features to extract: TABLES, FORMS, LAYOUT, SIGNATURES. "
            "LAYOUT yields the paragraph-level chunks and is on by default; "
            "it is billed per page. Plain text (LINE/WORD blocks) is always "
            "included."
        ),
    ),
) -> list[TextContent]:
    """Analyze a document synchronously and persist the blocks."""
    async with tool_scope(ctx) as tc:
        if tc.textract is None:
            tc.raise_error(
                "Text analysis service is unavailable", ErrorCode.SERVICE_UNAVAILABLE
            )

        with logger.contextualize(**tc.log_context()):
            features = normalize_feature_types(tc, feature_types)
            s3_bucket, s3_key = validated_document_s3(tc, document)

            logger.info(f"AnalyzeDocument: document={document.id}, features={features}")

            try:
                max_document_bytes = tc.config.max_source_document_bytes
                document_bytes = await read_object_bytes(
                    tc.config.aws_region,
                    s3_bucket,
                    s3_key,
                    workspace_id=tc.workspace_id,
                    max_bytes=max_document_bytes,
                    chunk_bytes=tc.config.read_chunk_bytes,
                )
            except ObjectTooLargeError as e:
                # Reports the configured ceiling, not a hardcoded number — an
                # operator who changed it would otherwise be told a number that
                # is not the one being enforced.
                tc.raise_error(
                    f"Document exceeds the {max_document_bytes} byte "
                    f"source document limit ({e}); use StartDocumentAnalysis / "
                    f"GetDocumentAnalysis for a document this large.",
                    ErrorCode.QUERY_ERROR,
                )
            except ScopedStorageUnavailableError:
                raise
            except Exception as e:
                logger.exception(f"Failed to read document from S3: {e}")
                tc.raise_error(
                    f"Failed to read document from S3: {e}",
                    ErrorCode.INVOCATION_ERROR,
                )

            # Off the event loop: splitting is pure CPU over the whole document
            # and would stall every other session on this single-process pod.
            try:
                pages = await asyncio.to_thread(
                    split_pages, document_bytes, document.mime_type
                )
            except DocumentSplitError as e:
                tc.raise_error(str(e), ErrorCode.QUERY_ERROR)
            del document_bytes

            max_blocks = tc.config.max_result_blocks
            try:
                check_page_limits(
                    pages,
                    max_page_bytes=tc.config.max_sync_request_bytes,
                    max_blocks=max_blocks,
                )
            except DocumentLimitError as e:
                tc.raise_error(str(e), ErrorCode.QUERY_ERROR)

            logger.info(f"AnalyzeDocument: {len(pages)} page(s)")

            try:
                blocks = await analyze_pages(
                    tc.textract,
                    pages,
                    features,
                    concurrency=tc.config.analyze_concurrency,
                    max_blocks=max_blocks,
                )
            except DocumentLimitError as e:
                tc.raise_error(str(e), ErrorCode.QUERY_ERROR)
            except PageAnalysisError as e:
                translate_textract_error(
                    tc, e.cause, "AnalyzeDocument", where=f"Page {e.page}: "
                )

            return await persist_blocks(
                tc,
                ctx,
                blocks,
                page_count=len(pages),
                output_title=output_title,
                description=f"Textract document analysis: {document.title}",
                transformation=TEXT_EXTRACTION_TRANSFORMATION,
                document_id=document.id,
                empty_summary=(
                    f"Document analysis of '{document.title}' returned no blocks."
                ),
            )
