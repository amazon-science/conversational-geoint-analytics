"""Thin client that prompts Xylem to re-introspect this server.

After ``RegisterCapability`` / ``DeleteCapability`` mutates our local
``_tool_manager._tools``, Xylem's registry projection is stale until
it re-runs ``connector.list_tools`` against us. Poking
``POST /api/v1/gateway/servers/{server_id}/refresh/self`` is how we force
that. The refresh endpoint needs an authenticated context — we reuse
the inbound request's auth token.

The ``/self`` route rather than the generic ``/refresh``: refresh wipes and
rebuilds a server's whole tool projection, so the generic route is platform-admin
only. ``/self`` accepts only a server the registry marks ``self_publishing`` and
narrows its response to the caller's workspace, which is what lets an analyst's
own ``RegisterCapability`` publish without making them an administrator.
"""

from __future__ import annotations

from asyncio import sleep
from time import monotonic

import httpx

from fangorn.heartwood.logging import logger

_RETRYABLE_STATUS_CODES = frozenset({403, 408, 429})


def _is_retryable(status_code: int) -> bool:
    """Whether a retry can plausibly clear this status.

    A fresh-workspace membership 403, a request-timeout 408, a rate-limit 429,
    or any 5xx can succeed on a later attempt. Every other 4xx (401, 404) is a
    permanent rejection, so retrying only burns the caller's budget.
    """
    return status_code >= 500 or status_code in _RETRYABLE_STATUS_CODES


def _listing_problem(
    resp: httpx.Response, capability: str | None, listed: bool | None
) -> str | None:
    """Why Xylem's refresh answer does not list ``capability`` as expected.

    Returns:
        None when no listing was asked for or the answer matches it, else
        the mismatch, for the failure log.
    """
    if listed is None or capability is None:
        return None
    try:
        names = {tool["name"] for tool in resp.json()["tools"]}
    except (ValueError, KeyError, TypeError) as e:
        return f"unreadable refresh answer: {e!r}"
    if (capability in names) == listed:
        return None
    if listed:
        return f"the gateway does not list {capability!r} for this workspace"
    return f"the gateway still lists {capability!r}"


class XylemRefreshClient:
    """Tiny authenticated HTTP client for Xylem's refresh endpoint."""

    def __init__(
        self,
        base_url: str,
        *,
        max_attempts: int = 4,
        backoff_seconds: float = 1.5,
        deadline_seconds: float = 20.0,
    ):
        self._client = httpx.AsyncClient(base_url=base_url, timeout=deadline_seconds)
        self._max_attempts = max_attempts
        self._backoff_seconds = backoff_seconds
        self._deadline_seconds = deadline_seconds

    async def close(self) -> None:
        await self._client.aclose()

    async def refresh_self(
        self,
        server_id: str,
        auth_headers: dict[str, str],
        *,
        operation: str = "publish",
        capability: str | None = None,
        listed: bool | None = None,
    ) -> bool:
        """Publish this server's current tools into the gateway registry.

        Prompts Xylem to re-introspect ``server_id`` and persist the snapshot,
        so a just-registered tool becomes discoverable. The gateway's own
        read-repair then makes that tool invocable on the first call from any
        replica — but only once it is in the registry, which is exactly what
        this call writes.

        No timer re-introspects a self-publishing server, so until the publish
        lands the tool stays absent from discovery and planning (a search never
        triggers a re-introspect). An invocation by qualified name does recover
        it — the gateway re-introspects this server on a registry miss before
        failing — but a caller that cannot discover the tool cannot invoke it by
        name, which is the read-your-writes case. A transient failure (network
        blip, 5xx, or a membership-propagation 403 right after a fresh
        workspace/grant) is therefore retried with backoff so the publish lands
        within the registration call rather than leaving the tool undiscoverable.

        The whole publish is bounded by ``deadline_seconds`` — each attempt and
        the backoff between them draw from one budget — so a stalled Xylem
        returns a reportable failure well inside the caller's per-tool-call
        budget instead of being cancelled as a generic timeout.

        Returns True if the publish was accepted and, when ``listed`` is set,
        Xylem's answer shows the expected listing; False if that never happened
        within the deadline. Xylem accepts a refresh even when it could not read
        this server (it keeps the previous tools) and when its registry drops a
        tool it refuses, so an accepted publish alone does not prove what agents
        see. A mismatched answer is retried like a transient failure. Never
        raises: the capability is already registered locally and in the store;
        only its gateway projection lagged, so the caller decides how to report
        a failed publish.

        Args:
            server_id: The MCP server id to refresh (this server's own id).
            auth_headers: Auth + workspace headers from
                :meth:`RequestContext.to_headers` on the current request.
            operation: The mutation that triggered the publish (``register`` /
                ``delete``); bound onto the publish logs.
            capability: Capability name, bound onto the failure logs so an
                undiscoverable-tool report names the affected tool.
            listed: Whether Xylem's answer, which covers the caller's
                workspace, must list ``capability`` (True, after a register)
                or must not (False, after a delete). None checks nothing.
        """
        path = f"/api/v1/gateway/servers/{server_id}/refresh/self"
        deadline = monotonic() + self._deadline_seconds
        last_detail = "no attempt made"
        attempts = 0
        for attempt in range(self._max_attempts):
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            attempts += 1
            try:
                resp = await self._client.post(
                    path, headers=auth_headers, timeout=remaining
                )
                if resp.is_error:
                    last_detail = f"HTTP {resp.status_code}: {resp.text[:200]}"
                    if not _is_retryable(resp.status_code):
                        break
                else:
                    problem = _listing_problem(resp, capability, listed)
                    if problem is None:
                        if attempts > 1:
                            logger.info(
                                "Xylem gateway publish succeeded after retries",
                                operation=operation,
                                server_id=server_id,
                                attempts=attempts,
                            )
                        else:
                            logger.debug(
                                "Xylem gateway publish succeeded",
                                operation=operation,
                                server_id=server_id,
                            )
                        return True
                    last_detail = problem
            except httpx.HTTPError as e:
                last_detail = f"{type(e).__name__}: {e}"
            backoff = self._backoff_seconds * (attempt + 1)
            if attempt == self._max_attempts - 1:
                break
            if deadline - monotonic() <= backoff:
                break
            logger.warning(
                "Xylem gateway publish attempt failed; retrying",
                operation=operation,
                capability=capability,
                server_id=server_id,
                attempt=attempts,
                last_detail=last_detail,
            )
            await sleep(backoff)
        logger.error(
            "Xylem gateway publish did not land; the registry projection may be stale.",
            operation=operation,
            capability=capability,
            server_id=server_id,
            attempts=attempts,
            last_detail=last_detail,
        )
        return False
