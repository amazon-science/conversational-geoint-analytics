"""Tests for constants module."""

from fangorn.heartwood.utils import (
    HEADER_EXECUTION_ID,
    HEADER_WORKSPACE_ID,
)


class TestConstants:
    """Tests for header constants."""

    def test_workspace_header(self):
        """Test workspace header constant."""
        assert HEADER_WORKSPACE_ID == "X-Fangorn-Workspace"

    def test_execution_id_header(self):
        """Test execution ID header constant."""
        assert HEADER_EXECUTION_ID == "X-Fangorn-Execution"

    def test_headers_are_strings(self):
        """Test all headers are strings."""
        assert isinstance(HEADER_WORKSPACE_ID, str)
        assert isinstance(HEADER_EXECUTION_ID, str)

    def test_headers_start_with_x(self):
        """Test all headers follow X- convention."""
        assert HEADER_WORKSPACE_ID.startswith("X-")
        assert HEADER_EXECUTION_ID.startswith("X-")
