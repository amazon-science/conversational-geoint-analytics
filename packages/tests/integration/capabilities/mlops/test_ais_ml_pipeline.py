"""End-to-end tests for MLOps training primitives.

Tests the agent-facing ML tool surface:
1. Train — submit training code, auto-deploy to KServe
2. GetTrainingJobStatus — poll training job
3. DeleteEndpoint (roots-mlops-capabilities) — remove endpoint

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/mlops/test_ais_ml_pipeline.py -v
"""

import pytest
from conftest import (
    MCP_TIMEOUT_EXTERNAL,
    create_mcp_session,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]


@pytest.mark.usefixtures(
    "require_xylem",
    "require_roots_mlops_training",
)
class TestMLOpsToolDiscovery:
    async def test_training_tools_discoverable(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
    ) -> None:
        """Train and GetTrainingJobStatus are registered."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools = await session.list_tools()
            tool_names = [t.name for t in tools.tools]

            assert "roots-mlops-training_Train" in tool_names
            assert "roots-mlops-training_GetTrainingJobStatus" in tool_names
            assert "roots-mlops-capabilities_DeleteEndpoint" in tool_names

            assert "roots-mlops-training_SubmitPipeline" not in tool_names
            assert "roots-mlops-training_ListPipelineTemplates" not in tool_names
            assert "roots-mlops-training_DeployModel" not in tool_names
            assert "roots-mlops-training_SubmitTrainingJob" not in tool_names
            assert "roots-mlops-training_DeployEndpoint" not in tool_names
