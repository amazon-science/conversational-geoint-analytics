from abc import ABC, abstractmethod

from fangorn.heartwood.models import ToolDefinition


class ToolSearcher(ABC):
    """Abstract base class for tool search implementations.

    Defines the interface for searching tools with optional query and filters.
    Implementations can use different matching strategies (pattern matching,
    semantic search, etc.).
    """

    @abstractmethod
    def search(
        self,
        tools: list[ToolDefinition],
        query: str | None = None,
        tool_group: str | None = None,
        capabilities: list[str] | None = None,
        limit: int = 20,
    ) -> list[ToolDefinition]:
        """Search tools with optional query and filters.

        Args:
            tools: List of tool definitions to search
            query: Optional search query string
            tool_group: Optional tool group filter (not used by searcher,
                filtering done at service level)
            capabilities: Optional list of required capability tags
            limit: Maximum number of results to return

        Returns:
            List of matching tool definitions, ordered by relevance
        """
        ...
