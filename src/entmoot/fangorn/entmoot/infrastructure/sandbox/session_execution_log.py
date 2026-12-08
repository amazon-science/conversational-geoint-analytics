"""Durable per-session log of a chat's execution ids (for session lineage).

Artifact lineage is session-scoped: an artifact credits the data the
conversation actually read, not just the turn it was saved in. Xylem records
those reads keyed by ``execution_id`` (per-turn), so to span the session
entmoot must hand Xylem *every* execution id of the conversation. But
``session_id`` never reaches Xylem (it stops at the entmoot worker boundary),
and neither the execution-record nor the message store can be queried by session
today — so entmoot keeps the mapping itself.

This is that mapping: a small, append-only Valkey list keyed
``(workspace_id, user_id, session_id)``. It is deliberately SEPARATE from the
session-namespace store — that one carries pickled sandbox variables and is
best-effort (skipped when the slice is empty or over its size cap), which is
fine for a rebuild optimization but wrong for provenance. This store holds only
short id strings, so it never hits that skip path.

Best-effort throughout: a Valkey miss/failure degrades to an empty list (the
save falls back to this-turn-only lineage), never a turn-failing dependency.
"""

from __future__ import annotations

import json

from fangorn.entmoot.infrastructure.sandbox.session_key import SessionKey
from fangorn.heartwood.logging import logger

# Cap the retained ids so a very long conversation can't grow the record without
# bound. Newest ids are kept — the recent turns are the ones whose consumed
# datasets a fresh artifact most likely draws on, and Xylem dedupes anyway.
_MAX_EXECUTION_IDS = 200


class SessionExecutionLog:
    """Append-only record of a chat session's execution ids, in Valkey.

    Keyed ``(workspace_id, user_id, session_id)`` and TTL-refreshed on each
    append so it expires alongside an idle conversation. Holds only id strings — never the
    heavy, droppable state the namespace store carries.
    """

    def __init__(self, valkey: "object", ttl_s: int) -> None:
        """
        Args:
            valkey: The worker's initialised ValkeyClient (keys auto-prefixed).
            ttl_s: Key TTL in seconds, refreshed on every append.
        """
        self._valkey = valkey
        self._ttl_s = int(ttl_s)

    @staticmethod
    def _redis_key(key: SessionKey) -> str:
        return f"chat:session_execs:{key.suffix()}"

    async def record(self, key: SessionKey, execution_id: str) -> None:
        """Append this turn's execution id to the session's log (idempotent).

        Reads the current list, adds ``execution_id`` if absent (preserving
        first-seen order), caps the tail, and rewrites under a refreshed TTL.
        Best-effort: a Valkey failure is logged and swallowed.
        """
        if not execution_id:
            return
        redis_key = self._redis_key(key)
        try:
            existing = await self.list(key)
            if execution_id in existing:
                # Already logged (e.g. a retried turn) — just refresh the TTL.
                await self._valkey.put(redis_key, json.dumps(existing), ttl=self._ttl_s)
                return
            merged = [*existing, execution_id][-_MAX_EXECUTION_IDS:]
            await self._valkey.put(redis_key, json.dumps(merged), ttl=self._ttl_s)
        except Exception:  # noqa: BLE001 — provenance bookkeeping is best-effort
            logger.debug(
                "Session execution log: record failed (non-fatal)",
                workspace_id=key.workspace_id,
                session_id=key.session_id,
            )

    async def list(self, key: SessionKey) -> list[str]:
        """Return the session's recorded execution ids, or [] on a miss/failure."""
        try:
            raw = await self._valkey.get(self._redis_key(key))
        except Exception:  # noqa: BLE001 — a load miss falls back to per-turn scope
            logger.debug(
                "Session execution log: get failed (per-turn fallback)",
                workspace_id=key.workspace_id,
                session_id=key.session_id,
            )
            return []
        if not raw:
            return []
        try:
            value = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
        return (
            [e for e in value if isinstance(e, str)] if isinstance(value, list) else []
        )


__all__ = ["SessionExecutionLog"]
