"""StartDocumentAnalysis tool."""

from __future__ import annotations

import json
from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import Annotations, TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.text.documents.app import app, tool_scope
from fangorn.roots.text.documents.tools._helpers import (
    normalize_feature_types,
    translate_textract_error,
    validated_document_s3,
)


@app.tool(
    name="StartDocumentAnalysis",
    description=dedent("""
        Start an asynchronous Amazon Textract analysis of a document.

        Use this tool to extract text, tables, and form key-value pairs
        from a document (PDF, TIFF, PNG, or JPEG) already in the workspace.
        Analysis runs asynchronously: this tool returns a job_id
        immediately, and the results are retrieved with GetDocumentAnalysis.
        Prefer AnalyzeDocument: it handles multi-page PDF and TIFF documents
        and returns the same results in one synchronous call. Use this tool
        only for a document over the server's source-document limit (25 MiB
        by default), or when extracting hundreds of documents in one task.

        Common uses:
        - Extract tables from a document too large for AnalyzeDocument
        - Pull form fields (key/value pairs) out of many PDFs in one task

        Returns a job_id. Call GetDocumentAnalysis with that job_id and the
        same document to check progress and retrieve the results.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=False,
    ),
)
async def start_document_analysis_tool(
    ctx: Context,
    document: WorkspaceObject = Field(
        description="Workspace document to analyze (PDF, TIFF, PNG, or JPEG BLOB)."
    ),
    feature_types: list[str] = Field(
        default=["TABLES", "FORMS", "LAYOUT"],
        description=(
            "Textract features to extract: TABLES, FORMS, LAYOUT, SIGNATURES. "
            "LAYOUT yields the paragraph-level chunks and is on by default; "
            "it is billed per page. Plain text (LINE/WORD blocks) is always included."
        ),
    ),
) -> list[TextContent]:
    """Start an asynchronous Textract document-analysis job."""
    async with tool_scope(ctx) as tc:
        if tc.textract is None:
            tc.raise_error(
                "Text analysis service is unavailable", ErrorCode.SERVICE_UNAVAILABLE
            )

        with logger.contextualize(**tc.log_context()):
            features = normalize_feature_types(tc, feature_types)
            s3_bucket, s3_key = validated_document_s3(tc, document)

            logger.info(
                f"StartDocumentAnalysis: document={document.id}, features={features}"
            )

            try:
                response = await tc.textract.start_document_analysis(
                    s3_bucket=s3_bucket,
                    s3_key=s3_key,
                    feature_types=features,
                )
            except Exception as e:
                translate_textract_error(tc, e, "StartDocumentAnalysis")

            job_id = response["JobId"]
            payload = {
                "job_id": job_id,
                "status": "IN_PROGRESS",
                "document_id": document.id,
                "feature_types": features,
                "next_step": (
                    "Call GetDocumentAnalysis with this job_id and this "
                    "document to check progress and retrieve results. Analysis of a large "
                    "document can take tens of seconds."
                ),
            }
            return [
                TextContent(
                    type="text",
                    text=json.dumps(payload),
                    annotations=Annotations(audience=["assistant"]),
                )
            ]
