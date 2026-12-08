"""Unit tests for DiscoveryService.enumerate_tools observability.

Guards the #593 silent-empty-catalogue signal: when a structural ``tool_group``
enumeration returns no tools, the SDK surface it backs (``data.sources`` /
``capabilities``) is empty and the agent gets no indication anything is wrong.
enumerate_tools logs a warning in exactly that case (and NOT for a legitimate
unfiltered/populated enumeration).
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from fangorn.heartwood.logging import logger
from fangorn.xylem.domain.services.discovery import DiscoveryService


def _service(enumerate_return: list) -> DiscoveryService:
    registry = AsyncMock()
    registry.enumerate_tools = AsyncMock(return_value=enumerate_return)
    return DiscoveryService(registry=registry)


def _capture_warnings() -> tuple[list[str], int]:
    """Attach a loguru sink capturing WARNING+ messages. Returns (sink, id)."""
    messages: list[str] = []
    sink_id = logger.add(messages.append, level="WARNING")
    return messages, sink_id


class TestEnumerateToolsEmptyGroupWarning:
    async def test_warns_when_tool_group_enumeration_is_empty(self):
        svc = _service([])
        messages, sink_id = _capture_warnings()
        try:
            result = await svc.enumerate_tools(tool_group="data-layers")
        finally:
            logger.remove(sink_id)

        assert result == []
        joined = "".join(messages)
        assert "data-layers" in joined
        assert "no tools" in joined

    async def test_no_warning_when_group_enumeration_has_results(self):
        svc = _service(["a-tool"])
        messages, sink_id = _capture_warnings()
        try:
            result = await svc.enumerate_tools(tool_group="data-layers")
        finally:
            logger.remove(sink_id)

        assert result == ["a-tool"]
        assert messages == []

    async def test_no_warning_for_unfiltered_empty_enumeration(self):
        """A broad enumerate with no tool_group may legitimately be empty on a
        bare cluster — that is not the #593 silent-failure signal, so no warn."""
        svc = _service([])
        messages, sink_id = _capture_warnings()
        try:
            result = await svc.enumerate_tools()
        finally:
            logger.remove(sink_id)

        assert result == []
        assert messages == []
