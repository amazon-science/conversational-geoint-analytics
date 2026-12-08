"""``PostgresLineageStore`` caps concurrent lineage traversals.

Metadata, lineage and the gateway registry share one xylem pool, a deep
``get_lineage_for_dataset`` can hold a connection for its whole command timeout,
and no ``pool.acquire()`` call site has a timeout. Without a cap, a handful of
lineage panels could take every connection and stall unrelated tool calls
behind them, past Envoy's upstream timeout. The cap bounds lineage's share; a
traversal that cannot get a slot within a short wait is refused.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.xylem.domain.exceptions import LineageBusyError
from fangorn.xylem.infrastructure.persistence.lineage_queries import (
    DEFAULT_MAX_CONCURRENT_TRAVERSALS,
    PostgresLineageStore,
)


def _blocking_pool() -> tuple[MagicMock, asyncio.Event, list[int]]:
    """A pool whose connections block in ``fetch`` until ``release`` is set;
    ``held`` tracks how many connections are checked out."""
    release = asyncio.Event()
    held = [0]
    peak = [0]

    async def _fetch(*_args, **_kwargs):
        await release.wait()
        return []

    class _Acquire:
        async def __aenter__(self):
            held[0] += 1
            peak[0] = max(peak[0], held[0])
            conn = MagicMock()
            conn.fetch = AsyncMock(side_effect=_fetch)
            return conn

        async def __aexit__(self, *exc):
            held[0] -= 1
            return False

    pool = MagicMock()
    pool.acquire.side_effect = lambda *a, **k: _Acquire()
    return pool, release, peak


class TestTraversalCap:
    async def test_at_most_the_cap_holds_a_connection(self):
        pool, release, peak = _blocking_pool()
        store = PostgresLineageStore(
            pool, max_concurrent_traversals=2, traversal_wait_seconds=5
        )

        calls = [
            asyncio.create_task(store.get_lineage_for_dataset(["ws"], f"ds-{i}"))
            for i in range(5)
        ]
        await asyncio.sleep(0.05)
        assert peak[0] == 2
        release.set()

        assert await asyncio.gather(*calls) == [([], [])] * 5
        assert peak[0] == 2

    async def test_a_traversal_that_finds_no_slot_is_refused(self):
        pool, release, _ = _blocking_pool()
        store = PostgresLineageStore(
            pool, max_concurrent_traversals=1, traversal_wait_seconds=0.05
        )
        first = asyncio.create_task(store.get_lineage_for_dataset(["ws"], "ds-1"))
        await asyncio.sleep(0.01)

        with pytest.raises(LineageBusyError):
            await store.get_lineage_for_dataset(["ws"], "ds-2")

        release.set()
        assert await first == ([], [])
        # The slot came back: the next traversal runs.
        assert await store.get_lineage_for_dataset(["ws"], "ds-3") == ([], [])

    async def test_a_failed_traversal_gives_its_slot_back(self):
        pool = MagicMock()
        pool.acquire.side_effect = TimeoutError()
        store = PostgresLineageStore(
            pool, max_concurrent_traversals=1, traversal_wait_seconds=0.05
        )

        for _ in range(3):
            with pytest.raises(TimeoutError):
                await store.get_lineage_for_dataset(["ws"], "ds-1")

    def test_the_default_leaves_most_of_the_pool_to_the_gateway(self):
        from fangorn.heartwood.models.xylem import XylemConfig

        pool_size = XylemConfig.model_fields["postgres_pool_size"].default
        cap = XylemConfig.model_fields["lineage_max_concurrent_traversals"].default

        assert cap == DEFAULT_MAX_CONCURRENT_TRAVERSALS
        assert cap < pool_size // 2

    def test_a_cap_below_one_is_rejected(self):
        with pytest.raises(ValueError):
            PostgresLineageStore(MagicMock(), max_concurrent_traversals=0)
