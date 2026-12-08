"""ScoreDataset only loads models the caller's workspace registered.

Loading a model unpickles it inside the mlops pod, so the URI must be
proven workspace-owned before anything is downloaded. These tests drive the
handler with a mocked context and assert the loader, MLflow and S3 are never
touched for a URI outside the caller's workspace.
"""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.mcp import raise_tool_error
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.mlops.training.services.artifact_probe import ArtifactProbe

# Config reads env at import time (matches test_save_dataset.py).
os.environ.setdefault("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_MLOPS_WARDEN_URL", "http://localhost:8010")

WORKSPACE_ID = "ws-1"
OWN_MODEL = f"models:/{WORKSPACE_ID}__classify/3"
OWN_ARTIFACT = "s3://test-bucket/mlflow/7/models/m-1/artifacts"


def _tc() -> tuple[AsyncMock, MagicMock]:
    """A mock tool context and a patched tool_scope yielding it."""
    mock_tc = AsyncMock()
    mock_tc.workspace_id = WORKSPACE_ID
    mock_tc.raise_error = MagicMock(side_effect=raise_tool_error)
    mock_tc.model_loader = AsyncMock()
    mock_tc.mlflow = AsyncMock()
    mock_tc.mlflow.get_model_version_download_uri.return_value = OWN_ARTIFACT
    mock_tc.mlflow.get_model_version.return_value = None
    mock_tc.s3_session = MagicMock()
    scope = MagicMock()
    scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
    scope.return_value.__aexit__ = AsyncMock(return_value=False)
    return mock_tc, scope


async def _score(scope: MagicMock, model_uri: str) -> None:
    from fangorn.roots.mlops.training.tools.score_dataset import score_dataset

    with (
        patch("fangorn.roots.mlops.training.tools.score_dataset.tool_scope", scope),
        patch(
            "fangorn.roots.mlops.training.tools.score_dataset.read_client_ctx",
            return_value={"tool_call": {"tool_call_id": "call-1"}},
        ),
    ):
        await score_dataset(
            MagicMock(),
            dataset=WorkspaceObject(
                id="d-1",
                workspace_id=WORKSPACE_ID,
                title="d",
                structure=DataStructure.STRUCTURED,
                mime_type="application/vnd.apache.parquet",
                location="s3://test-bucket/xylem/ws-1/d-1.parquet",
                table_name="d",
            ),
            model_uri=model_uri,
            input_schema={"properties": {"x": {"type": "number"}}},
            framework="sklearn",
            output_column="prediction",
            where_clause=None,
            result_name=None,
        )


def _error_code(exc: McpError) -> str:
    return json.loads(exc.error.message)["error_code"]


class TestModelUriScope:
    @pytest.mark.asyncio
    async def test_other_workspace_model_rejected_before_download(self):
        mock_tc, scope = _tc()
        with pytest.raises(McpError) as exc:
            await _score(scope, "models:/ws-2__classify/1")
        assert _error_code(exc.value) == ErrorCode.WORKSPACE_ACCESS_DENIED.value
        mock_tc.model_loader.load.assert_not_called()
        mock_tc.mlflow.get_model_version_download_uri.assert_not_called()
        mock_tc.mlflow.get_latest_versions.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "model_uri",
        [
            # Another workspace's MLflow artifact, addressed directly.
            "s3://test-bucket/mlflow/9/models/m-2/artifacts",
            # A crafted file in the caller's own dataset prefix.
            "s3://test-bucket/xylem/ws-1/roots-platform-analytics/evil",
            "file:///tmp/model",
        ],
    )
    async def test_raw_uri_rejected_before_download(self, model_uri):
        mock_tc, scope = _tc()
        with pytest.raises(McpError) as exc:
            await _score(scope, model_uri)
        assert _error_code(exc.value) == ErrorCode.INVOCATION_ERROR.value
        mock_tc.model_loader.load.assert_not_called()
        mock_tc.mlflow.get_model_version_download_uri.assert_not_called()

    @pytest.mark.asyncio
    async def test_own_model_loads_from_registry_artifact(self):
        mock_tc, scope = _tc()
        mock_tc.model_loader.load.side_effect = RuntimeError("stop here")
        probe = AsyncMock(
            return_value=ArtifactProbe(
                uri=OWN_ARTIFACT, found=True, conclusive=True, detail="ok"
            )
        )
        with (
            patch(
                "fangorn.roots.mlops.training.services.model_resolver.probe_model_artifact",
                probe,
            ),
            pytest.raises(McpError),
        ):
            await _score(scope, OWN_MODEL)
        mock_tc.mlflow.get_model_version_download_uri.assert_awaited_once_with(
            f"{WORKSPACE_ID}__classify", "3"
        )
        mock_tc.model_loader.load.assert_awaited_once_with(OWN_ARTIFACT, "sklearn")
