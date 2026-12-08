"""SDK tools namespace — generic bridge to any authorized MCP tool.

Maps to:
  tools.call(qualified_name, **arguments) → gateway.invoke_tool(...)

This is the escape hatch that lets the agent reach any authorized tool that has
no dedicated SDK method, by its qualified name. Most capabilities have a
first-class method (``data.sources.*``, ``analytics.*``, ``artifacts.write``,
``geo.*``, …) — reach for this only when nothing else fits.
"""

from __future__ import annotations

from typing import Any

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)


class ToolsNamespace(SandboxNamespace):
    """SDK tools.* namespace — call any authorized MCP tool generically."""

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker

    def call(self, qualified_name: str, **arguments: Any) -> dict[str, Any]:
        """Invoke any authorized MCP tool by its qualified name.

        This reaches every tool your workspace is authorized for, even ones
        without a dedicated SDK method. Pass the tool's arguments as keyword
        arguments. Prefer a dedicated SDK method when one exists (see ``help()``)
        — use this only for a tool that has none.

        Args:
            qualified_name: Fully qualified MCP tool name (e.g.
                ``roots-platform-analytics_RunSQLQuery``).
            **arguments: Tool arguments, passed straight through as the tool's
                input payload.

        Returns:
            Dict with the tool result (artifact metadata or text content).
        """
        return self._invoker.invoke(qualified_name, arguments)
