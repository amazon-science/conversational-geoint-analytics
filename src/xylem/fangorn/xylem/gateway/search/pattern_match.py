"""Tool search implementations for the MCP Registry.

Provides abstract base class and concrete implementations for searching
tools across registered MCP servers.
"""

import fnmatch
import re

from fangorn.heartwood.models import ToolDefinition

from .base import ToolSearcher
from .return_all import AllToolsSearcher


class PatternMatchSearcher(ToolSearcher):
    """Pattern-based search using regex and glob matching.

    Searches tool names and descriptions using:
    - Regex patterns for flexible matching
    - Glob patterns (fnmatch) for simple wildcards
    - Case-insensitive matching by default
    """

    def __init__(self, case_sensitive: bool = False):
        """Initialize pattern match searcher.

        Args:
            case_sensitive: Whether to use case-sensitive matching
        """
        self.case_sensitive = case_sensitive

    def search(
        self,
        tools: list[ToolDefinition],
        query: str | None = None,
        tool_group: str | None = None,
        capabilities: list[str] | None = None,
        limit: int = 20,
    ) -> list[ToolDefinition]:
        """Search tools using pattern matching against name and description.

        Args:
            tools: List of tool definitions to search
            query: Search pattern (regex or glob)
            tool_group: Optional tool group filter (not used by searcher)
            capabilities: Optional list of required capability tags
            limit: Maximum number of results to return

        Returns:
            List of matching tool definitions
        """
        if not query:
            return AllToolsSearcher().search(
                tools,
                tool_group=tool_group,
                capabilities=capabilities,
                limit=limit,
            )

        candidates = list(tools)
        if capabilities:
            candidates = [
                t
                for t in candidates
                if any(cap in t.capabilities for cap in capabilities)
            ]

        matches = self._regex_search(candidates, query)

        if not matches:
            matches = self._glob_search(candidates, query)

        return matches[:limit]

    def _regex_search(
        self, tools: list[ToolDefinition], query: str
    ) -> list[ToolDefinition]:
        """Search using regex pattern matching."""
        flags = 0 if self.case_sensitive else re.IGNORECASE

        try:
            pattern = re.compile(query, flags)
        except re.error:
            # Invalid regex, return empty (will fall through to other methods)
            return []

        matches = []
        for tool in tools:
            if pattern.search(tool.name) or pattern.search(tool.description or ""):
                matches.append(tool)

        return matches

    def _glob_search(
        self, tools: list[ToolDefinition], query: str
    ) -> list[ToolDefinition]:
        """Search using glob/fnmatch pattern matching."""
        if "*" not in query and "?" not in query:
            pattern = f"*{query}*"
        else:
            pattern = query

        if not self.case_sensitive:
            pattern = pattern.lower()

        matches = []
        for tool in tools:
            name = tool.name if self.case_sensitive else tool.name.lower()
            desc = (
                (tool.description or "")
                if self.case_sensitive
                else (tool.description or "").lower()
            )

            if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(desc, pattern):
                matches.append(tool)

        return matches
