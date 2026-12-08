"""Pure text-analysis logic with no MCP plumbing."""

from fangorn.roots.text.documents.services.analysis import (
    PageAnalysisError,
    analyze_pages,
)
from fangorn.roots.text.documents.services.documents import SUPPORTED_MIME_TYPES
from fangorn.roots.text.documents.services.pages import (
    DocumentLimitError,
    DocumentSplitError,
    check_page_limits,
    split_pages,
)

__all__ = [
    "SUPPORTED_MIME_TYPES",
    "DocumentLimitError",
    "DocumentSplitError",
    "PageAnalysisError",
    "analyze_pages",
    "check_page_limits",
    "split_pages",
]
