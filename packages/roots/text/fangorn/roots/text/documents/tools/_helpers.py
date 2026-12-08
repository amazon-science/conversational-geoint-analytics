"""Shared helpers for text-analysis tool handlers."""

from __future__ import annotations

import asyncio
from typing import NoReturn

import geopandas as gpd
import pandas as pd
from mcp.server.fastmcp import Context
from mcp.types import TextContent

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.core import parse_s3_uri
from fangorn.roots.text.documents.clients import blocks_to_records
from fangorn.roots.text.documents.context import TextAnalysisToolContext
from fangorn.roots.text.documents.models import BLOCK_IDENTITY_COLUMN
from fangorn.roots.text.documents.services import SUPPORTED_MIME_TYPES

VALID_FEATURE_TYPES = frozenset({"TABLES", "FORMS", "LAYOUT", "SIGNATURES"})


def normalize_feature_types(
    tc: TextAnalysisToolContext, feature_types: list[str]
) -> list[str]:
    """Uppercase and validate the requested Textract feature types."""
    features = [f.upper() for f in feature_types]
    invalid = sorted(set(features) - VALID_FEATURE_TYPES)
    if invalid:
        tc.raise_error(
            f"Invalid feature_types {invalid}; "
            f"valid values: {sorted(VALID_FEATURE_TYPES)}",
            ErrorCode.QUERY_ERROR,
        )
    return features


def validated_document_s3(
    tc: TextAnalysisToolContext, document: WorkspaceObject
) -> tuple[str, str]:
    """Check the document is a Textract-readable S3 object; return (bucket, key)."""
    if document.mime_type not in SUPPORTED_MIME_TYPES:
        tc.raise_error(
            f"Unsupported document type '{document.mime_type}'; "
            f"Textract accepts: {sorted(SUPPORTED_MIME_TYPES)}",
            ErrorCode.QUERY_ERROR,
        )

    try:
        return parse_s3_uri(document.location)
    except ValueError as e:
        tc.raise_error(
            f"Document location is not a valid S3 URI: {e}",
            ErrorCode.QUERY_ERROR,
        )


async def persist_blocks(
    tc: TextAnalysisToolContext,
    ctx: Context,
    blocks: list[dict],
    *,
    page_count: int | None,
    output_title: str,
    description: str,
    empty_summary: str,
    degraded_note: str = "",
    transformation: str | None = None,
    document_id: str | None = None,
) -> list[TextContent]:
    """Flatten Textract blocks and persist them as a tabular dataset.

    The one persist path shared by the synchronous (AnalyzeDocument) and
    asynchronous (GetDocumentAnalysis) result handlers, so the flattened
    schema and identity declaration cannot drift between them.

    ``degraded_note`` names an incomplete extraction (Textract's
    PARTIAL_SUCCESS). It is appended to both the dataset description and the
    summary the agent reads, because the flattened rows carry no marker of
    their own — without it a partially-extracted document is indistinguishable
    from a complete one to both the analyst querying the dataset and the agent
    reporting on it.

    ``transformation`` names how the input document became these blocks. Xylem
    infers the lineage parent itself from the call's ``document`` argument.

    ``document_id`` is the source workspace document, written on every row. It
    is ``None`` only when the caller has none to name.
    """
    if degraded_note:
        description = f"{description} — {degraded_note}"

    if not blocks:
        return tc.storage.empty_result(
            workspace_id=tc.workspace_id,
            tool_call_id=tc.tool_call_id,
            title=output_title,
            description=description,
            summary=(
                f"{empty_summary} {degraded_note}" if degraded_note else empty_summary
            ),
        )

    def _flatten() -> tuple[gpd.GeoDataFrame, int, int, int]:
        """Flatten, build the frame, and count — all CPU, no await points."""
        records = blocks_to_records(blocks, document_id=document_id)
        # Non-spatial tabular output — a plain frame wrapped for the storage
        # seam; bbox_* columns are page-relative ratios, not geographic
        # coordinates, so no geometry column and no CRS. model_dump() is the
        # only place the records become dicts again, at the frame boundary.
        frame = gpd.GeoDataFrame(
            pd.DataFrame.from_records([record.model_dump() for record in records])
        )
        lines = sum(1 for r in records if r.block_type == "LINE")
        tables = sum(1 for r in records if r.block_type == "TABLE")
        return frame, len(records), lines, tables

    # Offloaded to a worker thread: a pure-Python pass over up to
    # max_result_blocks dicts (200k by default) plus a pandas build has no
    # await point, so inline it would stall every other in-flight MCP session
    # on this single-process pod — including the /mcp health endpoint. Same
    # shape as asyncio.to_thread(_build_table) in spatial_analytics/tools/
    # trajectory.py and the parquet read in analytics/tools/save_dataset.py.
    gdf, record_count, line_count, table_count = await asyncio.to_thread(_flatten)

    try:
        return await tc.storage.persist_and_respond(
            ctx=ctx,
            gdf=gdf,
            workspace_id=tc.workspace_id,
            tool_call_id=tc.tool_call_id,
            title=output_title,
            description=description,
            summary=(
                f"Document analysis {'INCOMPLETE' if degraded_note else 'complete'}: "
                f"{record_count} blocks across "
                f"{page_count} page(s) — {line_count} lines, "
                f"{table_count} tables. Saved as '{output_title}'."
                + (f" {degraded_note}" if degraded_note else "")
            ),
            # Named on the model, not spelled here — see
            # models/blocks.py. The per-block id is unique per row by the
            # upstream contract.
            identity_column=BLOCK_IDENTITY_COLUMN,
            transformation=transformation,
        )
    except Exception as e:
        logger.exception(f"Failed to persist results: {e}")
        tc.raise_error(
            f"Failed to persist results - {e}",
            ErrorCode.INVOCATION_ERROR,
        )


def translate_textract_error(
    tc: TextAnalysisToolContext, e: Exception, operation: str, *, where: str = ""
) -> NoReturn:
    """Map a Textract API error onto the platform ErrorCode taxonomy.

    ``where`` locates the failure inside a multi-call operation (for example
    ``"Page 7: "``) and prefixes the message the agent reads.
    """
    if hasattr(e, "response") and "Error" in getattr(e, "response", {}):
        error_code = e.response["Error"].get("Code", "")
        if error_code in (
            "ThrottlingException",
            "ProvisionedThroughputExceededException",
            "LimitExceededException",
        ):
            tc.raise_error(f"{where}Rate limited: {e}", ErrorCode.RATE_LIMITED)
        elif error_code in (
            "InvalidS3ObjectException",
            "UnsupportedDocumentException",
            "DocumentTooLargeException",
            "BadDocumentException",
            "InvalidParameterException",
            "InvalidJobIdException",
        ):
            tc.raise_error(f"{where}Invalid request: {e}", ErrorCode.QUERY_ERROR)
        elif error_code == "AccessDeniedException":
            tc.raise_error(
                f"{where}Textract access denied: {e}",
                ErrorCode.CAPABILITY_UNAVAILABLE,
            )
        else:
            tc.raise_error(f"{where}Textract error: {e}", ErrorCode.INVOCATION_ERROR)

    logger.exception(f"{operation} failed: {e}")
    tc.raise_error(f"{where}{operation} failed: {e}", ErrorCode.INVOCATION_ERROR)
