"""Tests for CancelTrainingJob tool."""

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Set required env vars before importing the tool module
os.environ.setdefault("ROOTS_MLOPS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_MLOPS_WARDEN_URL", "http://localhost:8010")


class TestCancelTrainingJob:
    @pytest.mark.asyncio
    async def test_cancel_calls_delete_job(self):
        """CancelTrainingJob invokes the job client's delete_job."""
        from fangorn.roots.mlops.training.tools.cancel_training_job import (
            cancel_training_job,
        )

        mock_ctx = MagicMock()
        mock_tc = AsyncMock()
        mock_tc.jobs = AsyncMock()
        mock_tc.jobs.get_job = AsyncMock(
            return_value={"metadata": {"labels": {"fangorn.dev/workspace-id": "ws-1"}}}
        )
        mock_tc.jobs.delete_job = AsyncMock()
        mock_tc.text_response = lambda text: [MagicMock(text=text)]
        mock_tc.workspace_id = "ws-1"

        with patch(
            "fangorn.roots.mlops.training.tools.cancel_training_job.tool_scope"
        ) as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await cancel_training_job(
                mock_ctx, job_id="classify-fishing-20260604-123456"
            )

        mock_tc.jobs.delete_job.assert_awaited_once_with(
            "classify-fishing-20260604-123456"
        )
        assert "cancelled" in result[0].text

    @pytest.mark.asyncio
    async def test_cancel_rejects_wrong_workspace(self):
        """CancelTrainingJob rejects jobs from other workspaces."""
        from fangorn.roots.mlops.training.tools.cancel_training_job import (
            cancel_training_job,
        )

        mock_ctx = MagicMock()
        mock_tc = AsyncMock()
        mock_tc.jobs = AsyncMock()
        mock_tc.jobs.get_job = AsyncMock(
            return_value={
                "metadata": {"labels": {"fangorn.dev/workspace-id": "ws-other"}}
            }
        )
        mock_tc.workspace_id = "ws-1"
        # raise_error calls raise_tool_error which raises McpError
        mock_tc.raise_error = MagicMock(
            side_effect=Exception("WORKSPACE_ACCESS_DENIED")
        )

        with patch(
            "fangorn.roots.mlops.training.tools.cancel_training_job.tool_scope"
        ) as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(Exception, match="WORKSPACE_ACCESS_DENIED"):
                await cancel_training_job(
                    mock_ctx, job_id="classify-fishing-20260604-123456"
                )

        mock_tc.jobs.delete_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cancel_handles_missing_job(self):
        """CancelTrainingJob returns gracefully if job already deleted."""
        from fangorn.roots.mlops.training.tools.cancel_training_job import (
            cancel_training_job,
        )

        mock_ctx = MagicMock()
        mock_tc = AsyncMock()
        mock_tc.jobs = AsyncMock()
        mock_tc.jobs.get_job = AsyncMock(side_effect=Exception("404 Not Found"))
        mock_tc.text_response = lambda text: [MagicMock(text=text)]
        mock_tc.workspace_id = "ws-1"

        with patch(
            "fangorn.roots.mlops.training.tools.cancel_training_job.tool_scope"
        ) as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await cancel_training_job(
                mock_ctx, job_id="classify-fishing-20260604-123456"
            )

        assert "not found" in result[0].text
        mock_tc.jobs.delete_job.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "labels",
        [{}, {"fangorn.dev/workspace-id": ""}, None],
        ids=["unlabelled", "empty-label", "no-labels-key"],
    )
    async def test_cancel_rejects_unlabelled_job(self, labels):
        """CancelTrainingJob fails closed when the workspace label is missing."""
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.training.tools.cancel_training_job import (
            cancel_training_job,
        )

        metadata = {} if labels is None else {"labels": labels}
        mock_tc = AsyncMock()
        mock_tc.jobs = AsyncMock()
        mock_tc.jobs.get_job = AsyncMock(return_value={"metadata": metadata})
        mock_tc.jobs.delete_job = AsyncMock()
        mock_tc.workspace_id = "ws-1"

        with patch(
            "fangorn.roots.mlops.training.tools.cancel_training_job.tool_scope"
        ) as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(McpError) as exc_info:
                await cancel_training_job(
                    MagicMock(), job_id="classify-fishing-20260604-123456"
                )

        assert exc_info.value.error.data == {"error_code": "WORKSPACE_ACCESS_DENIED"}
        mock_tc.jobs.delete_job.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cancel_rejects_invalid_job_id(self):
        """CancelTrainingJob rejects a non-RFC-1123 job_id before any K8s call."""
        from mcp.shared.exceptions import McpError

        from fangorn.roots.mlops.training.tools.cancel_training_job import (
            cancel_training_job,
        )

        mock_tc = AsyncMock()
        mock_tc.jobs = AsyncMock()
        mock_tc.workspace_id = "ws-1"

        with patch(
            "fangorn.roots.mlops.training.tools.cancel_training_job.tool_scope"
        ) as mock_scope:
            mock_scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
            mock_scope.return_value.__aexit__ = AsyncMock(return_value=False)

            with pytest.raises(McpError) as exc_info:
                await cancel_training_job(MagicMock(), job_id="../pods/x")

        assert exc_info.value.error.data == {"error_code": "VALIDATION_ERROR"}
        mock_tc.jobs.get_job.assert_not_awaited()
        mock_tc.jobs.delete_job.assert_not_awaited()
