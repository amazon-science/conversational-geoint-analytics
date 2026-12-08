"""Tests for ActivityPublisher workspace-scoped event publishing."""

from unittest.mock import AsyncMock

import pytest

from fangorn.heartwood.streaming.activity import (
    ACTIVITY_BUFFER_PREFIX,
    ACTIVITY_CHANNEL_PREFIX,
    ACTIVITY_SEQ_PREFIX,
    ActivityPublisher,
)
from fangorn.heartwood.streaming.events import (
    ScheduledExecutionCompletedEvent,
    ScheduledExecutionStartedEvent,
)
from fangorn.heartwood.streaming.serialization import deserialize_event


class FakeEventStore:
    """In-memory IEventStore for unit tests."""

    def __init__(self) -> None:
        self._sorted_sets: dict[str, dict[str, float]] = {}
        self._counters: dict[str, int] = {}
        self._published: list[tuple[str, str]] = []
        self._ttls: dict[str, int] = {}

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        if key not in self._sorted_sets:
            self._sorted_sets[key] = {}
        self._sorted_sets[key].update(mapping)
        return len(mapping)

    async def zrangebyscore(self, key: str, min: float | str, max: float | str) -> list:
        data = self._sorted_sets.get(key, {})
        min_f = float(min) if min != "-inf" else float("-inf")
        max_f = float(max) if max != "+inf" else float("inf")
        return [
            k
            for k, v in sorted(data.items(), key=lambda x: x[1])
            if min_f <= v <= max_f
        ]

    async def zremrangebyrank(self, key: str, start: int, stop: int) -> int:
        data = self._sorted_sets.get(key, {})
        if not data:
            return 0
        sorted_items = sorted(data.items(), key=lambda x: x[1])
        length = len(sorted_items)
        actual_start = start if start >= 0 else max(0, length + start)
        actual_stop = stop if stop >= 0 else length + stop
        to_remove = sorted_items[actual_start : actual_stop + 1]
        for k, _ in to_remove:
            del data[k]
        return len(to_remove)

    async def expire(self, key: str, seconds: int) -> bool:
        self._ttls[key] = seconds
        return True

    async def exists(self, key: str) -> int:
        return 1 if key in self._sorted_sets else 0

    async def delete(self, key: str) -> int:
        if key in self._sorted_sets:
            del self._sorted_sets[key]
            return 1
        return 0

    async def publish(self, channel: str, message: str) -> int:
        self._published.append((channel, message))
        return 1

    async def incr(self, key: str) -> int:
        self._counters[key] = self._counters.get(key, 0) + 1
        return self._counters[key]


@pytest.fixture
def store() -> FakeEventStore:
    return FakeEventStore()


@pytest.fixture
def publisher(store: FakeEventStore) -> ActivityPublisher:
    return ActivityPublisher(store=store, workspace_id="ws-test-123")


class TestActivityPublisherKeys:
    def test_buffer_key(self, publisher: ActivityPublisher):
        assert publisher.buffer_key() == f"{ACTIVITY_BUFFER_PREFIX}:ws-test-123"

    def test_channel_key(self, publisher: ActivityPublisher):
        assert (
            publisher.channel_key() == f"{ACTIVITY_CHANNEL_PREFIX}:ws-test-123:activity"
        )


