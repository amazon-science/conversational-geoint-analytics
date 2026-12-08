"""How a job reaches the worker fleet with its caller's credentials.

The stream entry carries a reference, never the token. The token waits in Valkey
for as long as a job could wait to be claimed, and the payload's request context
carries a placeholder the worker refuses to run with.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import IKeyValueStore
    from fangorn.heartwood.models.job import BaseJobPayload
    from fangorn.heartwood.utils.context import RequestContext

JOB_STREAM = "jobs"
"""The Valkey stream the worker fleet consumes."""

AUTH_TOKEN_TTL_S = 3600
"""How long a queued job's token is kept for the worker that claims it."""

REDACTED_TOKEN = "REDACTED"  # nosec B105
"""Stands in for the token on a queued payload's request context."""


async def stash_auth_token(
    valkey: IKeyValueStore, execution_id: str, context: RequestContext
) -> tuple[str, str]:
    """Store the caller's token for the job's worker.

    Args:
        valkey: Store the worker reads the token from.
        execution_id: The job the token belongs to.
        context: The caller's context, token included.

    Returns:
        The token's key, and the context as JSON with the token redacted, for the
        job's payload.
    """
    token_ref = f"auth:{execution_id}"
    await valkey.put(token_ref, context.auth_token, ttl=AUTH_TOKEN_TTL_S)
    redacted = context.model_copy(update={"auth_token": REDACTED_TOKEN})
    return token_ref, redacted.model_dump_json()


def job_fields(payload: BaseJobPayload, token_ref: str) -> dict[str, str]:
    """The stream entry for ``payload``, pointing at its stashed token."""
    return {
        "job_type": payload.job_type,
        "execution_id": payload.execution_id,
        "payload": payload.model_dump_json(),
        "auth_token_ref": token_ref,
    }


async def resolve_auth_token(
    valkey: IKeyValueStore, context: RequestContext, fields: dict[str, str]
) -> RequestContext:
    """Restore the token a stream entry points at onto its payload's context.

    An entry without a reference keeps the token its context already carries.

    Raises:
        ValueError: The token expired, leaving only the placeholder.
    """
    token_ref = fields.get("auth_token_ref", "")
    if token_ref:
        token = await valkey.get(token_ref)
        if token:
            return context.model_copy(update={"auth_token": token})
        logger.warning(f"Auth token key {token_ref} expired or missing")
    if context.auth_token == REDACTED_TOKEN:
        raise ValueError("Auth token expired (ephemeral key missing)")
    return context


__all__ = [
    "AUTH_TOKEN_TTL_S",
    "JOB_STREAM",
    "REDACTED_TOKEN",
    "job_fields",
    "resolve_auth_token",
    "stash_auth_token",
]
