"""EventBuffer.execute — the graceful-timeout terminal carries the run duration.

persistence._flush reads ``duration_ms`` off the terminal event and defaults to
0, so a timeout terminal without the stamp persists the run as 0 ms.
"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.buffer import EventBuffer
from fangorn.heartwood.streaming.events import BaseEvent, ResponseEndEvent


@pytest.fixture
def recorded() -> tuple[EventBuffer, list[BaseEvent]]:
    """Buffer whose persistence handler records every event it sees."""
    events: list[BaseEvent] = []

    async def _persist(event: BaseEvent) -> None:
        events.append(event)

    store = AsyncMock()
    return EventBuffer(store=store, persistence=_persist), events


class TestGracefulTimeoutTerminal:
    @pytest.mark.asyncio
    async def test_timeout_terminal_carries_elapsed_duration(self, recorded):
        buffer, events = recorded

        await buffer.execute(asyncio.sleep(10), timeout=0.05, response_id="resp-1")

        ends = [e for e in events if isinstance(e, ResponseEndEvent)]
        assert len(ends) == 1
        assert ends[0].status == "error"
        assert ends[0].metadata["duration_ms"] >= 50
