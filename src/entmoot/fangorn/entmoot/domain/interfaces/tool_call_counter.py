"""Port for the shared counter behind the per-user tool-call rate limit."""

from typing import Protocol


class IToolCallCounter(Protocol):
    """Counts events per key across every worker replica."""

    async def increment(self, key: str, *, ttl_seconds: int) -> int:
        """Atomically add one to ``key``, expiring it ``ttl_seconds`` later.

        Args:
            key: Counter key (one per principal per window).
            ttl_seconds: Lifetime of the key, so old windows clean themselves up.

        Returns:
            The count after this increment.
        """
        ...


__all__ = ["IToolCallCounter"]
