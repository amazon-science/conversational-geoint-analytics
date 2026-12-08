"""Tool search implementations for the MCP Registry.

Provides abstract base class and concrete implementations for searching
tools across registered MCP servers.
"""

from fangorn.heartwood.models import ToolDefinition

from .base import ToolSearcher


class AllToolsSearcher(ToolSearcher):
    """Returns all tools without query filtering.

    Useful for listing everything available. Still respects workspace
    and capability filters if provided.
    """

    def search(
        self,
        tools: list[ToolDefinition],
        query: str | None = None,
        tool_group: str | None = None,
        capabilities: list[str] | None = None,
        limit: int = 20,
    ) -> list[ToolDefinition]:
        """Return all tools, optionally filtered by capabilities.

        Args:
            tools: List of tool definitions to search
            query: Ignored by this implementation
            tool_group: Optional tool group filter (not used by searcher)
            capabilities: Optional list of required capability tags
            limit: Maximum number of results to return

        Returns:
            List of tool definitions matching filters
        """
        result = list(tools)

        if capabilities:
            result = [
                t for t in result if any(cap in t.capabilities for cap in capabilities)
            ]

        return result[:limit]
