"""Tests for the GetEndpoint tool: which pod states it reads, and when."""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.mcp import raise_tool_error
from fangorn.roots.mlops.kserve.models.inference import (
    ContainerDiagnostic,
    InferenceEndpoint,
    PodDiagnostic,
)

ENDPOINT = "mlops-serve-vessel"

# What the server's config needs to import, set only for the import: the config
# tests in this package check that it refuses to load without them.
_SERVER_ENV = {
    "ROOTS_KSERVE_S3_BUCKET": "test-bucket",
    "ROOTS_KSERVE_WARDEN_URL": "http://localhost:8010",
}


def _tc(status: str, workspace_id: str = "ws-1") -> MagicMock:
    tc = MagicMock()
    tc.workspace_id = "ws-1"
    tc.kserve.get_endpoint = AsyncMock(
        return_value=InferenceEndpoint(
            name=ENDPOINT,
            model_name="vessel",
            status=status,
            url="http://vessel.svc",
            workspace_id=workspace_id,
        )
    )
    tc.kserve.collect_pod_diagnostics = AsyncMock(
        return_value=[
            PodDiagnostic(
                name=f"{ENDPOINT}-predictor-a",
                phase="Running",
                containers=[
                    ContainerDiagnostic(
                        name="kserve-container",
                        ready=True,
                        image="fangorn-predictor:dev",
                        image_id="sha256:9a",
                    )
                ],
            )
        ]
    )
    tc.raise_error = MagicMock(side_effect=raise_tool_error)
    tc.text_response = lambda text: [MagicMock(text=text)]
    return tc


async def _call(tc: MagicMock) -> dict:
    with patch.dict(os.environ, _SERVER_ENV):
        from fangorn.roots.mlops.kserve.tools.get_endpoint import get_endpoint

    with patch("fangorn.roots.mlops.kserve.tools.get_endpoint.tool_scope") as scope:
        scope.return_value.__aenter__ = AsyncMock(return_value=tc)
        scope.return_value.__aexit__ = AsyncMock(return_value=False)
        result = await get_endpoint(MagicMock(), endpoint_name=ENDPOINT)
    return json.loads(result[0].text.split("\n", 1)[0])


class TestGetEndpointServingImages:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["READY", "PENDING"])
    async def test_every_endpoint_reports_the_images_it_serves(self, status: str):
        tc = _tc(status)

        head = await _call(tc)

        tc.kserve.collect_pod_diagnostics.assert_awaited_once_with(ENDPOINT)
        assert head["serving_images"] == [
            {
                "pod": f"{ENDPOINT}-predictor-a",
                "container": "kserve-container",
                "image": "fangorn-predictor:dev",
                "image_id": "sha256:9a",
                "ready": True,
            }
        ]

    @pytest.mark.asyncio
    async def test_unreadable_pods_still_return_the_endpoint(self):
        tc = _tc("READY")
        tc.kserve.collect_pod_diagnostics.side_effect = RuntimeError("forbidden")

        head = await _call(tc)

        assert head["ready"] is True
        assert head["serving_images"] == []
        assert head["diagnostics_error"] == "RuntimeError: forbidden"

    @pytest.mark.asyncio
    async def test_another_workspaces_pods_are_never_read(self):
        tc = _tc("READY", workspace_id="ws-other")

        with pytest.raises(McpError):
            await _call(tc)

        tc.kserve.collect_pod_diagnostics.assert_not_awaited()
