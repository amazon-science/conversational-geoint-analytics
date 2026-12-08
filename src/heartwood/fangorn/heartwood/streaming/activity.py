"""Workspace-scoped activity event publisher.

Publishes notification-level events to a per-workspace buffer and
pub/sub channel. Any service that implements IEventStore can use this.

These events power the workspace stream (GET /workspace/{id}/events):
- ScheduledExecutionStarted/Completed -- background plan runs
- Future: dataset mutations, training completions, etc.
"""

from __future__ import annotations

from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming.events import BaseEvent
from fangorn.heartwood.streaming.protocols import IEventStore
from fangorn.heartwood.streaming.serialization import deserialize_event, serialize_event

ACTIVITY_BUFFER_PREFIX = "fangorn:activity:buffer"
ACTIVITY_CHANNEL_PREFIX = "fangorn:workspace"
ACTIVITY_SEQ_PREFIX = "fangorn:activity:seq"


class ActivityPublisher:
    """Publishes events to a workspace-scoped activity stream.

    Uses atomic INCR for workspace-level sequence numbers (safe
    across concurrent workers/services), sorted sets for replay,
    and pub/sub for live delivery.
    """

    def __init__(
        self,
        store: IEventStore,
        workspace_id: str,
        ttl: int = 3600,
        max_size: int = 5000,
    ) -> None:
        self._store = store
        self._workspace_id = workspace_id
        self._ttl = ttl
        self._max_size = max_size

    def buffer_key(self) -> str:
        """Sorted set key for this workspace's activity buffer."""
        return f"{ACTIVITY_BUFFER_PREFIX}:{self._workspace_id}"

    def channel_key(self) -> str:
        """Pub/sub channel for this workspace's activity stream."""
        return f"{ACTIVITY_CHANNEL_PREFIX}:{self._workspace_id}:activity"

    def _seq_key(self) -> str:
        """Counter key for workspace-level sequence numbers."""
        return f"{ACTIVITY_SEQ_PREFIX}:{self._workspace_id}"

    async def publish(self, event: BaseEvent) -> None:
        """Assign workspace-level sequence, store, and broadcast."""
        try:
            sequence = await self._store.incr(self._seq_key())
            event.sequence = sequence

            event_json = serialize_event(event)
            key = self.buffer_key()

            await self._store.zadd(key, {event_json: float(sequence)})
            await self._store.expire(key, self._ttl)
            await self._store.zremrangebyrank(key, 0, -(self._max_size + 1))
            await self._store.publish(self.channel_key(), event_json)
        except Exception as e:
            logger.warning(
                f"Failed to publish workspace activity for {self._workspace_id}: {e}"
            )

    async def read_events(
        self,
        start_sequence: int = 0,
        filter_types: set[str] | None = None,
    ) -> list[BaseEvent]:
        """Read events from buffer, optionally filtering by type name."""
        key = self.buffer_key()
        raw_events = await self._store.zrangebyscore(key, float(start_sequence), "+inf")

        events: list[BaseEvent] = []
        for raw in raw_events:
            try:
                data = raw.decode("utf-8") if isinstance(raw, bytes) else raw
                event = deserialize_event(data)
                if filter_types and event.get_event_type_name() not in filter_types:
                    continue
                events.append(event)
            except Exception as e:
                logger.debug(f"Skipping malformed activity event: {e}")
                continue

        return events
