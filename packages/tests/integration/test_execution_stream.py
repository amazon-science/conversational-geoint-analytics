"""Static tests for ``execution_stream.stream_execution_events``.

A long-lived SSE stream from Entmoot can be cut mid-body when the serving pod
is evicted — on 2026-10-31 an EKS Auto Mode consolidation replaced a 7-minute
node at 22:41 and ``test_artifact_lineage_spans_the_session`` failed with
``RemoteProtocolError: peer closed connection without sending complete message
body``. The server already supports resume (``?after=<sequence>`` replays only
later events), so the reader re-attaches the way a real client does.
"""

from __future__ import annotations

import json

import httpx
import pytest
from execution_stream import stream_execution_events

pytestmark = pytest.mark.static

BASE = "http://entmoot.test/api/v1"


def _sse(*events: dict) -> bytes:
    return b"".join(f"data: {json.dumps(e)}\n\n".encode() for e in events)


class _CutStream(httpx.AsyncByteStream):
    """Yields ``body`` then fails the read like a connection reset mid-body."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    async def __aiter__(self):
        yield self._body
        raise httpx.RemoteProtocolError("peer closed connection")


def _client(responses: list) -> tuple[httpx.AsyncClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return responses[len(seen) - 1]

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


class TestStreamExecutionEvents:
    @pytest.mark.asyncio
    async def test_an_uninterrupted_stream_is_read_once(self):
        client, seen = _client([
            httpx.Response(
                200,
                content=_sse(
                    {"type": "text", "sequence": 1},
                    {"type": "response_end", "sequence": 2},
                ),
            )
        ])
        events = await stream_execution_events(client, BASE, "ex1", {})
        assert [e["sequence"] for e in events] == [1, 2]
        assert len(seen) == 1
        assert "after" not in seen[0].url.params

    @pytest.mark.asyncio
    async def test_a_cut_stream_reattaches_after_the_last_sequence(self):
        client, seen = _client([
            httpx.Response(
                200,
                stream=_CutStream(
                    _sse(
                        {"type": "text", "sequence": 1}, {"type": "text", "sequence": 2}
                    )
                ),
            ),
            httpx.Response(
                200,
                content=_sse(
                    {"type": "text", "sequence": 3},
                    {"type": "response_end", "sequence": 4},
                ),
            ),
        ])
        events = await stream_execution_events(client, BASE, "ex1", {})
        assert [e["sequence"] for e in events] == [1, 2, 3, 4]
        assert seen[1].url.params["after"] == "2"

    @pytest.mark.asyncio
    async def test_a_clean_close_before_response_end_also_reattaches(self):
        """A pod draining on SIGTERM can end the body cleanly mid-turn."""
        client, seen = _client([
            httpx.Response(200, content=_sse({"type": "text", "sequence": 1})),
            httpx.Response(200, content=_sse({"type": "response_end", "sequence": 2})),
        ])
        events = await stream_execution_events(client, BASE, "ex1", {})
        assert [e["type"] for e in events] == ["text", "response_end"]
        assert seen[1].url.params["after"] == "1"

    @pytest.mark.asyncio
    async def test_replayed_events_are_not_double_counted(self):
        client, _ = _client([
            httpx.Response(
                200, stream=_CutStream(_sse({"type": "text", "sequence": 1}))
            ),
            httpx.Response(
                200,
                content=_sse(
                    {"type": "text", "sequence": 1},
                    {"type": "response_end", "sequence": 2},
                ),
            ),
        ])
        events = await stream_execution_events(client, BASE, "ex1", {})
        assert [e["sequence"] for e in events] == [1, 2]

    @pytest.mark.asyncio
    async def test_gives_up_after_the_reattach_budget(self):
        cut = [
            httpx.Response(
                200, stream=_CutStream(_sse({"type": "text", "sequence": i}))
            )
            for i in range(1, 5)
        ]
        client, seen = _client(cut)
        with pytest.raises(httpx.RemoteProtocolError):
            await stream_execution_events(client, BASE, "ex1", {}, max_reattach=2)
        assert len(seen) == 3

    @pytest.mark.asyncio
    async def test_a_non_200_fails_without_retrying(self):
        client, seen = _client([httpx.Response(404, text="no such execution")])
        with pytest.raises(AssertionError, match="404"):
            await stream_execution_events(client, BASE, "ex1", {})
        assert len(seen) == 1
