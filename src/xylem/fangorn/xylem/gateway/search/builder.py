"""Factory builder for tool searcher instances.

Provides factory function to create appropriate searcher implementations
based on search type configuration.
"""

from .base import ToolSearcher
from .pattern_match import PatternMatchSearcher
from .return_all import AllToolsSearcher


def create_searcher(
    search_type: str = "pattern",
    case_sensitive: bool = False,
) -> ToolSearcher:
    """Factory function to create searcher instances.

    Args:
        search_type: Type of searcher to create:
            - "all": Returns all tools without filtering
            - "pattern": Pattern-based search (regex/glob/keyword)
        case_sensitive: Whether to use case-sensitive matching
            (only applies to pattern searcher)

    Returns:
        ToolSearcher instance

    Raises:
        ValueError: If unknown search_type is provided
    """
    searchers = {
        "all": lambda: AllToolsSearcher(),
        "pattern": lambda: PatternMatchSearcher(case_sensitive=case_sensitive),
    }

    factory = searchers.get(search_type)
    if factory is None:
        valid_types = ", ".join(searchers.keys())
        raise ValueError(
            f"Unknown search_type: '{search_type}'. Valid types: {valid_types}"
        )

    return factory()
