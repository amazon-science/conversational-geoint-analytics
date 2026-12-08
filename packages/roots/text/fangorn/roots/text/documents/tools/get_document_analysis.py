"""GetDocumentAnalysis tool."""

from __future__ import annotations

import json
from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import Annotations, TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import TEXT_EXTRACTION_TRANSFORMATION, WorkspaceObject
from fangorn.roots.text.documents.app import app, tool_scope
from fangorn.roots.text.documents.tools._helpers import (
    persist_blocks,
    translate_textract_error,
)


@app.tool(
    name="GetDocumentAnalysis",
    description=dedent("""
        Retrieve the results of an Amazon Textract document-analysis job
        started with StartDocumentAnalysis. Pass the same document the job
        was started from.

        If the job is still running, this returns a status message — call
        again after a short wait. When the job has succeeded, the extracted
        blocks (pages, lines, words, tables, cells, form key-value pairs)
        are saved as a tabular dataset for SQL analysis.

        Result columns include: block_id, document_id, block_type (PAGE/LINE/
        WORD/TABLE/CELL/KEY_VALUE_SET/LAYOUT_*...), page, text, confidence,
        entity_types, row_index/column_index (table cells), and bbox_*
        page-relative coordinates. Layout paragraphs, tables, and form fields
        carry their assembled, readable text, as AnalyzeDocument's do.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def get_document_analysis_tool(
    ctx: Context,
    job_id: str = Field(
        description="Job identifier returned by StartDocumentAnalysis."
    ),
    document: WorkspaceObject = Field(
        description=(
            "The workspace document the job was started from (the "
            "document_id StartDocumentAnalysis returned). It is recorded on "
            "every row and as the output's lineage parent."
        )
    ),
    output_title: str = Field(description="Title for the output dataset"),
) -> list[TextContent]:
    """Fetch Textract job results and persist them as a dataset."""
    async with tool_scope(ctx) as tc:
        if tc.textract is None:
            tc.raise_error(
                "Text analysis service is unavailable", ErrorCode.SERVICE_UNAVAILABLE
            )

        with logger.contextualize(**tc.log_context()):
            logger.info(f"GetDocumentAnalysis: job_id={job_id}, document={document.id}")

            try:
                response = await tc.textract.get_document_analysis(job_id=job_id)
            except Exception as e:
                translate_textract_error(tc, e, "GetDocumentAnalysis")

            status = response.get("JobStatus")
            if status == "IN_PROGRESS":
                payload = {
                    "job_id": job_id,
                    "status": status,
                    "next_step": (
                        "Analysis is still running. Call GetDocumentAnalysis "
                        "again with the same job_id after a short wait."
                    ),
                }
                return [
                    TextContent(
                        type="text",
                        text=json.dumps(payload),
                        annotations=Annotations(audience=["assistant"]),
                    )
                ]

            if status == "FAILED":
                tc.raise_error(
                    f"Document analysis failed: "
                    f"{response.get('StatusMessage', 'no status message')}",
                    ErrorCode.INVOCATION_ERROR,
                )

            # SUCCEEDED or PARTIAL_SUCCESS: drain every result page.
            #
            # DocumentMetadata is read from the FIRST response and kept.
            # `response` is rebound on every continuation below, and Textract
            # is not documented to repeat DocumentMetadata on continuation
            # pages — reading it after the loop renders "across None page(s)"
            # whenever it doesn't.
            page_count = (response.get("DocumentMetadata") or {}).get("Pages")

            max_pages = tc.config.max_result_pages
            max_blocks = tc.config.max_result_blocks

            blocks = list(response.get("Blocks", []))
            next_token = response.get("NextToken")
            pages_fetched = 1
            try:
                while (
                    next_token
                    and pages_fetched < max_pages
                    and len(blocks) < max_blocks
                ):
                    response = await tc.textract.get_document_analysis(
                        job_id=job_id, next_token=next_token
                    )
                    blocks.extend(response.get("Blocks", []))
                    next_token = response.get("NextToken")
                    pages_fetched += 1
            except Exception as e:
                translate_textract_error(tc, e, "GetDocumentAnalysis")

            # Either ceiling being hit means the result set is truncated. Fail
            # rather than persist a partial extraction that looks complete —
            # the blocks carry no marker of their own.
            if next_token:
                tc.raise_error(
                    f"Result set exceeds this server's drain limits "
                    f"({pages_fetched} pages, {len(blocks)} blocks; limits are "
                    f"{max_pages} pages and {max_blocks} blocks); the document "
                    f"is too large to persist in one call. Raise "
                    f"ROOTS_TEXT_ANALYSIS_MAX_RESULT_PAGES / "
                    f"ROOTS_TEXT_ANALYSIS_MAX_RESULT_BLOCKS — and the pod's "
                    f"memory limit with them — if this document must be "
                    f"processed whole.",
                    ErrorCode.INVOCATION_ERROR,
                )

            # PARTIAL_SUCCESS: Textract extracted what it could and gave up on
            # the rest. Persist it — partial blocks are still useful — but name
            # the degradation so it survives into the dataset description and
            # the agent's answer.
            degraded_note = ""
            if status == "PARTIAL_SUCCESS":
                degraded_note = (
                    f"PARTIAL_SUCCESS: Textract could not extract the whole "
                    f"document, so these blocks are incomplete. Textract "
                    f"reported: "
                    f"{response.get('StatusMessage') or 'no status message'}."
                )
                logger.warning(
                    f"GetDocumentAnalysis job {job_id} returned PARTIAL_SUCCESS: "
                    f"{response.get('StatusMessage') or 'no status message'}"
                )

            return await persist_blocks(
                tc,
                ctx,
                blocks,
                page_count=page_count,
                output_title=output_title,
                description=f"Textract document analysis: {document.title}",
                transformation=TEXT_EXTRACTION_TRANSFORMATION,
                document_id=document.id,
                empty_summary=(f"Document analysis job {job_id} returned no blocks."),
                degraded_note=degraded_note,
            )
