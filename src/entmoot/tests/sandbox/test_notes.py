"""Tests for the shared research notes board (SDK ``notes`` namespace).

Covers the two board backends and the namespace surface:
- ``InMemoryNotesBoard`` — process-local, used by tests/non-durable callers.
- ``ValkeyNotesBoard`` — durable, keyed by ``board_id``; exercised against a
  fake in-memory IEventStore so we verify the sorted-set + incr persistence
  contract without a real Valkey.
- ``NotesNamespace`` — write/read/topics, role attribution, validation.
- registry wiring — the ``notes`` scope requires a board.
"""

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.notes import (
    InMemoryNotesBoard,
    NotesNamespace,
    ValkeyNotesBoard,
)
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import build_scoped_namespaces


class TestInMemoryBoard:
    def test_append_and_read_in_order(self):
        board = InMemoryNotesBoard()
        board.append("data-explorer", "target", "use vessel_type")
        board.append("ml-trainer", "rf-results", "accuracy=0.91")
        notes = board.read()
        assert [n.author for n in notes] == ["data-explorer", "ml-trainer"]
        assert [n.seq for n in notes] == [1, 2]

    def test_read_filters_by_topic_case_insensitive(self):
        board = InMemoryNotesBoard()
        board.append("a", "Target", "x")
        board.append("a", "other", "y")
        got = board.read("target")
        assert len(got) == 1
        assert got[0].topic == "Target"

    def test_topics_first_seen_order(self):
        board = InMemoryNotesBoard()
        board.append("a", "t1", "x")
        board.append("a", "t2", "y")
        board.append("a", "t1", "z")
        assert board.topics() == ["t1", "t2"]


class _FakeEventStore:
    """Minimal in-memory IEventStore: zadd/zrangebyscore/incr/expire.

    Mirrors how Valkey orders a sorted set by score so ValkeyNotesBoard's
    persistence path is exercised exactly as in production.
    """

    def __init__(self) -> None:
        self._zsets: dict[str, list[tuple[float, str]]] = {}
        self._counters: dict[str, int] = {}

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        z = self._zsets.setdefault(key, [])
        for member, score in mapping.items():
            z.append((score, member))
        return len(mapping)

    async def zrangebyscore(self, key, min, max):  # noqa: A002 - match protocol
        return [m for _, m in sorted(self._zsets.get(key, []))]

    async def incr(self, key: str) -> int:
        self._counters[key] = self._counters.get(key, 0) + 1
        return self._counters[key]

    async def expire(self, key: str, seconds: int) -> bool:
        return True


@pytest.fixture()
def loop():
    """A separate running loop in a thread so the board's run_coroutine_threadsafe
    bridge (sandbox-thread → loop) is exercised the way it is in production."""
    import threading

    loop = asyncio.new_event_loop()
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    t.join(timeout=2)
    loop.close()


