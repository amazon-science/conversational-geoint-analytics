"""Cross-turn persistence for the chat code-interpreter namespace.

The chat sandbox is a per-turn notebook: variables persist across
``execute_python`` cells within a turn but were discarded at turn end, so the
agent re-fetched / re-derived data every turn. This carries the LEAD agent's
user-defined variables ACROSS turns of the same chat session, so a follow-up
reuses the frames, models, and handles the prior turn built instead of
rebuilding them — faster (no re-load) and more reliable (no re-derivation).

Durable + cross-replica, because it has to be
---------------------------------------------
Entmoot runs multiple worker replicas pulling from a shared job stream with NO
session→replica affinity, so an in-process cache would only hit when the same
replica happened to serve consecutive turns (~1/N). The slice is instead stored
in Valkey keyed by ``(workspace_id, user_id, session_id)``: whichever replica serves the
next turn loads and rehydrates it, and it survives a worker restart / rollout.
Valkey's TTL bounds retention (no LRU bookkeeping to maintain).

Serialisation
-------------
The slice holds arbitrary Python the agent bound (scalars, DataFrames,
:class:`WorkspaceObject` handles), so we ``pickle`` it. ``ValkeyClient`` opens
with ``decode_responses=True`` (returns ``str``, never ``bytes``), so the pickle
bytes are base64-encoded to text — the repo's pattern for binary over a text
channel. Serialisation is **per-variable defensive**: a value that won't pickle
(open connection, lambda, live client) is dropped with a log so one bad variable
never sinks the snapshot, and a slice over the size cap keeps what fits and
records the names left out, so the next turn can tell the agent to rebuild them.

Handle rebinding (the crux)
---------------------------
A :class:`WorkspaceObject` binds the request-scoped :class:`SDKToolInvoker`
(event loop + gateway + auth) as a private attr — not picklable, and a dead loop
next turn regardless. So a handle's invoker is DETACHED before storage
(:func:`detach_invokers`, which both makes it serialisable and drops the dead
loop) and REBOUND to the new turn's invoker on seed (:func:`rebind_handles`), so
``obj.summarize()`` next turn drives the live loop.
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import TYPE_CHECKING, Any, Callable

import cloudpickle  # serialises notebook-defined functions/classes by value, not by ref

from fangorn.entmoot.infrastructure.sandbox.sdk.workspace_object import WorkspaceObject
from fangorn.entmoot.infrastructure.sandbox.session_key import SessionKey
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient
    from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker


# Default cap on one session's serialised slice. Beyond this, persisting every
# turn costs more than the rebuild it saves, so the largest variables are left
# out until the rest fits and the next turn is told which — the
# feature targets expensive-to-derive results, not bulk data (that lives in
# S3/catalog). Operator-tunable via ``chat_session_namespace_max_bytes``
# (EntmootConfig), threaded to the store; this is only the fallback default.
_DEFAULT_MAX_SERIALIZED_BYTES = 8 * 1024 * 1024  # 8 MiB

# Schema version prefixed to every stored blob. A blob whose prefix doesn't
# match the running code is treated as a miss (the turn rebuilds), which cleanly
# invalidates stale slices across a rolling deploy that changed the pickled
# shape (e.g. WorkspaceObject fields) — bump this when that shape changes.
_SCHEMA_VERSION = 1
_PREFIX = f"{_SCHEMA_VERSION}:"


def serialize_carried(
    variables: dict[str, Any],
    max_bytes: int = _DEFAULT_MAX_SERIALIZED_BYTES,
) -> tuple[str | None, list[str]]:
    """Serialise what of ``variables`` fits, and name what does not.

    Uses ``cloudpickle`` (not stdlib pickle) so notebook-defined functions and
    classes the agent wrote serialise by value and come back callable next turn.
    Fast path serialises the whole dict once. If that fails (an
    irreducibly-unserialisable value like a live DB connection) or the blob is
    over ``max_bytes``, it falls back to per-variable: unserialisable values are
    dropped, then the largest remaining values are dropped until the slice fits.

    Args:
        variables: The turn's user variables.
        max_bytes: Cap on the serialised slice.

    Returns:
        ``(text, not_carried)``: the versioned base64 blob (``None`` when nothing
        could be persisted) and the names left out of it, in the order given.
    """
    if not variables:
        return None, []
    try:
        blob = cloudpickle.dumps(variables)
    except Exception:  # noqa: BLE001 — fall back to per-variable filtering
        blob = None
    if blob is not None and len(blob) <= max_bytes:
        return _PREFIX + base64.b64encode(blob).decode("ascii"), []

    sizes: dict[str, int] = {}
    for name, value in variables.items():
        try:
            sizes[name] = len(cloudpickle.dumps(value))
        except Exception:  # noqa: BLE001 — any failure means "skip this var"
            logger.debug(
                "Session namespace: dropping unserialisable variable", name=name
            )
    # Drop the largest by their individual sizes until the sum fits, then pickle
    # the survivors once; only if that combined pickle is still over the cap
    # (shared references, framing) keep dropping the largest.
    kept = sorted(sizes, key=sizes.__getitem__)
    total = sum(sizes.values())
    while kept and total > max_bytes:
        total -= sizes[kept.pop()]
    while kept:
        keep = set(kept)
        candidate = {n: variables[n] for n in variables if n in keep}
        try:
            blob = cloudpickle.dumps(candidate)
        except Exception:  # noqa: BLE001 — treat as too big, drop the largest
            blob = None
        if blob is not None and len(blob) <= max_bytes:
            not_carried = [n for n in variables if n not in keep]
            logger.debug(
                "Session namespace: names not carried over",
                n_bytes=len(blob),
                cap=max_bytes,
                not_carried=not_carried,
            )
            return _PREFIX + base64.b64encode(blob).decode("ascii"), not_carried
        kept.pop()
    return None, list(variables)


def deserialize_variables(text: str) -> dict[str, Any] | None:
    """Inverse of :func:`serialize_carried`.

    Returns ``None`` for a blob written by an incompatible schema version (a
    stale slice from a prior deploy) so the caller rebuilds instead of loading a
    mismatched shape. Trusts the payload's bytes (we wrote them).
    """
    version, sep, payload = text.partition(":")
    if not sep or f"{version}:" != _PREFIX:
        logger.debug("Session namespace: schema version mismatch (rebuild)")
        return None
    blob = base64.b64decode(payload)
    # nosec B301 -- the blob is one its owner's own earlier turn serialised: the
    # key carries the owner, and POST /executions admits only the owner's turns.
    # A crafted blob can therefore only run code in its owner's own later turn,
    # which that owner's cell code can already do in this worker.
    return cloudpickle.loads(blob)  # nosec B301


def _visit_workspace_objects(
    variables: dict[str, Any],
    fn: Callable[[Any], None],
) -> None:
    """Apply ``fn`` to every WorkspaceObject at the top level or one level in.

    Handles land either bound to a name (``hot = data.query(...)``), grouped in a
    small list/dict the agent built (``layers = [a, b]``), or riding on a
    ``sql()`` result DataFrame's ``.attrs['dataset']`` (``df = analytics.sql(...)``
    — the handle that makes the frame chainable/trainable). One level of nesting
    covers the realistic cases without a deep recursive walk over arbitrary user
    objects.

    The ``.attrs['dataset']`` case is essential: without it a carried sql()-result
    frame would cloudpickle a still-live-invoker-bound handle (the RLock crash) on
    snapshot, and its handle would never be rebound on seed (a dead event loop
    next turn). ``.attrs`` is duck-typed (a mapping) so we don't import pandas
    here — matching how ``coerce_ref`` reaches the same handle.
    """

    def visit_one(value: Any) -> None:
        if isinstance(value, WorkspaceObject):
            fn(value)
            return
        # A sql() result DataFrame carries its persisted handle on
        # ``.attrs['dataset']`` — reach it so detach/rebind covers it too.
        attrs = getattr(value, "attrs", None)
        if isinstance(attrs, dict):
            handle = attrs.get("dataset")
            if isinstance(handle, WorkspaceObject):
                fn(handle)

    for value in variables.values():
        visit_one(value)
        if isinstance(value, (list, tuple, set)):
            for item in value:
                visit_one(item)
        elif isinstance(value, dict):
            for item in value.values():
                visit_one(item)


def detach_invokers(variables: dict[str, Any]) -> None:
    """Null out the request-scoped invoker on any handle (in place).

    Called before storage: the invoker holds a live event loop (not picklable)
    and would be a dead loop next turn anyway. The handle keeps all its data;
    only the machinery is dropped, reattached by :func:`rebind_handles` on seed.
    """
    _visit_workspace_objects(variables, lambda obj: setattr(obj, "_invoker", None))


def rebind_handles(
    variables: dict[str, Any],
    invoker: "SDKToolInvoker | None",
) -> None:
    """Rebind carried handles to the CURRENT turn's invoker (in place).

    Called on seed so chaining (``obj.summarize()``) drives the live event loop
    + gateway for this turn. A None invoker leaves handles detached (data-only)
    — safe: a chaining attempt then fails loudly rather than hanging.
    """
    if invoker is None:
        return
    _visit_workspace_objects(variables, lambda obj: setattr(obj, "_invoker", invoker))


class SessionNamespaceStore:
    """Durable, cross-replica store of a chat session's carried variables.

    Keyed by ``(workspace_id, user_id, session_id)``, each part escaped, so one
    user's slice is never another's whatever ids a caller sends. Only the
    owner's turns reach it: ``POST /executions`` admits a turn only on a chat
    the caller owns, and no other path puts a chat job on the queue. The slice
    is pickled + base64'd and
    written to Valkey with a TTL refreshed on each write (idle expiry). Any
    replica serving the next turn rehydrates it, so reuse doesn't depend on
    hitting the same replica and survives restarts. Best-effort throughout: any
    Valkey / deserialisation failure degrades to ``None`` / no-op so the turn
    just rebuilds — persistence is an optimisation, never a turn-failing
    dependency.
    """

    def __init__(
        self,
        valkey: "ValkeyClient",
        ttl_s: int,
        max_bytes: int = _DEFAULT_MAX_SERIALIZED_BYTES,
    ) -> None:
        """
        Args:
            valkey: The worker's initialised ValkeyClient (keys auto-prefixed).
            ttl_s: Key TTL in seconds, refreshed on every write. A session idle
                longer than this expires and its next turn rebuilds.
            max_bytes: Serialised-slice size cap; over it the largest
                variables are left out and the next turn's prompt names them for
                rebuild. Operator-tunable via EntmootConfig.
        """
        self._valkey = valkey
        self._ttl_s = int(ttl_s)
        self._max_bytes = int(max_bytes)

    @staticmethod
    def _redis_key(key: SessionKey) -> str:
        return f"chat:session_ns:{key.suffix()}"

    @staticmethod
    def _dropped_key(key: SessionKey) -> str:
        return f"chat:session_ns_dropped:{key.suffix()}"

    async def get_not_carried(self, key: SessionKey) -> list[str]:
        """Names the last snapshot could not carry over (empty on a miss)."""
        try:
            text = await self._valkey.get(self._dropped_key(key))
            names = json.loads(text) if text else []
        except Exception:  # noqa: BLE001 — a miss just means "no note"
            return []
        return [n for n in names if isinstance(n, str)]

    async def get(self, key: SessionKey) -> dict[str, Any] | None:
        """Load + deserialise a session's carried variables, or None on a miss."""
        try:
            text = await self._valkey.get(self._redis_key(key))
        except Exception:  # noqa: BLE001 — a load miss must fall back to rebuild
            logger.debug(
                "Session namespace: Valkey get failed (rebuild)",
                workspace_id=key.workspace_id,
                session_id=key.session_id,
            )
            return None
        if not text:
            return None
        try:
            # cloudpickle + base64 is CPU-bound and the slice can be multi-MB, so
            # run it off the worker's shared event loop (matching the sandbox
            # execute() / Bedrock run_in_executor pattern) — a big blob mustn't
            # stall other in-flight turns' streaming. None here = a schema-version
            # mismatch (stale blob) — a clean miss.
            return await asyncio.to_thread(deserialize_variables, text)
        except Exception:  # noqa: BLE001 — corrupt blob → rebuild
            logger.debug(
                "Session namespace: deserialize failed (rebuild)",
                workspace_id=key.workspace_id,
                session_id=key.session_id,
            )
            return None

    async def put(
        self,
        key: SessionKey,
        variables: dict[str, Any],
        prior_not_carried: list[str] | None = None,
    ) -> None:
        """Serialise + store a session's variables under a refreshed TTL.

        The stored slice always reflects THIS turn: names that do not fit (too
        big, or unserialisable) are left out and recorded, and any older snapshot
        is replaced or deleted, so a later turn never sees an older value under a
        current name.

        Args:
            key: The session.
            variables: This turn's user variables.
            prior_not_carried: Names the previous turn left out; any this turn
                did not rebind stay recorded, since they are still undefined.
        """
        redis_key = self._redis_key(key)
        if not variables:
            await self._safe_delete(redis_key)
            if prior_not_carried:
                try:
                    await self._valkey.put(
                        self._dropped_key(key),
                        json.dumps(prior_not_carried),
                        ttl=self._ttl_s,
                    )
                except Exception:  # noqa: BLE001 — best-effort
                    await self._safe_delete(self._dropped_key(key))
            else:
                await self._safe_delete(self._dropped_key(key))
            return
        # Serialise off the shared event loop (see get()): a multi-MB cloudpickle
        # would otherwise block every concurrent turn on this worker.
        text, not_carried = await asyncio.to_thread(
            serialize_carried, variables, self._max_bytes
        )
        not_carried = not_carried + [
            n
            for n in prior_not_carried or []
            if n not in variables and n not in not_carried
        ]
        try:
            if text is None:
                await self._valkey.delete(redis_key)
            else:
                await self._valkey.put(redis_key, text, ttl=self._ttl_s)
            if not_carried:
                await self._valkey.put(
                    self._dropped_key(key), json.dumps(not_carried), ttl=self._ttl_s
                )
            else:
                await self._valkey.delete(self._dropped_key(key))
            logger.debug(
                "Session namespace persisted to Valkey",
                workspace_id=key.workspace_id,
                session_id=key.session_id,
                n_bytes=len(text or ""),
                not_carried=len(not_carried),
            )
        except Exception:  # noqa: BLE001 — persistence is best-effort
            logger.debug(
                "Session namespace: Valkey write failed (non-fatal)",
                workspace_id=key.workspace_id,
                session_id=key.session_id,
            )
            # The write failed, so the old slice may still be there; drop it
            # rather than let it pass as this turn's state.
            await self._safe_delete(redis_key)
            await self._safe_delete(self._dropped_key(key))

    async def discard(self, key: SessionKey) -> None:
        """Forget a session's carried variables (e.g. on explicit reset)."""
        await self._safe_delete(self._redis_key(key))
        await self._safe_delete(self._dropped_key(key))

    async def _safe_delete(self, redis_key: str) -> None:
        try:
            await self._valkey.delete(redis_key)
        except Exception:  # noqa: BLE001 — best-effort cleanup
            logger.debug("Session namespace: Valkey delete failed", key=redis_key)


__all__ = [
    "SessionNamespaceStore",
    "deserialize_variables",
    "detach_invokers",
    "rebind_handles",
    "serialize_carried",
]
