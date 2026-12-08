"""A build's result, stored on its execution hash."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fangorn.entmoot.application.lifecycle import ExecutionLifecycle
from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.entmoot.domain.models.build import BuildCompleted, BuildFailed

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import IKeyValueStore

RESULT_FIELD = "build_result"
_ENDED_KEY = "exec:{build_id}:ended"
# Outlives the execution hash, whose longest TTL is a week.
_ENDED_TTL_S = 7 * 24 * 3600


async def build_has_ended(valkey: IKeyValueStore, build_id: str) -> bool:
    """Whether the build's outcome is claimed or already terminal."""
    if await valkey.exists(_ENDED_KEY.format(build_id=build_id)):
        return True
    return (await ExecutionLifecycle.from_hash(valkey, build_id)).is_terminal


async def record_result(
    valkey: IKeyValueStore,
    lifecycle: ExecutionLifecycle,
    result: BuildCompleted | BuildFailed,
    *,
    duration_ms: int,
) -> bool:
    """Store ``result`` and move the build to its terminal status.

    A build that has already ended keeps the outcome it was given, so a status
    reported to an agent is never reversed. Concurrent writers, such as a worker
    finishing while a poller settles the build as lost, race to claim the end
    and only the winner writes. The result is written before the status, so a
    reader that sees a terminal status always finds the result beside it. A
    registered capability is recorded as completed even when a cancel arrived
    too late to stop it, since the capability exists.

    Returns:
        False if the build had already ended and nothing was recorded.
    """
    build_id = lifecycle.execution_id
    if await build_has_ended(valkey, build_id):
        return False
    claimed = await valkey.set_if_absent(
        _ENDED_KEY.format(build_id=build_id), result.outcome, ttl=_ENDED_TTL_S
    )
    if not claimed:
        return False
    await valkey.hset(lifecycle.hash_key, {RESULT_FIELD: result.model_dump_json()})
    if isinstance(result, BuildCompleted):
        await lifecycle.complete(
            duration_ms=duration_ms,
            output_summary=f"Registered capability {result.capability_name}",
        )
    elif await lifecycle.is_cancelled():
        if lifecycle.status is not ExecutionStatus.CANCELLING:
            await lifecycle.request_cancel()
        await lifecycle.complete(duration_ms=duration_ms)
    else:
        await lifecycle.fail(
            f"{result.stage.value}: {result.error}", duration_ms=duration_ms
        )
    await lifecycle.cleanup()
    return True


__all__ = ["RESULT_FIELD", "build_has_ended", "record_result"]
