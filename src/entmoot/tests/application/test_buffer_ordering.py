"""EventBuffer.publish ordering — persistence must complete before emit.

The client refetches chat history when it sees response_end on the SSE
stream. If the pub/sub emit raced ahead of the Postgres flush, that refetch
could return history WITHOUT the just-completed exchange and visibly wipe it
from the transcript. publish() therefore runs the persistence handler before
publish_event, and a persistence failure must still emit (a DB blip must not
kill the live stream).
"""

from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.buffer import EventBuffer
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ResponseEndEvent,
    UserMessageEvent,
)


def _make_buffer(persistence) -> tuple[EventBuffer, list[str]]:
    """Buffer whose store and persistence record their call order."""
    calls: list[str] = []

    store = AsyncMock()
    store.zadd = AsyncMock()
    store.expire = AsyncMock()
    store.zremrangebyrank = AsyncMock()

    async def _publish(channel, payload):
        calls.append("emit")

    store.publish = AsyncMock(side_effect=_publish)

    async def _persist(event):
        await persistence(event)
        calls.append("persist")

    return EventBuffer(store=store, persistence=_persist), calls


class TestPersistBeforeEmit:
    @pytest.mark.asyncio
    async def test_response_end_persists_before_emit(self):
        buffer, calls = _make_buffer(AsyncMock())

        await buffer.publish(
            ResponseEndEvent(response_id="resp-1", status="complete", metadata={})
        )

        assert calls == ["persist", "emit"]

    @pytest.mark.asyncio
    async def test_user_message_persists_and_never_emits(self):
        """UserMessageEvent is persistence-only (emit=False) — its DB write
        must still run through the persist stage of the pipeline."""
        buffer, calls = _make_buffer(AsyncMock())

        await buffer.publish(
            UserMessageEvent(
                response_id="msg-1", chat_id="chat-1", parts=[], model_name="m"
            )
        )

        assert calls == ["persist"]

    @pytest.mark.asyncio
    async def test_content_event_persists_before_emit(self):
        buffer, calls = _make_buffer(AsyncMock())

        await buffer.publish(ContentEvent(response_id="resp-1", content="hi"))

        assert calls == ["persist", "emit"]

    @pytest.mark.asyncio
    async def test_persistence_failure_still_emits(self):
        failing = AsyncMock(side_effect=RuntimeError("pg down"))
        calls: list[str] = []

        store = AsyncMock()
        store.zadd = AsyncMock()
        store.expire = AsyncMock()
        store.zremrangebyrank = AsyncMock()

        async def _publish(channel, payload):
            calls.append("emit")

        store.publish = AsyncMock(side_effect=_publish)
        buffer = EventBuffer(store=store, persistence=failing)

        await buffer.publish(
            ResponseEndEvent(response_id="resp-1", status="complete", metadata={})
        )

        failing.assert_awaited_once()
        assert calls == ["emit"]
        assert buffer.saw_response_end is True