class TestValkeyBoard:
    def test_append_persists_and_reads_back(self, loop):
        store = _FakeEventStore()
        board = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="exec-1",
            response_id="exec-1",
        )
        board.append("data-explorer", "target", "use vessel_type")
        board.append("ml-trainer", "rf", "acc=0.9")

        notes = board.read()
        assert [n.author for n in notes] == ["data-explorer", "ml-trainer"]
        assert [n.seq for n in notes] == [1, 2]
        assert notes[0].content == "use vessel_type"

    def test_durable_across_board_instances_same_board_id(self, loop):
        # A later turn builds a fresh board keyed by the same session and reads
        # what an earlier turn wrote — the cross-turn durability contract.
        store = _FakeEventStore()
        first = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="sess-9",
            response_id="turn-1",
        )
        first.append("ml-trainer", "rf", "acc=0.9")

        later = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="sess-9",
            response_id="turn-2",
        )
        notes = later.read()
        assert len(notes) == 1
        assert notes[0].content == "acc=0.9"

    def test_isolated_by_session(self, loop):
        store = _FakeEventStore()
        ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="sess-A",
            response_id="t1",
        ).append("a", "t", "A-note")
        board_b = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="sess-B",
            response_id="t1",
        )
        assert board_b.read() == []

    def test_isolated_by_workspace_even_for_the_same_session_id(self, loop):
        """``session_id`` comes from the request body unvalidated, so the
        workspace in the key is what stops one tenant reading another's board."""
        store = _FakeEventStore()
        ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="shared",
            response_id="t1",
        ).append("a", "target", "secret")
        other = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-2",
            user_id="u1",
            session_id="shared",
            response_id="t1",
        )
        assert other.read() == []

    def test_a_session_id_cannot_collide_with_another_boards_counter(self, loop):
        """The board key and its ``:seq`` counter hold different Redis types, so a
        session id ending in ``:seq`` must not be able to address the counter."""
        store = _FakeEventStore()
        ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="s",
            response_id="t1",
        ).append("a", "t", "real")
        crafted = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="s:seq",
            response_id="t1",
        )
        crafted.append("b", "t", "crafted")
        assert [n.content for n in crafted.read()] == ["crafted"]

    def test_topic_filter(self, loop):
        store = _FakeEventStore()
        board = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="e",
            response_id="e",
        )
        board.append("a", "target", "x")
        board.append("a", "leakage", "y")
        assert [n.content for n in board.read("leakage")] == ["y"]

    def test_entry_is_json_serialisable_on_store(self, loop):
        store = _FakeEventStore()
        board = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="e",
            response_id="e",
        )
        board.append("ml-trainer", "rf", "acc=0.9")
        raw = store._zsets["notes:ws-1:u1:e"][0][1]
        decoded = json.loads(raw)
        assert decoded["author"] == "ml-trainer"
        assert decoded["seq"] == 1

    def test_append_mirrors_a_note_event_when_publisher_set(self, loop):
        from fangorn.heartwood.streaming.events import NoteEvent

        store = _FakeEventStore()
        published: list = []

        async def _publish(event):
            published.append(event)

        board = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="exec-1",
            response_id="exec-1",
            publish=_publish,
        )
        board.append("data-explorer", "target", "use vessel_type")

        assert len(published) == 1
        ev = published[0]
        assert isinstance(ev, NoteEvent)
        assert ev.author == "data-explorer"
        assert ev.topic == "target"
        assert ev.content == "use vessel_type"
        assert ev.note_seq == 1
        assert ev.execution_id == "exec-1"
        # The note is still durably persisted — the stream is additive.
        assert board.read()[0].content == "use vessel_type"

    def test_append_without_publisher_does_not_emit(self, loop):
        # Default (no publish hook): behaves exactly as before, ZSET only.
        store = _FakeEventStore()
        board = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="e",
            response_id="e",
        )
        board.append("a", "t", "x")  # must not raise
        assert board.read()[0].content == "x"

    def test_publish_failure_does_not_fail_the_note(self, loop):
        # The durable write is the source of truth; a stream hiccup is non-fatal.
        store = _FakeEventStore()

        async def _boom(event):
            raise RuntimeError("stream down")

        board = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="e",
            response_id="e",
            publish=_boom,
        )
        entry = board.append("a", "t", "x")
        assert entry.seq == 1
        assert board.read()[0].content == "x"


