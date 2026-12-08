"""Tests for the per-page AnalyzeDocument orchestration."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from botocore.exceptions import ClientError

from fangorn.roots.text.documents.services import (
    DocumentLimitError,
    PageAnalysisError,
    analyze_pages,
)

_KWARGS = {
    "concurrency": 4,
    "max_blocks": 1000,
}


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "boom"}}, "AnalyzeDocument")


def _response(*block_ids: str) -> dict:
    """What Textract returns for a one-page document: every block is Page 1."""
    return {
        "DocumentMetadata": {"Pages": 1},
        "Blocks": [{"Id": i, "BlockType": "LINE", "Page": 1} for i in block_ids],
    }


class TestPageNumbers:
    async def test_every_block_carries_its_original_page_number(self):
        client = AsyncMock()
        client.analyze_document = AsyncMock(
            side_effect=lambda document_bytes, feature_types: _response(
                f"{document_bytes.decode()}-a", f"{document_bytes.decode()}-b"
            )
        )

        blocks = await analyze_pages(
            client, [b"p1", b"p2", b"p3"], ["TABLES"], **_KWARGS
        )

        assert [(b["Id"], b["Page"]) for b in blocks] == [
            ("p1-a", 1),
            ("p1-b", 1),
            ("p2-a", 2),
            ("p2-b", 2),
            ("p3-a", 3),
            ("p3-b", 3),
        ]

    async def test_blocks_without_a_page_get_one(self):
        """Textract can omit Page for an image."""
        client = AsyncMock()
        client.analyze_document = AsyncMock(
            return_value={"Blocks": [{"Id": "x", "BlockType": "LINE"}]}
        )

        blocks = await analyze_pages(client, [b"img"], ["TABLES"], **_KWARGS)

        assert blocks[0]["Page"] == 1

    async def test_order_follows_the_document_not_completion_order(self):
        async def analyze(document_bytes, feature_types):
            # Earlier pages finish last.
            await asyncio.sleep({b"p1": 0.03, b"p2": 0.02, b"p3": 0.0}[document_bytes])
            return _response(document_bytes.decode())

        client = AsyncMock()
        client.analyze_document = analyze

        blocks = await analyze_pages(client, [b"p1", b"p2", b"p3"], [], **_KWARGS)

        assert [b["Id"] for b in blocks] == ["p1", "p2", "p3"]

    async def test_feature_types_are_sent_on_every_call(self):
        client = AsyncMock()
        client.analyze_document = AsyncMock(return_value=_response("x"))

        await analyze_pages(client, [b"a", b"b"], ["TABLES", "LAYOUT"], **_KWARGS)

        for call in client.analyze_document.await_args_list:
            assert call.kwargs["feature_types"] == ["TABLES", "LAYOUT"]


class TestConcurrency:
    async def test_in_flight_calls_never_exceed_the_bound(self):
        in_flight = 0
        peak = 0

        async def analyze(document_bytes, feature_types):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return _response("x")

        client = AsyncMock()
        client.analyze_document = analyze

        await analyze_pages(client, [b"p"] * 12, [], **{**_KWARGS, "concurrency": 3})

        assert peak == 3


class TestNoRetryHere:
    async def test_a_failed_call_is_not_retried_by_analyze_pages(self):
        """Retries live in the Textract client; stacking another would multiply."""
        client = AsyncMock()
        client.analyze_document = AsyncMock(
            side_effect=_client_error("ThrottlingException")
        )

        with pytest.raises(PageAnalysisError) as raised:
            await analyze_pages(client, [b"p"], [], **_KWARGS)

        assert client.analyze_document.await_count == 1
        assert raised.value.cause.response["Error"]["Code"] == "ThrottlingException"


class TestFailFast:
    async def test_a_failed_page_fails_the_call_and_names_the_page(self):
        async def analyze(document_bytes, feature_types):
            if document_bytes == b"p3":
                raise _client_error("BadDocumentException")
            return _response("ok")

        client = AsyncMock()
        client.analyze_document = analyze

        with pytest.raises(PageAnalysisError) as raised:
            await analyze_pages(client, [b"p1", b"p2", b"p3", b"p4"], [], **_KWARGS)

        assert raised.value.page == 3
        assert raised.value.cause.response["Error"]["Code"] == "BadDocumentException"

    async def test_pages_still_queued_are_cancelled_after_a_failure(self):
        started: list[bytes] = []

        async def analyze(document_bytes, feature_types):
            started.append(document_bytes)
            if document_bytes == b"p1":
                raise _client_error("BadDocumentException")
            await asyncio.sleep(0.05)
            return _response("ok")

        client = AsyncMock()
        client.analyze_document = analyze

        with pytest.raises(PageAnalysisError):
            await analyze_pages(
                client,
                [b"p1", b"p2", b"p3", b"p4", b"p5"],
                [],
                **{**_KWARGS, "concurrency": 1},
            )

        # The failure cancels the pages still queued behind the semaphore.
        assert started[0] == b"p1"
        assert b"p5" not in started

    async def test_the_lowest_failing_page_is_reported(self):
        async def analyze(document_bytes, feature_types):
            raise _client_error("BadDocumentException")

        client = AsyncMock()
        client.analyze_document = analyze

        with pytest.raises(PageAnalysisError) as raised:
            await analyze_pages(client, [b"p1", b"p2", b"p3"], [], **_KWARGS)

        assert raised.value.page == 1


class TestBlockCeiling:
    async def test_exceeding_the_ceiling_fails_the_call(self):
        client = AsyncMock()
        client.analyze_document = AsyncMock(
            side_effect=lambda **_: _response("a", "b", "c")
        )

        with pytest.raises(DocumentLimitError, match="more than 8 blocks"):
            await analyze_pages(
                client,
                [b"p"] * 4,  # 12 blocks in all
                [],
                **{**_KWARGS, "max_blocks": 8},
            )

    async def test_exactly_at_the_ceiling_is_allowed(self):
        client = AsyncMock()
        client.analyze_document = AsyncMock(side_effect=lambda **_: _response("a", "b"))

        blocks = await analyze_pages(
            client, [b"p"] * 3, [], **{**_KWARGS, "max_blocks": 6}
        )

        assert len(blocks) == 6

    async def test_pages_still_queued_are_not_analysed_once_it_is_passed(self):
        calls = 0

        async def analyze(document_bytes, feature_types):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0)  # a real call suspends; cancellation lands here
            return _response("a", "b", "c")

        client = AsyncMock()
        client.analyze_document = analyze

        with pytest.raises(DocumentLimitError):
            await analyze_pages(
                client,
                [b"p"] * 50,
                [],
                **{**_KWARGS, "concurrency": 1, "max_blocks": 5},
            )

        assert calls < 50

    async def test_a_page_error_is_reported_over_the_ceiling(self):
        async def analyze(document_bytes, feature_types):
            if document_bytes == b"p2":
                raise _client_error("BadDocumentException")
            return _response("a", "b", "c")

        client = AsyncMock()
        client.analyze_document = analyze

        with pytest.raises(PageAnalysisError) as raised:
            await analyze_pages(
                client,
                [b"p1", b"p2"],
                [],
                **{**_KWARGS, "max_blocks": 1},
            )

        assert raised.value.page == 2
