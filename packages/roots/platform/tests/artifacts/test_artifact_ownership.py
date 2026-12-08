"""Tests that the artifact tools act only on this workspace's own artifacts.

Xylem's dataset GET resolves across every readable workspace with a read
grant, and the tools touch S3 with the pod's credentials, so:

* Get, Update and Delete refuse non-artifact records and records from other
  workspaces before any S3 call,
* DeleteArtifact removes S3 bytes only after Xylem's DELETE (which enforces
  the write grant) succeeds,
* UpdateArtifact overwrites S3 bytes only once Warden confirms the write
  grant, so a read-only caller leaves both the bytes and the record intact.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions import ErrorCode

os.environ.setdefault("ROOTS_ARTIFACTS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_ARTIFACTS_WARDEN_URL", "http://warden:8010")

from fangorn.heartwood.mcp import WorkerContext  # noqa: E402
from fangorn.heartwood.utils.context import RequestContext  # noqa: E402
from fangorn.roots.core.storage import DocumentStorage  # noqa: E402
from fangorn.roots.platform.artifacts import server  # noqa: E402
from fangorn.roots.platform.artifacts.app import app  # noqa: E402
from fangorn.roots.platform.artifacts.services.ownership import is_workspace_artifact  # noqa: E402
from fangorn.roots.platform.artifacts.tools.delete_artifact import delete_artifact_tool  # noqa: E402
from fangorn.roots.platform.artifacts.tools.get_artifact import get_artifact_tool  # noqa: E402
from fangorn.roots.platform.artifacts.tools.update_artifact import update_artifact_tool  # noqa: E402

WS = "ws-caller"

ARTIFACT = {
    "id": "art-1",
    "title": "Report",
    "workspace_id": WS,
    "structure": "unstructured",
    "source": "roots-platform-artifacts",
    "location": f"s3://b/p/{WS}/roots-platform-artifacts/art-1.md",
    "provenance": {"source": "roots-platform-artifacts"},
}

PARQUET_DATASET = {
    "id": "ds-1",
    "title": "Vessels",
    "workspace_id": WS,
    "structure": "structured",
    "source": "roots-platform-analytics",
    "location": f"s3://b/p/{WS}/roots-platform-analytics/ds-1.parquet",
    "provenance": {"source": "roots-platform-analytics"},
}

OTHER_WORKSPACE_ARTIFACT = {
    **ARTIFACT,
    "id": "art-2",
    "workspace_id": "ws-other",
    "location": "s3://b/p/ws-other/roots-platform-artifacts/art-2.md",
}

GEOSPATIAL_DOCUMENT = {
    **ARTIFACT,
    "id": "map-1",
    "source": "roots-geospatial-geoprocessing",
    "location": f"s3://b/p/{WS}/roots-geospatial-geoprocessing/map-1.svg",
    "provenance": {"source": "roots-geospatial-geoprocessing"},
}

# A record the caller registered themselves, claiming the artifacts source but
# pointing at another workspace's bytes.
FORGED_LOCATION = {
    **ARTIFACT,
    "id": "art-3",
    "location": "s3://b/p/ws-other/roots-platform-artifacts/art-2.md",
}

# Written before ``structure`` existed: Xylem reports it as structured.
LEGACY_ARTIFACT = {**ARTIFACT, "id": "art-4", "structure": "structured"}

REFUSED = [
    pytest.param(PARQUET_DATASET, id="parquet-dataset"),
    pytest.param(OTHER_WORKSPACE_ARTIFACT, id="other-workspace"),
    pytest.param(GEOSPATIAL_DOCUMENT, id="other-server-document"),
    pytest.param(FORGED_LOCATION, id="forged-location"),
]


@pytest.fixture
def s3():
    """Patch the S3 client DocumentStorage uses; yield the mock client."""
    body = AsyncMock()
    body.read = AsyncMock(return_value=b"hello")
    client = AsyncMock()
    client.get_object = AsyncMock(return_value={"Body": body})
    cm = AsyncMock()
    cm.__aenter__ = AsyncMock(return_value=client)
    cm.__aexit__ = AsyncMock(return_value=False)
    # Reads sign through heartwood's workspace client; writes and deletes
    # stay on DocumentStorage's platform client. One mock serves both.
    with (
        patch("fangorn.roots.core.storage.document.aws_client", return_value=cm),
        patch(
            "fangorn.heartwood.aws.workspace_credentials.aws_client", return_value=cm
        ),
    ):
        yield client


def _response(status_code: int, body: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body or {}
    if status_code >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            str(status_code), request=MagicMock(), response=MagicMock()
        )
    else:
        resp.raise_for_status.return_value = None
    return resp


def _init_state(
    meta: dict, delete_status: int = 204, can_write: bool = True
) -> MagicMock:
    """Populate app.state with real storage and a fake Xylem; return xylem."""
    app.state.storage = DocumentStorage(
        bucket="b", prefix="p", source_name="roots-platform-artifacts"
    )
    xylem = MagicMock()
    xylem.client.get = AsyncMock(return_value=_response(200, meta))
    xylem.client.delete = AsyncMock(return_value=_response(delete_status))
    app.state.xylem = xylem
    app.state.warden = MagicMock()
    app.state.warden.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=can_write)
    )
    return xylem


def _patch_ctx():
    worker = WorkerContext(
        workspace_id=WS,
        tool_call_id="tc-test",
        execution_id="exec-000",
        request_context=RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id=WS,
            scopes=["read"],
            auth_token="test-jwt-token",
            execution_id="exec-000",
        ),
    )
    return patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker)


class TestIsWorkspaceArtifact:
    def test_accepts_own_artifact(self):
        storage = DocumentStorage(bucket="b", prefix="p")
        assert is_workspace_artifact(ARTIFACT, WS, storage)

    @pytest.mark.parametrize("meta", REFUSED)
    def test_refuses(self, meta):
        storage = DocumentStorage(bucket="b", prefix="p")
        assert not is_workspace_artifact(meta, WS, storage)

    def test_refuses_record_without_provenance(self):
        storage = DocumentStorage(bucket="b", prefix="p")
        meta = {k: v for k, v in ARTIFACT.items() if k != "provenance"}
        assert not is_workspace_artifact(meta, WS, storage)

    def test_accepts_legacy_artifact_reported_as_structured(self):
        storage = DocumentStorage(bucket="b", prefix="p")
        assert is_workspace_artifact(LEGACY_ARTIFACT, WS, storage)

    def test_accepts_own_artifact_without_location(self):
        storage = DocumentStorage(bucket="b", prefix="p")
        assert is_workspace_artifact({**ARTIFACT, "location": None}, WS, storage)


class TestToolsRefuseNonArtifacts:
    @pytest.mark.parametrize("meta", REFUSED)
    @pytest.mark.asyncio
    async def test_get_refused(self, meta, s3):
        _init_state(meta)
        with _patch_ctx(), pytest.raises(McpError) as exc:
            await get_artifact_tool(ctx=MagicMock(), artifact_id=meta["id"])
        assert exc.value.error.data["error_code"] == ErrorCode.PERMISSION_DENIED
        assert s3.method_calls == []

    @pytest.mark.parametrize("meta", REFUSED)
    @pytest.mark.asyncio
    async def test_update_refused(self, meta, s3):
        _init_state(meta)
        with _patch_ctx(), pytest.raises(McpError) as exc:
            await update_artifact_tool(
                ctx=MagicMock(), artifact_id=meta["id"], content="# x", title=None
            )
        assert exc.value.error.data["error_code"] == ErrorCode.PERMISSION_DENIED
        assert s3.method_calls == []
        app.state.warden.check_resource_permission.assert_not_called()

    @pytest.mark.parametrize("meta", REFUSED)
    @pytest.mark.asyncio
    async def test_delete_refused(self, meta, s3):
        xylem = _init_state(meta)
        with _patch_ctx(), pytest.raises(McpError) as exc:
            await delete_artifact_tool(ctx=MagicMock(), artifact_id=meta["id"])
        assert exc.value.error.data["error_code"] == ErrorCode.PERMISSION_DENIED
        xylem.client.delete.assert_not_called()
        s3.delete_object.assert_not_called()


class TestDeleteOrdering:
    @pytest.mark.parametrize("status_code", [403, 404])
    @pytest.mark.asyncio
    async def test_refused_xylem_delete_leaves_bytes(self, status_code, s3):
        """A read-only caller's DeleteArtifact must not reach S3."""
        _init_state(ARTIFACT, delete_status=status_code)
        with _patch_ctx(), pytest.raises(McpError):
            await delete_artifact_tool(ctx=MagicMock(), artifact_id="art-1")
        s3.delete_object.assert_not_called()

    @pytest.mark.asyncio
    async def test_bytes_deleted_after_xylem_delete(self, s3):
        xylem = _init_state(ARTIFACT)
        calls: list[str] = []
        xylem.client.delete.side_effect = lambda *a, **k: (
            calls.append("xylem") or _response(204)
        )
        s3.delete_object.side_effect = lambda **k: calls.append("s3")

        with _patch_ctx():
            await delete_artifact_tool(ctx=MagicMock(), artifact_id="art-1")

        assert calls == ["xylem", "s3"]
        s3.delete_object.assert_called_once_with(
            Bucket="b", Key=f"p/{WS}/roots-platform-artifacts/art-1.md"
        )

    @pytest.mark.asyncio
    async def test_location_less_artifact_deletes_record_only(self, s3):
        xylem = _init_state({**ARTIFACT, "location": None})
        with _patch_ctx():
            await delete_artifact_tool(ctx=MagicMock(), artifact_id="art-1")
        xylem.client.delete.assert_called_once()
        assert s3.method_calls == []


