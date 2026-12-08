"""One in-flight capability build per chat session."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import IKeyValueStore

_KEY = "automl:inflight:{workspace_id}:{session_id}"


class BuildSessionLock:
    """A session's claim on its one in-flight build, from submit to a terminal state.

    The workspace is part of the key so a client-supplied session id cannot
    reach another workspace's lock.
    """

    def __init__(
        self, valkey: IKeyValueStore, workspace_id: str, session_id: str
    ) -> None:
        self._valkey = valkey
        self._key = _KEY.format(
            workspace_id=workspace_id, session_id=quote(session_id, safe="")
        )

    async def acquire(self, build_id: str, *, ttl_s: int) -> bool:
        """Claim the session for ``build_id``. False if another build holds it.

        The TTL frees a session whose build never reached a terminal state.
        """
        return await self._valkey.set_if_absent(self._key, build_id, ttl=ttl_s)

    async def holder(self) -> str | None:
        """The build id holding the session, if any."""
        return await self._valkey.get(self._key)

    async def release(self, build_id: str) -> None:
        """Free the session, unless a newer build already holds it."""
        if await self._valkey.get(self._key) == build_id:
            await self._valkey.delete(self._key)


__all__ = ["BuildSessionLock"]