class TestActivityPublisherPublish:
    @pytest.mark.asyncio
    async def test_publish_assigns_sequence(
        self, publisher: ActivityPublisher, store: FakeEventStore
    ):
        event = ScheduledExecutionStartedEvent(
            response_id="exec-1",
            execution_type="plan",
            source_id="plan-abc",
            workspace_id="ws-test-123",
        )
        await publisher.publish(event)

        assert event.sequence == 1
        assert store._counters[f"{ACTIVITY_SEQ_PREFIX}:ws-test-123"] == 1

    @pytest.mark.asyncio
    async def test_publish_monotonic_sequences(
        self, publisher: ActivityPublisher, store: FakeEventStore
    ):
        for i in range(5):
            event = ScheduledExecutionStartedEvent(
                response_id=f"exec-{i}",
                execution_type="plan",
                source_id=f"plan-{i}",
                workspace_id="ws-test-123",
            )
            await publisher.publish(event)
            assert event.sequence == i + 1

    @pytest.mark.asyncio
    async def test_publish_stores_in_sorted_set(
        self, publisher: ActivityPublisher, store: FakeEventStore
    ):
        event = ScheduledExecutionCompletedEvent(
            response_id="exec-store-1",
            execution_type="script",
            source_id="script-1",
            status="completed",
            duration_ms=1200,
            workspace_id="ws-test-123",
        )
        await publisher.publish(event)

        key = publisher.buffer_key()
        assert key in store._sorted_sets
        assert len(store._sorted_sets[key]) == 1

    @pytest.mark.asyncio
    async def test_publish_broadcasts_to_channel(
        self, publisher: ActivityPublisher, store: FakeEventStore
    ):
        event = ScheduledExecutionCompletedEvent(
            response_id="exec-1",
            execution_type="plan",
            source_id="plan-1",
            status="completed",
            duration_ms=4500,
        )
        await publisher.publish(event)

        assert len(store._published) == 1
        channel, data = store._published[0]
        assert channel == publisher.channel_key()
        reconstructed = deserialize_event(data)
        assert reconstructed.get_event_type_name() == "scheduled_execution_completed"

    @pytest.mark.asyncio
    async def test_publish_sets_ttl(
        self, publisher: ActivityPublisher, store: FakeEventStore
    ):
        event = ScheduledExecutionStartedEvent(
            response_id="exec-1",
            execution_type="plan",
            source_id="plan-1",
            workspace_id="ws-test-123",
        )
        await publisher.publish(event)

        key = publisher.buffer_key()
        assert store._ttls.get(key) == 3600

    @pytest.mark.asyncio
    async def test_publish_trims_to_max_size(self, store: FakeEventStore):
        publisher = ActivityPublisher(store=store, workspace_id="ws-trim", max_size=3)
        for i in range(5):
            event = ScheduledExecutionStartedEvent(
                response_id=f"exec-{i}",
                execution_type="plan",
                source_id=f"plan-{i}",
                workspace_id="ws-trim",
            )
            await publisher.publish(event)

        key = publisher.buffer_key()
        assert len(store._sorted_sets[key]) <= 3


class TestActivityPublisherReadEvents:
    @pytest.mark.asyncio
    async def test_read_events_returns_published(
        self, publisher: ActivityPublisher, store: FakeEventStore
    ):
        events_to_publish = [
            ScheduledExecutionStartedEvent(
                response_id="exec-1",
                execution_type="plan",
                source_id="plan-1",
                workspace_id="ws-test-123",
            ),
            ScheduledExecutionCompletedEvent(
                response_id="exec-1",
                execution_type="plan",
                source_id="plan-1",
                status="completed",
                duration_ms=2000,
            ),
        ]
        for e in events_to_publish:
            await publisher.publish(e)

        result = await publisher.read_events()
        assert len(result) == 2
        assert result[0].get_event_type_name() == "scheduled_execution_started"
        assert result[1].get_event_type_name() == "scheduled_execution_completed"

    @pytest.mark.asyncio
    async def test_read_events_respects_start_sequence(
        self, publisher: ActivityPublisher, store: FakeEventStore
    ):
        for i in range(3):
            event = ScheduledExecutionStartedEvent(
                response_id=f"exec-{i}",
                execution_type="plan",
                source_id=f"plan-{i}",
                workspace_id="ws-test-123",
            )
            await publisher.publish(event)

        result = await publisher.read_events(start_sequence=2)
        assert len(result) == 2
        assert result[0].sequence == 2
        assert result[1].sequence == 3

    @pytest.mark.asyncio
    async def test_read_events_filters_by_type(
        self, publisher: ActivityPublisher, store: FakeEventStore
    ):
        await publisher.publish(
            ScheduledExecutionStartedEvent(
                response_id="exec-1",
                execution_type="plan",
                source_id="plan-1",
                workspace_id="ws-test-123",
            )
        )
        await publisher.publish(
            ScheduledExecutionCompletedEvent(
                response_id="exec-1",
                execution_type="plan",
                source_id="plan-1",
                status="completed",
                duration_ms=1000,
                workspace_id="ws-test-123",
            )
        )

        result = await publisher.read_events(
            filter_types={"scheduled_execution_completed"}
        )
        assert len(result) == 1
        assert result[0].get_event_type_name() == "scheduled_execution_completed"


class TestActivityPublisherErrorHandling:
    @pytest.mark.asyncio
    async def test_publish_swallows_store_errors(self, store: FakeEventStore):
        publisher = ActivityPublisher(store=store, workspace_id="ws-err")

        store.incr = AsyncMock(side_effect=ConnectionError("Valkey down"))

        event = ScheduledExecutionStartedEvent(
            response_id="exec-1",
            execution_type="plan",
            source_id="plan-1",
            workspace_id="ws-err",
        )
        await publisher.publish(event)
