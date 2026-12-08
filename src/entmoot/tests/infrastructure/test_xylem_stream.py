"""Tests for XylemClient.invoke_tool_stream() SSE parsing."""

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from fangorn.heartwood.models import (
    ToolContent,
    ToolContentType,
    ToolInvocationResult,
    ToolProgressEvent,
)
from fangorn.heartwood.utils.context import RequestContext


class FakeResponse:
    """Simulates an httpx streaming response with SSE lines."""

    def __init__(self, lines: list[str], status_code: int = 200):
        self.status_code = status_code
        self._lines = lines

    async def aiter_lines(self) -> AsyncIterator[str]:
        for line in self._lines:
            yield line

    async def aread(self) -> bytes:
        return b""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


def _make_progress_sse(progress: float, message: str | None = None) -> list[str]:
    event = ToolProgressEvent(progress=progress, message=message)
    return [
        "event: progress",
        f"data: {event.model_dump_json()}",
        "",
    ]


def _make_result_sse(text: str = "result", is_error: bool = False) -> list[str]:
    result = ToolInvocationResult(
        content=[ToolContent(type=ToolContentType.TEXT, text=text)],
        is_error=is_error,
    )
    return [
        "event: result",
        f"data: {result.model_dump_json()}",
        "",
    ]


@pytest.fixture
def mock_context():
    ctx = MagicMock(spec=RequestContext)
    ctx.workspace_id = "ws-1"
    ctx.user_id = "user-1"
    ctx.token = "fake-token"
    ctx.execution_id = "exec-1"
    ctx.to_headers.return_value = {"Authorization": "Bearer fake-token"}
    return ctx


class TestXylemClientStream:
    @pytest.mark.asyncio
    async def test_parses_progress_and_result(self, mock_context):
        """SSE events are correctly parsed into ToolProgressEvent and ToolInvocationResult."""
        from fangorn.entmoot.infrastructure.clients.xylem import XylemClient

        lines = [
            *_make_progress_sse(0.5, "Halfway"),
            *_make_progress_sse(1.0, "Done"),
            *_make_result_sse("final data"),
        ]

        fake_resp = FakeResponse(lines)
        mock_http = MagicMock(spec=httpx.AsyncClient)
        mock_http.stream = MagicMock(return_value=fake_resp)

        client = XylemClient(
            base_url="http://fake:8000",
            http_client=mock_http,
        )

        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=mock_context,
        ):
            events = []
            async for event in client.invoke_tool_stream(
                qualified_name="test-server_tool",
                arguments={"q": "test"},
                tool_call_id="tc-1",
            ):
                events.append(event)

        progress = [e for e in events if isinstance(e, ToolProgressEvent)]
        results = [e for e in events if isinstance(e, ToolInvocationResult)]
        assert len(progress) == 2
        assert progress[0].progress == 0.5
        assert progress[0].message == "Halfway"
        assert progress[1].progress == 1.0
        assert len(results) == 1

    @pytest.mark.asyncio
    async def test_fallback_on_connect_error(self, mock_context):
        """Falls back to non-streaming invoke on ConnectError."""
        from fangorn.entmoot.infrastructure.clients.xylem import XylemClient

        mock_http = MagicMock(spec=httpx.AsyncClient)
        mock_http.stream = MagicMock(
            side_effect=httpx.ConnectError("Connection refused")
        )

        client = XylemClient(
            base_url="http://fake:8000",
            http_client=mock_http,
        )

        fallback_result = ToolInvocationResult(
            content=[ToolContent(type=ToolContentType.TEXT, text="fallback")],
            is_error=False,
        )

        with (
            patch.object(
                client,
                "invoke_tool",
                new_callable=AsyncMock,
                return_value=fallback_result,
            ),
            patch(
                "fangorn.entmoot.infrastructure.clients.xylem._require_context",
                return_value=mock_context,
            ),
        ):
            events = []
            async for event in client.invoke_tool_stream(
                qualified_name="test-server_tool",
                arguments={},
            ):
                events.append(event)

        assert len(events) == 1
        assert isinstance(events[0], ToolInvocationResult)
        assert events[0].content[0].text == "fallback"
