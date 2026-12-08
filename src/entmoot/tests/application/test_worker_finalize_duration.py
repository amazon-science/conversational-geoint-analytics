"""WorkerLoop._finalize — the fallback terminal carries the run duration.

A run that ends without its own terminal (e.g. the job timeout) gets one from
``_finalize``. persistence reads ``duration_ms`` off that terminal and defaults
to 0, so the Postgres record must receive the same duration the hash does.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.application.buffer import EventBuffer
from fangorn.entmoot.application.worker import WorkerLoop
from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.heartwood.streaming.events import BaseEvent, ResponseEndEvent


@pytest.fixture
def lifecycle() -> MagicMock:
    """Lifecycle that is not cancelled and resolves to FAILED."""

    async def resolve_to_failed(*_args, announce=None, **_kwargs) -> None:
        if announce is not None:
            await announce(ExecutionStatus.FAILED)

    lc = MagicMock()
    lc.is_cancelled = AsyncMock(return_value=False)
    lc.resolve_final = AsyncMock(side_effect=resolve_to_failed)
    lc.cleanup = AsyncMock()
    return lc


class TestFinalizeFallbackTerminal:
    @pytest.mark.asyncio
    async def test_fallback_terminal_carries_duration(self, lifecycle):
        events: list[BaseEvent] = []

        async def _persist(event: BaseEvent) -> None:
            events.append(event)

        buffer = EventBuffer(store=AsyncMock(), persistence=_persist)

        await WorkerLoop._finalize(
            lifecycle, buffer, "resp-1", "Job timed out", duration_ms=4321
        )

        ends = [e for e in events if isinstance(e, ResponseEndEvent)]
        assert len(ends) == 1
        assert ends[0].metadata["duration_ms"] == 4321
        assert lifecycle.resolve_final.await_args.kwargs["duration_ms"] == 4321
