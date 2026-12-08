"""Tests for the Amazon Textract async client.

Tests mock the fangorn.heartwood.aws client seam to verify API call parameters
without requiring AWS credentials.
"""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

from fangorn.roots.text.documents.clients.textract import TextractClient

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def mock_textract_client():
    """Create a mock textract boto3 client."""
    client = AsyncMock()
    client.start_document_analysis = AsyncMock(return_value={"JobId": "job-123"})
    client.analyze_document = AsyncMock(
        return_value={
            "DocumentMetadata": {"Pages": 1},
            "Blocks": [{"Id": "block-1", "BlockType": "PAGE", "Page": 1}],
        }
    )
    client.get_document_analysis = AsyncMock(
        return_value={
            "JobStatus": "SUCCEEDED",
            "DocumentMetadata": {"Pages": 1},
            "Blocks": [
                {
                    "Id": "block-1",
                    "BlockType": "PAGE",
                    "Page": 1,
                },
                {
                    "Id": "block-2",
                    "BlockType": "LINE",
                    "Page": 1,
                    "Text": "Hello world",
                    "Confidence": 99.1,
                },
            ],
        }
    )
    return client


@pytest.fixture
def patched_aws_client(mock_textract_client):
    """Patch the fangorn.heartwood.aws seam to yield the mock textract client."""

    @asynccontextmanager
    async def _fake_aws_client(service, **kwargs):
        assert service == "textract"
        yield mock_textract_client

    with patch(
        "fangorn.roots.text.documents.clients.textract.aws_client",
        _fake_aws_client,
    ):
        yield mock_textract_client


# ============================================================================
# TextractClient Tests
# ============================================================================


class TestAnalysisConcurrency:
    """The bound is on the shared client, so it holds across callers."""

    async def test_in_flight_calls_never_exceed_the_bound_across_callers(
        self, patched_aws_client
    ):
        in_flight = 0
        peak = 0

        async def analyze(**_):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            return {"Blocks": []}

        patched_aws_client.analyze_document = analyze

        async with TextractClient(
            region="us-east-1", max_retries=4, max_concurrent_analyses=2
        ) as client:
            # Six callers, as from several concurrent extractions.
            await asyncio.gather(
                *(client.analyze_document(b"x", ["TABLES"]) for _ in range(6))
            )

        assert peak == 2


class TestRetryConfig:
    """The client carries the one retry layer for every Textract call."""

    async def test_client_is_built_with_adaptive_retries(self, mock_textract_client):
        seen: dict = {}

        @asynccontextmanager
        async def _capture(service, **kwargs):
            seen.update(kwargs)
            yield mock_textract_client

        with patch(
            "fangorn.roots.text.documents.clients.textract.aws_client", _capture
        ):
            async with TextractClient(
                region="eu-west-1", max_retries=7, max_concurrent_analyses=4
            ):
                pass

        assert seen["region_name"] == "eu-west-1"
        assert seen["config"].retries == {"mode": "adaptive", "max_attempts": 7}


class TestStartDocumentAnalysis:
    """Tests for TextractClient.start_document_analysis."""

    async def test_passes_document_location_and_features(self, patched_aws_client):
        """S3 bucket/key and feature types map onto the Textract request."""
        async with TextractClient(
            region="us-east-1", max_retries=4, max_concurrent_analyses=4
        ) as client:
            response = await client.start_document_analysis(
                s3_bucket="my-bucket",
                s3_key="xylem/ws-1/upload/doc.pdf",
                feature_types=["TABLES", "FORMS"],
            )

        assert response["JobId"] == "job-123"
        patched_aws_client.start_document_analysis.assert_awaited_once_with(
            DocumentLocation={
                "S3Object": {
                    "Bucket": "my-bucket",
                    "Name": "xylem/ws-1/upload/doc.pdf",
                }
            },
            FeatureTypes=["TABLES", "FORMS"],
        )


class TestAnalyzeDocument:
    """Tests for TextractClient.analyze_document."""

    async def test_passes_bytes_and_features(self, patched_aws_client):
        """Document bytes and feature types map onto the sync Textract request."""
        async with TextractClient(
            region="us-east-1", max_retries=4, max_concurrent_analyses=4
        ) as client:
            response = await client.analyze_document(
                document_bytes=b"%PDF-1.7 fake",
                feature_types=["TABLES"],
            )

        assert response["Blocks"][0]["Id"] == "block-1"
        patched_aws_client.analyze_document.assert_awaited_once_with(
            Document={"Bytes": b"%PDF-1.7 fake"},
            FeatureTypes=["TABLES"],
        )


class TestGetDocumentAnalysis:
    """Tests for TextractClient.get_document_analysis."""

    async def test_first_page_omits_next_token(self, patched_aws_client):
        """No NextToken parameter is sent on the first page."""
        async with TextractClient(
            region="us-east-1", max_retries=4, max_concurrent_analyses=4
        ) as client:
            response = await client.get_document_analysis(job_id="job-123")

        assert response["JobStatus"] == "SUCCEEDED"
        patched_aws_client.get_document_analysis.assert_awaited_once_with(
            JobId="job-123",
            MaxResults=1000,
        )

    async def test_next_token_forwarded(self, patched_aws_client):
        """A pagination token is forwarded verbatim."""
        async with TextractClient(
            region="us-east-1", max_retries=4, max_concurrent_analyses=4
        ) as client:
            await client.get_document_analysis(job_id="job-123", next_token="tok-1")

        patched_aws_client.get_document_analysis.assert_awaited_once_with(
            JobId="job-123",
            MaxResults=1000,
            NextToken="tok-1",
        )


class TestClientLifecycle:
    """The client is entered once and reused, not rebuilt per call."""

    async def test_one_underlying_client_serves_many_calls(self, patched_aws_client):
        """Three calls inside one context share one underlying client.

        This is the point of holding it as a member: a per-call context
        rebuilt the connection pool and re-parsed the service model every
        time. The mock seam yields the same object, so identity across calls
        is what proves no second client was created.
        """
        async with TextractClient(
            region="us-east-1", max_retries=4, max_concurrent_analyses=4
        ) as client:
            first = client._textract
            await client.get_document_analysis(job_id="job-1")
            await client.get_document_analysis(job_id="job-2")
            await client.analyze_document(document_bytes=b"x", feature_types=["TABLES"])
            assert client._textract is first

        assert patched_aws_client.get_document_analysis.await_count == 2

    async def test_client_is_released_on_exit(self, patched_aws_client):
        """__aexit__ drops the client so the pool cannot outlive the server."""
        client = TextractClient(
            region="us-east-1", max_retries=4, max_concurrent_analyses=4
        )
        async with client:
            assert client._textract is patched_aws_client
        assert client._client is None
        assert client._creator is None

    async def test_use_before_entering_fails_loudly(self, patched_aws_client):
        """Never-entered means a wiring bug, so it raises instead of reconnecting.

        Lazily reconnecting here would mask a lifespan that never entered the
        client — the server would look healthy and quietly rebuild a client
        per call, which is the behaviour this change removed.
        """
        client = TextractClient(
            region="us-east-1", max_retries=4, max_concurrent_analyses=4
        )
        with pytest.raises(RuntimeError, match="used before __aenter__"):
            await client.get_document_analysis(job_id="job-123")
