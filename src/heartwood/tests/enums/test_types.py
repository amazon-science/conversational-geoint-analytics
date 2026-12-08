"""Tests for heartwood enum types."""

from fangorn.heartwood.enums import (
    DatasetStatus,
    MessageRole,
    SessionStatus,
)

# ============================================================================
# MessageRole Tests
# ============================================================================


class TestMessageRole:
    def test_user_value(self):
        assert MessageRole.USER == "user"

    def test_assistant_value(self):
        assert MessageRole.ASSISTANT == "assistant"

    def test_system_value(self):
        assert MessageRole.SYSTEM == "system"

    def test_tool_value(self):
        assert MessageRole.TOOL == "tool"


# ============================================================================
# DatasetStatus Tests
# ============================================================================


class TestDatasetStatus:
    def test_terminal_statuses(self):
        assert DatasetStatus.COMPLETE.is_terminal is True
        assert DatasetStatus.EMPTY.is_terminal is True
        assert DatasetStatus.FAILED.is_terminal is True
        assert DatasetStatus.EXPIRED.is_terminal is True

    def test_non_terminal_statuses(self):
        assert DatasetStatus.PENDING.is_terminal is False
        assert DatasetStatus.COLLECTING.is_terminal is False
        assert DatasetStatus.PROCESSING.is_terminal is False

    def test_active_statuses(self):
        assert DatasetStatus.PENDING.is_active is True
        assert DatasetStatus.COLLECTING.is_active is True
        assert DatasetStatus.PROCESSING.is_active is True

    def test_non_active_statuses(self):
        assert DatasetStatus.COMPLETE.is_active is False
        assert DatasetStatus.FAILED.is_active is False
        assert DatasetStatus.EXPIRED.is_active is False

    def test_success_statuses(self):
        assert DatasetStatus.COMPLETE.is_success is True
        assert DatasetStatus.EMPTY.is_success is True

    def test_non_success_statuses(self):
        assert DatasetStatus.FAILED.is_success is False
        assert DatasetStatus.PENDING.is_success is False
        assert DatasetStatus.PROCESSING.is_success is False


# ============================================================================
# Other Enum Tests
# ============================================================================


class TestSessionStatus:
    def test_values(self):
        assert SessionStatus.ACTIVE == "active"
        assert SessionStatus.COMPLETED == "completed"
        assert SessionStatus.FAILED == "failed"
        assert SessionStatus.ARCHIVED == "archived"
