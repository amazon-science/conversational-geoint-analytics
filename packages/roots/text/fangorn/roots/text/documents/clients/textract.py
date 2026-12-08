"""Async client for Amazon Textract.

Wraps the document-analysis API using async AWS clients (fangorn.heartwood.aws).
The two access patterns take the document differently: the asynchronous pair
(``start_document_analysis`` / ``get_document_analysis``) reads it from S3 by
bucket and key, while the synchronous ``analyze_document`` takes the bytes
themselves.
"""

from __future__ import annotations

import asyncio

from botocore.config import Config

from fangorn.heartwood.aws import aws_client
from fangorn.heartwood.logging import logger


class TextractClient:
    """Async client for Amazon Textract document analysis.

    Holds one aiobotocore client for the server's lifetime, entered and
    released as an async context manager — the same shape as
    ``ArcGISHTTPClient`` in ``fangorn.roots.geospatial.esri``, wired through the lifespan's
    ``AsyncExitStack``. Creating a client per call rebuilt its connection
    pool and re-parsed the service model every time; the credentials were
    always shared (``fangorn.heartwood.aws`` caches one process-wide session), so
    the win here is connection reuse, not credential resolution.

    ``AWS_ENDPOINT_URL_S3`` only overrides S3, so Textract always talks to
    real AWS.
    """

    def __init__(
        self, region: str, max_retries: int, max_concurrent_analyses: int
    ) -> None:
        """Configure the client; it opens on ``__aenter__``.

        Args:
            region: AWS region for Textract.
            max_retries: Retries per call, after the first attempt. This is
                the one retry layer: botocore's ``adaptive`` mode backs off on
                throttles and server errors and rate-limits the client side,
                for every operation. Callers must not retry on top of it.
            max_concurrent_analyses: Synchronous ``analyze_document`` calls in
                flight at once across every caller of this client. The client
                is shared by the whole pod, so this is what keeps concurrent
                extractions under the account's AnalyzeDocument TPS quota.
        """
        self._region = region
        self._max_retries = max_retries
        self._analysis_slots = asyncio.Semaphore(max_concurrent_analyses)
        self._creator = None
        self._client = None

    async def __aenter__(self) -> TextractClient:
        """Open the underlying Textract client."""
        # The creator context is kept so __aexit__ can close the client
        # through the same object that opened it, as aiobotocore requires.
        self._creator = aws_client(
            "textract",
            region_name=self._region,
            config=Config(
                retries={"mode": "adaptive", "max_attempts": self._max_retries}
            ),
        )
        self._client = await self._creator.__aenter__()
        logger.debug(
            f"Textract client ready (region={self._region}, "
            f"max_retries={self._max_retries})"
        )
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        """Release the underlying Textract client."""
        if self._creator is not None:
            await self._creator.__aexit__(exc_type, exc, tb)
            self._creator = None
            self._client = None

    @property
    def _textract(self):
        """The open client, or a clear error if the lifespan never ran.

        Reaching a tool handler without this set means the server started
        without entering the client — a wiring bug, not a runtime condition,
        so it fails loudly rather than lazily reconnecting and masking it.
        """
        if self._client is None:
            raise RuntimeError(
                "TextractClient used before __aenter__; it must be entered "
                "by the server lifespan before any tool handler runs."
            )
        return self._client

    async def start_document_analysis(
        self,
        s3_bucket: str,
        s3_key: str,
        feature_types: list[str],
    ) -> dict:
        """Start an asynchronous document-analysis job.

        Args:
            s3_bucket: Bucket holding the source document.
            s3_key: Object key of the source document (PDF/TIFF/PNG/JPEG).
            feature_types: Textract feature types (TABLES, FORMS, LAYOUT,
                SIGNATURES).

        Returns:
            Raw API response dict (contains ``JobId``).
        """
        params: dict = {
            "DocumentLocation": {
                "S3Object": {"Bucket": s3_bucket, "Name": s3_key},
            },
            "FeatureTypes": feature_types,
        }

        logger.debug(f"Starting document analysis: features={feature_types}")
        return await self._textract.start_document_analysis(**params)

    async def analyze_document(
        self,
        document_bytes: bytes,
        feature_types: list[str],
    ) -> dict:
        """Analyze a single page synchronously from in-memory bytes.

        Unlike the Start/Get pair, this returns the full block set in one
        call. Textract's synchronous API caps the payload at 10 MB and
        accepts only single-page PDF/TIFF (PNG/JPEG are always single page),
        so callers split a multi-page document first and call once per page
        (see ``fangorn.roots.text.documents.services.analyze_pages``).

        Args:
            document_bytes: Raw document content (PDF/TIFF/PNG/JPEG).
            feature_types: Textract feature types (TABLES, FORMS, LAYOUT,
                SIGNATURES).

        Returns:
            Raw API response dict (``Blocks``, ``DocumentMetadata``).
        """
        params: dict = {
            "Document": {"Bytes": document_bytes},
            "FeatureTypes": feature_types,
        }

        logger.debug(
            f"Analyzing document synchronously: bytes={len(document_bytes)}, "
            f"features={feature_types}"
        )
        async with self._analysis_slots:
            return await self._textract.analyze_document(**params)

    async def get_document_analysis(
        self,
        job_id: str,
        next_token: str | None = None,
        max_results: int = 1000,
    ) -> dict:
        """Fetch one page of results for a document-analysis job.

        Args:
            job_id: Job identifier returned by ``start_document_analysis``.
            next_token: Pagination token from a previous response.
            max_results: Maximum blocks per page (Textract caps at 1000).

        Returns:
            Raw API response dict (``JobStatus``, ``Blocks``, ``NextToken``).
        """
        params: dict = {
            "JobId": job_id,
            "MaxResults": max_results,
        }
        if next_token:
            params["NextToken"] = next_token

        logger.debug(f"Fetching document analysis results: job_id={job_id}")
        return await self._textract.get_document_analysis(**params)
