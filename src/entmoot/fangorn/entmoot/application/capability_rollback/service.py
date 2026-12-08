"""Queues a capability rollback for the worker fleet."""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry import propagate

from fangorn.entmoot.application.job_handoff import (
    JOB_STREAM,
    job_fields,
    stash_auth_token,
)
from fangorn.entmoot.application.lifecycle import ExecutionLifecycle
from fangorn.entmoot.domain.models.capability_rollback import (
    ROLLBACK_EXECUTION_TYPE,
    CapabilityRollbackJobPayload,
    CapabilityRollbackRequest,
)
from fangorn.entmoot.utils import nanoid
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import IKeyValueStore
    from fangorn.heartwood.utils.context import RequestContext


async def enqueue_rollback(
    valkey: IKeyValueStore,
    context: RequestContext,
    capability_name: str,
    request: CapabilityRollbackRequest,
) -> str:
    """Queue a rollback as an execution the caller can poll.

    The caller must already be authorized: this only records the execution and
    hands the job, with the caller's token stashed for it, to the worker.

    Args:
        valkey: Store holding execution hashes and the job stream.
        context: The authorized caller.
        capability_name: The capability to roll back.
        request: The version to restore and why.

    Returns:
        The rollback's execution id.
    """
    execution_id = nanoid()
    token_ref, request_context = await stash_auth_token(valkey, execution_id, context)
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    payload = CapabilityRollbackJobPayload(
        execution_id=execution_id,
        workspace_id=context.workspace_id,
        user_id=context.principal_id,
        request_context=request_context,
        traceparent=carrier.get("traceparent", ""),
        capability_name=capability_name,
        to_version=request.to_version,
        reason=request.reason,
    )
    await ExecutionLifecycle.create_and_enqueue(
        valkey,
        execution_id,
        execution_type=ROLLBACK_EXECUTION_TYPE,
        workspace_id=context.workspace_id,
        user_id=context.principal_id,
        stream_key=JOB_STREAM,
        job_fields=job_fields(payload, token_ref),
    )
    logger.info(
        "Capability rollback queued",
        execution_id=execution_id,
        capability=capability_name,
        to_version=request.to_version,
        workspace_id=context.workspace_id,
        principal_id=context.principal_id,
    )
    return execution_id


__all__ = ["enqueue_rollback"]
