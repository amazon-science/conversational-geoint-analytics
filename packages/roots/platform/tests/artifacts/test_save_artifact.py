"""Tests for the SaveArtifact MCP handler.

This is the thin no-LLM handler that replaced the removed generation tool.
Content is validated inline on save — there is no separate validation verb — so
these pin the handler branching Gandalf flagged as uncovered:

* invalid content → ``VALIDATION_ERROR`` (never persists) — the save is the
  validation gate: malformed HTML/SVG and XXE DOCTYPEs are rejected here,
* valid content → ``persist_and_respond`` with the fence-stripped bytes and
  ``parent_ids=None`` — the deliberate "lineage is never a tool parameter"
  contract (a regression that passed a ``dataset_ids`` list would silently
  reopen the model-supplied-lineage hole this design closes),
* warnings are logged but do NOT block the save.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.shared.exceptions import McpError

os.environ.setdefault("ROOTS_ARTIFACTS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_ARTIFACTS_WARDEN_URL", "http://warden:8010")

from fangorn.heartwood.mcp import WorkerContext  # noqa: E402
from fangorn.heartwood.utils.context import RequestContext  # noqa: E402
from fangorn.roots.platform.artifacts.app import app  # noqa: E402
from fangorn.roots.platform.artifacts.tools.save_artifact import save_artifact_tool  # noqa: E402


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


def _init_state() -> AsyncMock:
    """Populate app.state the artifacts tool-scope builder reads; return storage."""
    storage = AsyncMock()
    # persist_and_respond returns the MCP response list; content is what matters.
    storage.persist_and_respond = AsyncMock(return_value=[MagicMock()])
    app.state.storage = storage
    app.state.xylem = AsyncMock()
    return storage


def _patch_ctx():
    # The artifacts tool_scope resolves identity via get_worker_context (gateway
    # tool_call_meta path). Patch that one seam to a ready WorkerContext so the
    # handler runs without a live gateway/auth round-trip.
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


class TestSaveArtifactHandler:
    @pytest.mark.asyncio
    async def test_valid_html_persists_fence_stripped_with_no_parents(self):
        storage = _init_state()
        with _patch_ctx():
            await save_artifact_tool(
                ctx=MagicMock(),
                title="Quake Report",
                # Wrapped in an enclosing fence the save must strip before persist.
                content="```html\n<html><body><h1>Hi</h1></body></html>\n```",
                artifact_type="html",
            )
        kwargs = storage.persist_and_respond.call_args.kwargs
        # The persisted bytes are the fence-stripped content, not the raw wrapper.
        assert kwargs["content"] == "<html><body><h1>Hi</h1></body></html>"
        assert kwargs["title"] == "Quake Report"
        assert kwargs["workspace_id"] == "ws-test-abc"
        # THE contract: lineage is never a tool parameter.
        assert kwargs["parent_ids"] is None

    @pytest.mark.asyncio
    async def test_invalid_content_raises_and_never_persists(self):
        storage = _init_state()
        with _patch_ctx():
            with pytest.raises(McpError):
                await save_artifact_tool(
                    ctx=MagicMock(),
                    title="Broken",
                    content="   ",  # empty → blocking validation error
                    artifact_type="html",
                )
        storage.persist_and_respond.assert_not_called()

    @pytest.mark.asyncio
    async def test_malformed_svg_raises(self):
        storage = _init_state()
        with _patch_ctx():
            with pytest.raises(McpError):
                await save_artifact_tool(
                    ctx=MagicMock(),
                    title="Bad SVG",
                    content="<svg><rect></svg>",  # mismatched/unclosed → error
                    artifact_type="svg",
                )
        storage.persist_and_respond.assert_not_called()

    @pytest.mark.asyncio
    async def test_svg_doctype_rejected(self):
        storage = _init_state()
        with _patch_ctx():
            with pytest.raises(McpError):
                await save_artifact_tool(
                    ctx=MagicMock(),
                    title="XXE",
                    content='<!DOCTYPE svg [<!ENTITY x "boom">]><svg/>',
                    artifact_type="svg",
                )
        storage.persist_and_respond.assert_not_called()

    @pytest.mark.asyncio
    async def test_warnings_do_not_block_the_save(self):
        storage = _init_state()
        with _patch_ctx():
            await save_artifact_tool(
                ctx=MagicMock(),
                title="Recoverable",
                # Unclosed tag → a warning, not a blocking error; still saves.
                content="<html><body><div><p>oops",
                artifact_type="html",
            )
        storage.persist_and_respond.assert_called_once()
        assert storage.persist_and_respond.call_args.kwargs["parent_ids"] is None

    @pytest.mark.asyncio
    async def test_code_artifact_forwards_language(self):
        storage = _init_state()
        with _patch_ctx():
            await save_artifact_tool(
                ctx=MagicMock(),
                title="Snippet",
                content="def f():\n    return 1",
                artifact_type="code",
                language="python",
            )
        assert storage.persist_and_respond.call_args.kwargs["language"] == "python"

    @pytest.mark.asyncio
    async def test_fenced_content_is_normalized_before_persist(self):
        """Fenced input saves the stripped bytes — the save both strips the
        enclosing fence and validates in one pass (no separate pre-flight)."""
        storage = _init_state()
        with _patch_ctx():
            await save_artifact_tool(
                ctx=MagicMock(),
                title="Fenced",
                content="```html\n<html><body><h1>Hi</h1></body></html>\n```",
                artifact_type="html",
            )
        kwargs = storage.persist_and_respond.call_args.kwargs
        assert kwargs["content"] == "<html><body><h1>Hi</h1></body></html>"
