"""Integration tests for Roots MLOps MCP server tool surface.

Validates that roots-mlops-training exposes the new primitives-based tool
surface after the MR 1 refactor.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/mlops/test_mlops_mcp.py -v
"""

import pytest
from conftest import MCP_TIMEOUT_STANDARD, create_mcp_session

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestMlopsToolSurface:
    async def test_old_tools_removed(
        self,
        require_roots_mlops_training: None,
        roots_mlops_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Pipeline templates and old tools are gone."""
        mcp_url = f"{roots_mlops_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            tool_names = {t.name for t in tools_result.tools}

            # Pipeline template surface (18 tools) deleted in MR 1;
            # replaced by 3 training primitives + 6 read-only MLflow
            # tools (ListExperiments, GetExperiment, ListRuns, GetRun,
            # ListRegisteredModels, GetRegisteredModel).
            removed = {
                "SubmitPipeline",
                "ListPipelineTemplates",
                "DeployModel",
                "DeleteModelEndpoint",
                "SubmitTrainingJob",
                "DeployEndpoint",
                "RunInference",
                "TuneHyperparameters",
                "GetTuningStatus",
                "ListModels",
                "GetModel",
                "PromoteModel",
                "ListPipelineRuns",
                "GetPipelineRunStatus",
                "CancelPipelineRun",
                "SchedulePipeline",
            }
            present = removed & tool_names
            assert not present, f"Old tools still present: {present}"

    async def test_new_primitives_present(
        self,
        require_roots_mlops_training: None,
        roots_mlops_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """New training and deployment primitives are registered."""
        mcp_url = f"{roots_mlops_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            tool_names = {t.name for t in tools_result.tools}

            expected = {
                "Train",
                "GetTrainingJobStatus",
                "GetTrainingMetrics",
            }
            missing = expected - tool_names
            assert not missing, f"MLOps missing expected tools: {missing}"
