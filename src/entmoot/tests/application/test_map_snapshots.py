"""The map-snapshot mailbox between the API (browser reply) and the worker."""

from __future__ import annotations

import asyncio
import base64

import pytest

from fangorn.entmoot.application.map_snapshots import MapSnapshotInbox, map_snapshot_key
from fangorn.entmoot.domain.interfaces import IMapSnapshotInbox
from fangorn.entmoot.domain.models.map_snapshot import MapSnapshotSubmission

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32


class _MemoryStore:
    """The slice of ``IKeyValueStore`` the mailbox uses, in memory."""

    def __init__(self, *, failing_gets: int = 0) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}
        self._failing_gets = failing_gets

    async def set_if_absent(self, key: str, value: str, ttl: int | None = None) -> bool:
        if key in self.values:
            return False
        self.values[key] = value
        self.ttls[key] = ttl
        return True

    async def get(self, key: str) -> str | None:
        if self._failing_gets:
            self._failing_gets -= 1
            raise ConnectionError("valkey rescheduled")
        return self.values.get(key)

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)


def _image() -> MapSnapshotSubmission:
    return MapSnapshotSubmission(
        image_base64=base64.b64encode(JPEG).decode(), width=800, height=480
    )


class TestMapSnapshotInbox:
    def test_satisfies_the_port(self):
        assert isinstance(MapSnapshotInbox(_MemoryStore()), IMapSnapshotInbox)

    @pytest.mark.asyncio
    async def test_reply_delivered_before_the_wait_is_returned_and_cleared(self):
        store = _MemoryStore()
        inbox = MapSnapshotInbox(store, poll_interval_s=0.01)

        assert await inbox.deliver("exec-1", "req-1", _image())
        reply = await inbox.wait_for("exec-1", "req-1", timeout_s=1.0)

        assert reply is not None
        assert reply.image_bytes() == JPEG
        assert map_snapshot_key("exec-1", "req-1") not in store.values

    @pytest.mark.asyncio
    async def test_reply_delivered_during_the_wait_is_returned(self):
        inbox = MapSnapshotInbox(_MemoryStore(), poll_interval_s=0.01)

        async def _late_reply() -> None:
            await asyncio.sleep(0.05)
            await inbox.deliver("exec-1", "req-1", _image())

        task = asyncio.create_task(_late_reply())
        reply = await inbox.wait_for("exec-1", "req-1", timeout_s=2.0)
        await task

        assert reply is not None
        assert reply.width == 800

    @pytest.mark.asyncio
    async def test_first_image_wins(self):
        store = _MemoryStore()
        inbox = MapSnapshotInbox(store, ttl_s=60)

        assert await inbox.deliver("exec-1", "req-1", _image())
        assert not await inbox.deliver("exec-1", "req-1", _image())
        # An error from a tab without a map is kept apart and loses to the image.
        assert await inbox.deliver(
            "exec-1", "req-1", MapSnapshotSubmission(error="second tab")
        )

        reply = await inbox.wait_for("exec-1", "req-1", timeout_s=0.1)
        assert reply is not None
        assert reply.error is None
        assert store.ttls[map_snapshot_key("exec-1", "req-1")] == 60

    @pytest.mark.asyncio
    async def test_no_reply_times_out_with_none(self):
        inbox = MapSnapshotInbox(_MemoryStore(), poll_interval_s=0.01)

        assert await inbox.wait_for("exec-1", "req-1", timeout_s=0.05) is None

    @pytest.mark.asyncio
    async def test_replies_are_scoped_to_their_request(self):
        inbox = MapSnapshotInbox(_MemoryStore(), poll_interval_s=0.01)
        await inbox.deliver("exec-1", "req-other", _image())

        assert await inbox.wait_for("exec-1", "req-1", timeout_s=0.05) is None

    @pytest.mark.asyncio
    async def test_transient_store_error_is_retried(self):
        store = _MemoryStore(failing_gets=2)
        inbox = MapSnapshotInbox(store, poll_interval_s=0.01)
        await inbox.deliver("exec-1", "req-1", _image())

        reply = await inbox.wait_for("exec-1", "req-1", timeout_s=1.0)

        assert reply is not None

    @pytest.mark.asyncio
    async def test_unreadable_stored_value_reads_as_no_snapshot(self):
        store = _MemoryStore()
        store.values[map_snapshot_key("exec-1", "req-1")] = "{not json"
        inbox = MapSnapshotInbox(store, poll_interval_s=0.01)

        assert await inbox.wait_for("exec-1", "req-1", timeout_s=0.1) is None
        assert map_snapshot_key("exec-1", "req-1") not in store.values


class TestErrorRepliesNeverBeatAnImage:
    """A tab with no map answers at once; the tab with the map is still settling."""

    @pytest.mark.asyncio
    async def test_an_image_after_an_error_wins(self):
        inbox = MapSnapshotInbox(
            _MemoryStore(), poll_interval_s=0.01, error_grace_s=1.0
        )
        await inbox.deliver(
            "exec-1", "req-1", MapSnapshotSubmission(error="No map is open.")
        )

        async def _image_from_the_other_tab() -> None:
            await asyncio.sleep(0.1)
            assert await inbox.deliver("exec-1", "req-1", _image())

        task = asyncio.create_task(_image_from_the_other_tab())
        reply = await inbox.wait_for("exec-1", "req-1", timeout_s=3.0)
        await task

        assert reply is not None
        assert reply.error is None

    @pytest.mark.asyncio
    async def test_a_lone_error_is_reported_after_the_grace(self):
        store = _MemoryStore()
        inbox = MapSnapshotInbox(store, poll_interval_s=0.01, error_grace_s=0.05)
        await inbox.deliver(
            "exec-1", "req-1", MapSnapshotSubmission(error="No map is open.")
        )

        reply = await inbox.wait_for("exec-1", "req-1", timeout_s=3.0)

        assert reply is not None
        assert reply.error == "No map is open."
        assert store.values == {}

    @pytest.mark.asyncio
    async def test_a_lone_error_is_reported_by_the_deadline(self):
        inbox = MapSnapshotInbox(_MemoryStore(), poll_interval_s=0.01, error_grace_s=60)
        await inbox.deliver(
            "exec-1", "req-1", MapSnapshotSubmission(error="No map is open.")
        )

        reply = await inbox.wait_for("exec-1", "req-1", timeout_s=0.1)

        assert reply is not None
        assert reply.error == "No map is open."
