"""Tests for the GetArtifact and UpdateArtifact MCP handlers.

Covers two behaviours:

* a Xylem 404 is a clean ``DATASET_NOT_FOUND`` tool error, not an
  ``INVOCATION_ERROR`` wrapping ``AttributeError: NOT_FOUND``,
* an artifact whose metadata has no ``document.mime_type`` is rendered and
  re-saved with the same MIME type.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions import ErrorCode

os.environ.setdefault("ROOTS_ARTIFACTS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_ARTIFACTS_WARDEN_URL", "http://warden:8010")

from fangorn.heartwood.mcp import WorkerContext  # noqa: E402
from fangorn.heartwood.utils.context import RequestContext  # noqa: E402
from fangorn.roots.core.storage import DocumentStorage  # noqa: E402
from fangorn.roots.platform.artifacts.app import app  # noqa: E402
from fangorn.roots.platform.artifacts.services.mime import DEFAULT_ARTIFACT_MIME_TYPE  # noqa: E402
from fangorn.roots.platform.artifacts.tools.get_artifact import get_artifact_tool  # noqa: E402
from fangorn.roots.platform.artifacts.tools.update_artifact import update_artifact_tool  # noqa: E402


def _response(status_code: int, body: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body or {}
    resp.raise_for_status.return_value = None
    return resp


def _init_state(resp: MagicMock) -> DocumentStorage:
    """Populate app.state for the artifacts tool scope; return storage."""
    storage = DocumentStorage(
        bucket="b", prefix="p", source_name="roots-platform-artifacts"
    )
    storage.persist_and_respond = AsyncMock(return_value=[MagicMock()])
    storage.read_content = AsyncMock(return_value="hello")
    app.state.storage = storage
    xylem = MagicMock()
    xylem.client.get = AsyncMock(return_value=resp)
    app.state.xylem = xylem
    app.state.warden = MagicMock()
    app.state.warden.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=True)
    )
    return storage


def _patch_ctx():
    worker = WorkerContext(
        workspace_id="ws-test-abc",
        tool_call_id="tc-test",
        execution_id="exec-000",
        request_context=RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="ws-test-abc",
            scopes=["read", "write", "execute"],
            auth_token="test-jwt-token",
            execution_id="exec-000",
        ),
    )
    return patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker)


class TestArtifactNotFound:
    @pytest.mark.asyncio
    async def test_get_404_is_dataset_not_found(self):
        _init_state(_response(404))
        with _patch_ctx(), pytest.raises(McpError) as exc:
            await get_artifact_tool(ctx=MagicMock(), artifact_id="missing")
        assert exc.value.error.data["error_code"] == ErrorCode.DATASET_NOT_FOUND
        assert "not found" in exc.value.error.message

    @pytest.mark.asyncio
    async def test_update_404_is_dataset_not_found(self):
        storage = _init_state(_response(404))
        with _patch_ctx(), pytest.raises(McpError) as exc:
            await update_artifact_tool(
                ctx=MagicMock(), artifact_id="missing", content="x", title=None
            )
        assert exc.value.error.data["error_code"] == ErrorCode.DATASET_NOT_FOUND
        storage.persist_and_respond.assert_not_called()


class TestArtifactDefaultMimeType:
    @pytest.mark.parametrize("document", [{}, None])
    @pytest.mark.asyncio
    async def test_get_and_update_agree_on_default(self, document):
        meta = {
            "title": "T",
            "workspace_id": "ws-test-abc",
            "structure": "unstructured",
            "location": "s3://b/p/ws-test-abc/roots-platform-artifacts/a1.txt",
            "provenance": {"source": "roots-platform-artifacts"},
            "document": document,
        }

        _init_state(_response(200, meta))
        with _patch_ctx():
            result = await get_artifact_tool(ctx=MagicMock(), artifact_id="a1")
        rendered_mime = result[1].annotations.mime_type

        storage = _init_state(_response(200, meta))
        with _patch_ctx():
            await update_artifact_tool(
                ctx=MagicMock(), artifact_id="a1", content="new", title=None
            )
        saved_mime = storage.persist_and_respond.call_args.kwargs["mime_type"]

        assert rendered_mime == saved_mime == DEFAULT_ARTIFACT_MIME_TYPE
