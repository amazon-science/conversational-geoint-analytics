"""SDK ``notes`` namespace — a shared, durable research scratchpad.

A lead agent plus its spawned workers each run in an isolated notebook sandbox.
They cannot see each other's variables, so without a shared channel the only way
findings flow between them is the lead's terse spawn goal (down) and a worker's
final summary (up). That is lossy: an explorer's column-level findings, a
labeler's class distribution, a trainer's holdout metrics — the detail good
science is built on — get compressed away.

``notes`` is that shared channel: a board every agent can append to and read,
attributed by author role.

Durability: the production board (:class:`ValkeyNotesBoard`) is keyed in Valkey
by ``(workspace_id, user_id, session_id)``, each part escaped, so notes survive a
worker process cycling and outlive a single turn: a multi-turn investigation
keeps one board, and a finding recorded while training a model is still there
when the user follows up. The key matches the two sibling session stores
(``chat:session_ns``, ``chat:session_execs``), so whatever session id a caller
sends, it cannot reach another user's or another workspace's board.
:class:`InMemoryNotesBoard` is a process-local equivalent for tests and
non-durable callers.

Entries are immutable and ordered by a monotonic sequence, so reads are
most-recent-last and an agent sees the latest state of a topic.
"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    run_on_loop,
)
from fangorn.entmoot.infrastructure.sandbox.session_key import SessionKey
from fangorn.heartwood.logging import logger
from fangorn.heartwood.streaming.events import NoteEvent

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fangorn.heartwood.streaming.events import BaseEvent
    from fangorn.heartwood.streaming.protocols import IEventStore

    PublishFn = Callable[[BaseEvent], Awaitable[None]]

_NOTES_TTL_S = 7 * 24 * 3600
# Bridge timeout for a single Valkey note op from a sandbox thread.
_NOTES_OP_TIMEOUT_S = 10.0


@dataclass
class NoteEntry:
    """One immutable note appended to the board."""

    author: str
    topic: str
    content: str
    seq: int


class NotesBoard(Protocol):
    """Backing store for the shared research board, shared across an agent team.

    Two implementations: :class:`InMemoryNotesBoard` (process-local, tests) and
    :class:`ValkeyNotesBoard` (durable, workspace-scoped). Both are called from
    sandbox worker threads, so implementations must be thread-safe.
    """

    def append(self, author: str, topic: str, content: str) -> NoteEntry: ...

    def read(self, topic: str | None = None) -> list[NoteEntry]: ...

    def topics(self) -> list[str]: ...


@dataclass
class InMemoryNotesBoard:
    """Process-local, thread-safe board. For tests and non-durable callers."""

    _entries: list[NoteEntry] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _seq: int = 0

    def append(self, author: str, topic: str, content: str) -> NoteEntry:
        with self._lock:
            self._seq += 1
            entry = NoteEntry(
                author=author, topic=topic.strip(), content=content, seq=self._seq
            )
            self._entries.append(entry)
            return entry

    def read(self, topic: str | None = None) -> list[NoteEntry]:
        with self._lock:
            if topic is None:
                return list(self._entries)
            key = topic.strip().lower()
            return [e for e in self._entries if e.topic.lower() == key]

    def topics(self) -> list[str]:
        with self._lock:
            seen: dict[str, None] = {}
            for e in self._entries:
                seen.setdefault(e.topic, None)
            return list(seen)


class ValkeyNotesBoard:
    """Durable board backed by a Valkey sorted set, one per conversation.

    Sandbox code runs in ThreadPoolExecutor threads; Valkey ops are async on
    the main loop. Like :class:`SDKToolInvoker`, this bridges thread → loop via
    ``run_coroutine_threadsafe``. The store is any :class:`IEventStore` (the
    caller's ``buffer.store``), reusing its ``zadd``/``zrangebyscore``/``incr``/
    ``expire`` primitives — the same ones the event buffer uses — so notes get
    durability for free without a new client dependency.

    The board's identity is ``(workspace_id, user_id, session_id)``, so one
    conversation shares one board across turns, and it is its owner's; ``response_id`` is the stream each
    :class:`NoteEvent` is published on, which is per-turn. They differ, and
    conflating them would scope the board to a single turn.
    """

    def __init__(
        self,
        store: "IEventStore",
        loop: asyncio.AbstractEventLoop,
        *,
        workspace_id: str,
        user_id: str,
        session_id: str,
        response_id: str,
        ttl_s: int = _NOTES_TTL_S,
        publish: "PublishFn | None" = None,
    ) -> None:
        self._store = store
        self._loop = loop
        self._response_id = response_id
        board = SessionKey(
            workspace_id=workspace_id, user_id=user_id, session_id=session_id
        ).suffix()
        self._key = f"notes:{board}"
        self._seq_key = f"notes:{board}:seq"
        self._ttl_s = ttl_s
        # the source of truth either way).
        self._publish = publish

    def _run(self, coro: Any) -> Any:
        """Run an async store op from a sandbox thread, block for the result.

        Workers run in thread-pool threads that aren't joined on shutdown
        (``pool.shutdown(wait=False)``), so sandbox code can still call notes
        after the run is cancelled and the loop is torn down. ``run_on_loop``
        turns that into a clear RuntimeError the worker can surface, refuses the
        loop's own thread, and cancels the op on timeout.
        """
        return run_on_loop(
            self._loop, coro, timeout=_NOTES_OP_TIMEOUT_S, operation="notes board"
        )

    def append(self, author: str, topic: str, content: str) -> NoteEntry:
        async def _op() -> NoteEntry:
            # incr gives a monotonic, gap-free sequence even across concurrent
            seq = await self._store.incr(self._seq_key)
            entry = NoteEntry(
                author=author, topic=topic.strip(), content=content, seq=seq
            )
            await self._store.zadd(self._key, {json.dumps(entry.__dict__): seq})
            await self._store.expire(self._key, self._ttl_s)
            await self._store.expire(self._seq_key, self._ttl_s)
            # Mirror onto the event stream after the durable write succeeds, so a
            # UI tails notes live. Best-effort: a publish failure must not fail
            # the note (the ZSET is the source of truth).
            if self._publish is not None:
                try:
                    await self._publish(
                        NoteEvent(
                            response_id=self._response_id,
                            author=entry.author,
                            topic=entry.topic,
                            content=entry.content,
                            note_seq=entry.seq,
                        )
                    )
                except Exception as e:  # noqa: BLE001 — note already persisted
                    logger.warning(f"notes: NoteEvent publish failed (non-fatal): {e}")
            return entry

        return self._run(_op())

    def read(self, topic: str | None = None) -> list[NoteEntry]:
        async def _op() -> list[NoteEntry]:
            raw = await self._store.zrangebyscore(self._key, "-inf", "+inf")
            entries: list[NoteEntry] = []
            for item in raw:
                if isinstance(item, bytes):
                    item = item.decode("utf-8")
                try:
                    entries.append(NoteEntry(**json.loads(item)))
                except (json.JSONDecodeError, TypeError) as e:
                    logger.warning(f"notes: skipping unparseable entry: {e}")
            return entries

        entries = self._run(_op())
        if topic is None:
            return entries
        key = topic.strip().lower()
        return [e for e in entries if e.topic.lower() == key]

    def topics(self) -> list[str]:
        seen: dict[str, None] = {}
        for e in self.read():
            seen.setdefault(e.topic, None)
        return list(seen)


class NotesNamespace(SandboxNamespace):
    """SDK ``notes.*`` — append to / read the shared research board.

    Each agent is handed its own NotesNamespace bound to (a) the one shared
    board and (b) the agent's own role, used to attribute everything it writes.
    Reads see every agent's notes.
    """

    def __init__(self, board: NotesBoard, author: str) -> None:
        self._board = board
        self._author = author or "agent"

    def write(self, topic: str, content: str) -> dict[str, Any]:
        """Record an observation on the shared board for other agents to read.

        Use this to hand findings to siblings and the lead — e.g. a recommended
        target column and why, a class imbalance to watch, a leakage risk, a
        holdout metric, a dataset_id you produced. Be specific and quantitative;
        another agent should be able to act on the note without re-deriving it.

        Args:
            topic: Short slug grouping related notes (e.g. "target",
                "data-quality", "rf-results"). Agents read by topic.
            content: The observation, in plain text. Include numbers.

        Returns:
            ``{"topic", "author", "seq"}`` acknowledging the write.
        """
        if not isinstance(topic, str) or not topic.strip():
            raise ValueError("notes.write: 'topic' must be a non-empty string.")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("notes.write: 'content' must be a non-empty string.")
        entry = self._board.append(self._author, topic, content)
        return {"topic": entry.topic, "author": entry.author, "seq": entry.seq}

    def read(self, topic: str | None = None) -> list[dict[str, Any]]:
        """Read notes from the shared board, oldest first.

        Args:
            topic: If given, only notes under this topic; otherwise all notes.

        Returns:
            List of ``{"author", "topic", "content", "seq"}`` in write order.
        """
        return [
            {
                "author": e.author,
                "topic": e.topic,
                "content": e.content,
                "seq": e.seq,
            }
            for e in self._board.read(topic)
        ]

    def topics(self) -> list[str]:
        """List the distinct topics that have notes, in first-seen order."""
        return self._board.topics()
