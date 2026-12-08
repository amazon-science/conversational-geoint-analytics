"""SaveArtifact tool — persist an agent-authored document artifact.

YOU (the agent) author the content yourself, grounded in figures you already
computed, and pass the finished bytes as ``content``. This tool validates the
structure and persists it as a DOCUMENT workspace object — it does NOT generate
content.

Lineage (which datasets the artifact drew from) is recorded separately by
entmoot from its code-execution loop — never from a tool parameter — so this
tool takes no ``dataset_ids``.
"""

from __future__ import annotations

import uuid

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.document_validation import normalize_and_validate
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.platform.artifacts.app import app, tool_scope
from fangorn.roots.platform.artifacts.services.mime import resolve_mime_type


@app.tool(
    name="SaveArtifact",
    description=(
        "Persist a document artifact whose content YOU authored — a report or "
        "dashboard (HTML), diagram (SVG), notes (markdown), or source (code). "
        "You write the finished, self-contained content and pass it as `content` "
        "(raw bytes, no markdown code fences); this validates the structure and "
        "stores it as a workspace document. It does NOT generate content. For "
        "HTML, keep it self-contained — inline CSS/JS; charts as inline <svg> or "
        "<canvas>. Ground every figure in values you computed with analytics "
        "tools; never invent numbers."
    ),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=False,
    ),
)
async def save_artifact_tool(
    ctx: Context,
    title: str = Field(description="Descriptive title for the artifact"),
    content: str = Field(
        description="The finished artifact content you authored (raw — no fences)"
    ),
    artifact_type: str = Field(
        default="html",
        description='Content type: "html", "markdown", "code", or "svg"',
    ),
    language: str | None = Field(
        default=None,
        description="Programming language for code artifacts (e.g. python, sql)",
    ),
) -> list:
    """Validate and persist an agent-authored artifact."""
    async with tool_scope(ctx) as tc:
        mime_type = resolve_mime_type(artifact_type)
        cleaned, result = normalize_and_validate(content, artifact_type)
        if not result.ok:
            tc.raise_error(
                "Artifact content is invalid — fix and re-save. "
                + "; ".join(result.errors),
                ErrorCode.VALIDATION_ERROR,
            )
        logger.info(f"SaveArtifact: {title} ({artifact_type}) — {result.summary()}")
        if result.warnings:
            logger.info(f"SaveArtifact validation warnings: {result.warnings}")

        artifact_id = str(uuid.uuid4())
        return await tc.storage.persist_and_respond(
            workspace_id=tc.workspace_id,
            artifact_id=artifact_id,
            title=title,
            content=cleaned,
            description=f"{artifact_type} artifact: {title}",
            summary=f"Saved {artifact_type} artifact '{title}'",
            mime_type=mime_type,
            language=language,
            # Lineage is recorded separately by entmoot from its execution loop,
            # not from a tool parameter — so no parents are passed here.
            parent_ids=None,
        )
