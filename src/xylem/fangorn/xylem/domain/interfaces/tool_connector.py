"""Tool connector protocol.

Contract for communicating with a backend tool server: introspecting its
tools, invoking them, and checking health. Domain services (registry,
discovery, invocation) depend on this port; infrastructure provides the
MCP implementation.
"""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

from mcp import types

from fangorn.heartwood.models import (
    HealthStatus,
    ServerRegistration,
    ToolCallMeta,
    ToolDefinition,
)
from fangorn.heartwood.utils.context import RequestContext

# Progress reporting during a streaming invocation:
# (progress, total, message) -> awaitable.
ProgressCallback = Callable[[float, float | None, str | None], Awaitable[None]]


class ToolConnector(ABC):
    """Connects to backend tool servers to introspect and invoke tools."""

    @abstractmethod
    async def list_tools(
        self,
        registration: ServerRegistration,
        context: RequestContext,
    ) -> list[ToolDefinition]:
        """Introspect a server to get its available tools."""
        ...

    @abstractmethod
    async def invoke_tool(
        self,
        registration: ServerRegistration,
        tool_name: str,
        arguments: dict,
        context: RequestContext,
        timeout: float | None = None,
        tool_call_meta: ToolCallMeta | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> types.CallToolResult:
        """Invoke a tool on the target server."""
        ...

    @abstractmethod
    async def health_check(
        self,
        registration: ServerRegistration,
        context: RequestContext,
    ) -> HealthStatus:
        """Check whether a server is reachable and healthy.

        Returns:
            HEALTHY, or DEGRADED on an unexpected failure.

        Raises:
            ServerUnreachableError: The server could not be reached; its
                ``reason`` is the real cause.
        """
        ...


__all__ = ["ProgressCallback", "ToolConnector"]
