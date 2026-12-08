"""Run one synchronous analysis call per page.

The pages of a split document are analysed concurrently, bounded by a
semaphore so one long document cannot flood the shared client with its pages
at once. That bound is per extraction; the pod-wide bound, which keeps
concurrent extractions under the account's quota, is on the client. Retries on
throttling and server errors also belong to the client, so a call that fails
here has already used them. Any failure fails the whole extraction naming the
page. A partial extraction is never returned, because it would look complete
to everything downstream. The blocks of all pages are held in memory until
they are persisted, so a running total is checked against the block ceiling
and the call fails once it is passed.
"""

from __future__ import annotations

import asyncio
from typing import Protocol

from fangorn.roots.text.documents.services.pages import DocumentLimitError

__all__ = ["PageAnalysisError", "analyze_pages"]


class _PageAnalyzer(Protocol):
    async def analyze_document(
        self, document_bytes: bytes, feature_types: list[str]
    ) -> dict: ...


class PageAnalysisError(Exception):
    """A page failed after retries; ``__cause__`` is the underlying error."""

    def __init__(self, page: int, cause: Exception) -> None:
        super().__init__(f"page {page} failed: {cause}")
        self.page = page
        self.cause = cause


async def analyze_pages(
    client: _PageAnalyzer,
    pages: list[bytes],
    feature_types: list[str],
    *,
    concurrency: int,
    max_blocks: int,
) -> list[dict]:
    """Analyse every page and return all blocks, stamped with original pages.

    Each single-page response reports ``Page = 1`` (or no page at all for an
    image), so every block is rewritten with its page's 1-based position in the
    source document. Blocks come back in page order.

    Args:
        client: Client exposing ``analyze_document``.
        pages: One single-page payload per page, in document order.
        feature_types: Feature types for every call.
        concurrency: Maximum calls in flight for this extraction.
        max_blocks: Ceiling on the blocks accumulated across all pages.

    Returns:
        All blocks of all pages.

    Raises:
        PageAnalysisError: A page failed after the client's retries. Calls still in flight are cancelled.
        DocumentLimitError: The blocks so far passed ``max_blocks``. Calls
            still in flight are cancelled.
    """
    semaphore = asyncio.Semaphore(concurrency)
    total_blocks = 0

    async def analyze_one(page_number: int, payload: bytes) -> list[dict]:
        nonlocal total_blocks
        async with semaphore:
            try:
                response = await client.analyze_document(
                    document_bytes=payload, feature_types=feature_types
                )
            except Exception as e:
                raise PageAnalysisError(page_number, e) from e

        blocks = list(response.get("Blocks", []))
        # No await between the add and the check, so concurrent pages cannot
        # interleave; the pages in flight can overshoot the ceiling by at most
        # ``concurrency`` pages of blocks before the group cancels them.
        total_blocks += len(blocks)
        if total_blocks > max_blocks:
            raise DocumentLimitError(
                f"Document produced more than {max_blocks} blocks; it is too "
                f"large to extract in one call."
            )
        for block in blocks:
            block["Page"] = page_number
        return blocks

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [
                group.create_task(analyze_one(number, payload))
                for number, payload in enumerate(pages, start=1)
            ]
    except ExceptionGroup as group_error:
        # TaskGroup cancels the siblings on the first failure. Report the
        # lowest failing page, so which one is named doesn't depend on timing.
        errors = group_error.exceptions
        failures = [e for e in errors if isinstance(e, PageAnalysisError)]
        if failures:
            raise min(failures, key=lambda e: e.page) from None
        limits = [e for e in errors if isinstance(e, DocumentLimitError)]
        if limits:
            raise limits[0] from None
        raise

    return [block for task in tasks for block in task.result()]
