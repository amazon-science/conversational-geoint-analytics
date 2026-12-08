"""Tests for PostgresAuditStore.record_decision_background.

The method exists for two guarantees, and both fail silently: a fire-and-forget
task must not be garbage-collected before it runs, and anything that escapes
`record_decision`'s own error handling must not vanish. Neither is exercised by
the route tests — those assert against a mock that succeeds.
"""

import asyncio
import gc
from unittest.mock import AsyncMock, MagicMock

from fangorn.warden.audit.store import PostgresAuditStore


def _store() -> PostgresAuditStore:
    return PostgresAuditStore(MagicMock())


async def test_task_survives_a_collection_while_pending() -> None:
    """asyncio holds only a weak reference — the store must hold a strong one.

    Without it a bare create_task can be collected before it runs, which is how an
    audit row goes missing under load.
    """
    store = _store()
    ran: list[str] = []

    async def slow_write(**_kwargs: object) -> None:
        await asyncio.sleep(0.01)
        ran.append("wrote")

    store.record_decision = slow_write  # type: ignore[method-assign]
    store.record_decision_background(principal_id="u1", decision="allowed")

    assert len(store._pending) == 1, "task is not strongly referenced"
    gc.collect()  # would reap the task if nothing held it

    await asyncio.wait_for(asyncio.gather(*list(store._pending)), timeout=5)
    assert ran == ["wrote"]


async def test_pending_set_drains_on_completion() -> None:
    """The set is a GC guard, not a leak — it must empty as writes finish."""
    store = _store()
    store.record_decision = AsyncMock()  # type: ignore[method-assign]

    store.record_decision_background(principal_id="u1", decision="allowed")
    await asyncio.sleep(0.05)

    assert store._pending == set()
    store.record_decision.assert_awaited_once_with(
        principal_id="u1", decision="allowed"
    )


async def test_escaped_exception_is_logged(caplog) -> None:
    """`record_decision` swallows its own errors, so this is the backstop path."""
    import logging

    from fangorn.heartwood.logging import logger

    store = _store()

    async def boom(**_kwargs: object) -> None:
        raise RuntimeError("escaped the handler")

    store.record_decision = boom  # type: ignore[method-assign]

    handler_id = logger.add(
        lambda m: logging.getLogger("fangorn.warden.audit.store").error(
            m.record["message"]
        ),
        level="ERROR",
    )
    try:
        with caplog.at_level(logging.ERROR):
            store.record_decision_background(principal_id="u1", decision="allowed")
            await asyncio.sleep(0.05)
    finally:
        logger.remove(handler_id)

    # Assert the phrase only this callback emits. Matching the exception text alone
    # is vacuous: with the callback removed, asyncio logs "Task exception was never
    # retrieved" to the `asyncio` logger at ERROR, which caplog also captures — so
    # "escaped the handler" appears either way.
    assert "raised outside record_decision" in caplog.text
    assert "escaped the handler" in caplog.text
    assert store._pending == set()


async def test_cancelled_write_does_not_raise_inside_the_callback() -> None:
    """A cancelled task has no exception to retrieve — asking re-raises.

    Without the `if task.cancelled(): return` guard, `task.exception()` raises
    inside the done callback. asyncio swallows that and routes it to the loop's
    exception handler, so nothing propagates either way — the guard's actual effect
    is that the handler is never invoked. Asserting only "the task was cancelled"
    would pass with the guard removed, so this pins the handler instead.
    """
    store = _store()

    async def forever(**_kwargs: object) -> None:
        await asyncio.sleep(3600)

    store.record_decision = forever  # type: ignore[method-assign]

    loop = asyncio.get_running_loop()
    handler_calls: list[dict] = []
    loop.set_exception_handler(lambda _loop, ctx: handler_calls.append(ctx))
    try:
        store.record_decision_background(principal_id="u1", decision="allowed")
        pending = next(iter(store._pending))
        pending.cancel()
        await asyncio.sleep(0.05)
    finally:
        loop.set_exception_handler(None)

    assert pending.cancelled()
    assert store._pending == set()
    assert not handler_calls, (
        f"the done callback raised into the loop's exception handler: {handler_calls}"
    )