class TestValkeyBoardBridge:
    """``_run`` must not hang the loop thread or leak a hung op past timeout."""

    def test_on_loop_thread_raises_instead_of_blocking(self, loop):
        board = ValkeyNotesBoard(
            _FakeEventStore(),
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="exec-1",
            response_id="exec-1",
        )

        async def _call_on_loop() -> BaseException | None:
            try:
                board.read()
            except BaseException as exc:  # noqa: BLE001 - capture for assert
                return exc
            return None

        # Well under the 10s op timeout: proves it raised rather than blocked.
        err = asyncio.run_coroutine_threadsafe(_call_on_loop(), loop).result(
            timeout=5.0
        )
        assert isinstance(err, RuntimeError)
        assert "event-loop thread" in str(err)

    def test_timeout_cancels_the_hung_store_op(self, loop, monkeypatch):
        from fangorn.entmoot.infrastructure.sandbox.sdk import notes as notes_module

        monkeypatch.setattr(notes_module, "_NOTES_OP_TIMEOUT_S", 0.05)
        cancelled = threading.Event()

        class _HangingStore(_FakeEventStore):
            async def zrangebyscore(self, key, min, max):  # noqa: A002
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    cancelled.set()
                    raise

        board = ValkeyNotesBoard(
            _HangingStore(),
            loop,
            workspace_id="ws-1",
            user_id="u1",
            session_id="exec-1",
            response_id="exec-1",
        )
        with pytest.raises(TimeoutError):
            board.read()
        assert cancelled.wait(timeout=2.0)

    def test_closed_loop_raises_a_clear_error(self):
        closed = asyncio.new_event_loop()
        closed.close()
        board = ValkeyNotesBoard(
            _FakeEventStore(),
            closed,
            workspace_id="ws-1",
            user_id="u1",
            session_id="exec-1",
            response_id="exec-1",
        )
        with pytest.raises(RuntimeError, match="notes board unavailable"):
            board.read()


class TestNotesNamespace:
    def test_write_attributes_to_author_and_reads_back(self):
        board = InMemoryNotesBoard()
        explorer = NotesNamespace(board, "data-explorer")
        trainer = NotesNamespace(board, "ml-trainer")

        ack = explorer.write("target", "vessel_type; 3 classes, imbalanced")
        assert ack == {"topic": "target", "author": "data-explorer", "seq": 1}

        # The trainer reads the explorer's note off the shared board.
        notes = trainer.read("target")
        assert notes[0]["author"] == "data-explorer"
        assert "imbalanced" in notes[0]["content"]

    def test_read_all_and_topics(self):
        board = InMemoryNotesBoard()
        ns = NotesNamespace(board, "orchestrator")
        ns.write("a", "1")
        ns.write("b", "2")
        assert {n["topic"] for n in ns.read()} == {"a", "b"}
        assert set(ns.topics()) == {"a", "b"}

    def test_write_rejects_empty_topic_or_content(self):
        ns = NotesNamespace(InMemoryNotesBoard(), "a")
        with pytest.raises(ValueError, match="topic"):
            ns.write("", "x")
        with pytest.raises(ValueError, match="content"):
            ns.write("t", "   ")

    def test_private_attrs_hidden_from_dir(self):
        ns = NotesNamespace(InMemoryNotesBoard(), "a")
        assert "_board" not in dir(ns)
        assert "write" in dir(ns)


class TestRegistryNotesScope:
    def test_notes_scope_requires_board(self):
        from unittest.mock import MagicMock

        with pytest.raises(ValueError, match="notes_board"):
            build_scoped_namespaces(["notes"], MagicMock())

    def test_notes_scope_builds_namespace_with_board(self):
        from unittest.mock import MagicMock

        ns = build_scoped_namespaces(
            ["notes"],
            MagicMock(),
            notes_board=InMemoryNotesBoard(),
            notes_author="ml-trainer",
        )
        assert "notes" in ns
        ns["notes"].write("t", "c")
        assert ns["notes"].read()[0]["author"] == "ml-trainer"


class TestABoardIsItsOwners:
    def test_a_colleague_on_the_same_session_id_reads_none_of_it(self, loop):
        store = _FakeEventStore()
        owners = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="owner",
            session_id="chat-1",
            response_id="t1",
        )
        owners.append("data-explorer", "target", "use vessel_type")

        colleagues = ValkeyNotesBoard(
            store,
            loop,
            workspace_id="ws-1",
            user_id="colleague",
            session_id="chat-1",
            response_id="t2",
        )

        assert colleagues.read() == []
        assert [n.content for n in owners.read()] == ["use vessel_type"]
