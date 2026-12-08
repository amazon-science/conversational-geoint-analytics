"""Tests for heartwood workspace model."""

import pytest

from fangorn.heartwood.models import Workspace


class TestWorkspace:
    def test_valid_workspace_id(self):
        ws = Workspace(id="ws-abc123def456", name="Test Workspace")
        assert ws.id == "ws-abc123def456"
        assert ws.name == "Test Workspace"

    def test_valid_workspace_id_with_hyphens(self):
        ws = Workspace(id="ws-test-workspace-1", name="Test")
        assert ws.id == "ws-test-workspace-1"

    def test_invalid_workspace_id_no_prefix(self):
        with pytest.raises(ValueError, match="Invalid workspace ID format"):
            Workspace(id="abc123", name="Test")

    def test_invalid_workspace_id_wrong_prefix(self):
        with pytest.raises(ValueError, match="Invalid workspace ID format"):
            Workspace(id="workspace-123", name="Test")

    def test_invalid_workspace_id_empty_after_prefix(self):
        with pytest.raises(ValueError, match="Invalid workspace ID format"):
            Workspace(id="ws-", name="Test")

    def test_workspace_is_frozen(self):
        ws = Workspace(id="ws-abc123", name="Test")
        with pytest.raises(Exception):
            ws.id = "ws-different"

    def test_created_at_default(self):
        ws = Workspace(id="ws-abc123", name="Test")
        assert ws.created_at is not None
