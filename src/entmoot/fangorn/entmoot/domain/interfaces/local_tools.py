"""Port for tools served in-process rather than through the tool gateway.

Some verbs act on state this service owns (the script row, a monitor's declared
state), so routing them out to an MCP server and back would be a round trip to
reach a local table. The sandbox invoker consults this port first and falls back
to the gateway for everything else.

It is a domain port so the invoker (infrastructure) can depend on the *shape* of
a local handler without importing the application-layer implementation, which
orchestrates scheduling and Warden authorization and therefore cannot live any
lower.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from fangorn.heartwood import RequestContext
    from fangorn.heartwood.models import ToolInvocationResult


@runtime_checkable
class ILocalToolHandler(Protocol):
    """Serves a known set of tool names without leaving the process."""

    def handles(self, qualified_name: str) -> bool:
        """Whether this handler serves ``qualified_name`` locally."""
        ...

    async def invoke(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        context: "RequestContext",
        *,
        execution_id: str | None = None,
    ) -> "ToolInvocationResult":
        """Dispatch one local call.

        Must return a ``ToolInvocationResult`` in every case — including failure,
        as ``is_error=True`` — so the caller's handling is identical to a gateway
        round-trip. Raising would surface to the agent as an opaque internal
        error rather than something it can act on.
        """
        ...


__all__ = ["ILocalToolHandler"]
