"""Say which call of a multi-call test timed out, and after how long.

A connector test calls the gateway several times — invoke the tool, read the
catalogue entry, page the data. When one stalls, a bare ``httpx.ReadTimeout``
names none of them. ``timed_step`` wraps one call; on a timeout it raises
``StepTimeoutError`` naming the server, tool and step and the seconds spent, so
the failure says where to look in the verify job's pod logs.

The original exception's type stays in the message, so CI's ``--only-rerun``
filter (``ConnectTimeout|...``) still matches the transport errors it retries.
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

__all__ = ["StepTimeoutError", "timed_step"]

_TIMEOUTS = (httpx.TimeoutException, TimeoutError)


class StepTimeoutError(TimeoutError):
    """A named step of an integration test timed out."""


def _find_timeout(exc: BaseException) -> BaseException | None:
    """The first timeout in ``exc``, looking inside exception groups.

    The MCP client runs in an anyio task group, which wraps a tool call's
    timeout in an ``ExceptionGroup``.

    Args:
        exc: The exception the step raised.

    Returns:
        The timeout, or ``None`` when ``exc`` holds none.
    """
    if isinstance(exc, _TIMEOUTS):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            found = _find_timeout(inner)
            if found is not None:
                return found
    return None


@asynccontextmanager
async def timed_step(
    step: str, *, server: str | None = None, tool: str | None = None
) -> AsyncIterator[None]:
    """Turn a timeout inside the block into one that names the call.

    Args:
        step: What the block does, e.g. ``"REST invoke"``.
        server: The roots server the call reaches, if any.
        tool: The tool it calls, if any.

    Yields:
        Nothing; wrap the call in ``async with``.

    Raises:
        StepTimeoutError: The block raised an httpx or asyncio timeout.
    """
    started = time.monotonic()
    try:
        yield
    except BaseException as exc:
        timeout = _find_timeout(exc)
        if timeout is None:
            raise
        elapsed = time.monotonic() - started
        target = "/".join(part for part in (server, tool) if part)
        where = f"{target}: {step}" if target else step
        kind = f"{type(timeout).__module__}.{type(timeout).__qualname__}"
        detail = f": {timeout}" if str(timeout) else ""
        raise StepTimeoutError(
            f"{where} timed out after {elapsed:.1f}s ({kind}{detail})"
        ) from exc