class TestUpdateOrdering:
    @pytest.mark.asyncio
    async def test_read_only_update_leaves_bytes_and_record(self, s3):
        """A caller without write is refused before S3 and returns no output.

        Returning no WorkspaceObject is what keeps the record intact: there is
        nothing for Xylem to register over it.
        """
        _init_state(ARTIFACT, can_write=False)
        with _patch_ctx(), pytest.raises(McpError) as exc:
            await update_artifact_tool(
                ctx=MagicMock(), artifact_id="art-1", content="# x", title=None
            )
        assert exc.value.error.data["error_code"] == ErrorCode.PERMISSION_DENIED
        s3.put_object.assert_not_called()
        call = app.state.warden.check_resource_permission.await_args.kwargs
        assert call == {
            "token": "test-jwt-token",
            "action": "write_output",
            "resource_type": "dataset",
            "resource_id": "art-1",
            "workspace_id": WS,
        }

    @pytest.mark.asyncio
    async def test_grant_check_precedes_overwrite(self, s3):
        _init_state(ARTIFACT)
        calls: list[str] = []
        app.state.warden.check_resource_permission.side_effect = lambda **k: (
            calls.append("warden") or MagicMock(authorized=True)
        )
        s3.put_object.side_effect = lambda **k: calls.append("s3")

        with _patch_ctx():
            await update_artifact_tool(
                ctx=MagicMock(), artifact_id="art-1", content="# x", title=None
            )

        assert calls == ["warden", "s3"]

    @pytest.mark.asyncio
    async def test_no_warden_client_fails_closed(self, s3):
        _init_state(ARTIFACT)
        del app.state.warden
        with _patch_ctx(), pytest.raises(McpError) as exc:
            await update_artifact_tool(
                ctx=MagicMock(), artifact_id="art-1", content="# x", title=None
            )
        assert exc.value.error.data["error_code"] == ErrorCode.PERMISSION_DENIED
        s3.put_object.assert_not_called()


class TestOwnArtifactStillWorks:
    @pytest.mark.asyncio
    async def test_get_reads_own_artifact(self, s3):
        _init_state(ARTIFACT)
        with _patch_ctx():
            result = await get_artifact_tool(ctx=MagicMock(), artifact_id="art-1")
        assert result[1].text == "hello"

    @pytest.mark.asyncio
    async def test_update_writes_own_artifact(self, s3):
        _init_state(ARTIFACT)
        with _patch_ctx():
            await update_artifact_tool(
                ctx=MagicMock(), artifact_id="art-1", content="# new", title=None
            )
        key = s3.put_object.call_args.kwargs["Key"]
        assert key.startswith(f"p/{WS}/roots-platform-artifacts/art-1")


class TestWardenWiring:
    """Without a Warden client every UpdateArtifact fails closed."""

    def test_create_app_hands_its_warden_client_to_the_tool_context(self):
        with (
            patch.object(server, "configure_tracing"),
            patch.object(server, "instrument_http_clients"),
            patch.object(app, "create_platform_app") as create_platform_app,
        ):
            server.create_app()

        passed = create_platform_app.call_args.kwargs["warden_client"]
        assert app.state.warden is passed
