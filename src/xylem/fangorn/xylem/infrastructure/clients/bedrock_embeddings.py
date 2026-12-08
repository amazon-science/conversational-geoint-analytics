"""Bedrock text-embeddings client for semantic tool search.

Wraps Amazon Nova Multimodal Embeddings via the fangorn.heartwood.aws client seam
(already used by the S3 handler). Used to embed tool title+description at
registration and to embed a query at search time so tool discovery can match
on meaning, not just lexical tsvector overlap.

Nova multimodal is used (over a text-only model) so the same embedding space
can later cover non-text tool signals (e.g. schema/example imagery) without a
model swap. Only the text modality is exercised today. Embeddings are stored
as JSONB and compared with in-process cosine, so the vector dimensionality
(Nova = 3072) is transparent to storage.

Kept deliberately small: one embed call, batch helper, graceful failure. It is
optional — the registry only uses it when embeddings are enabled, and any
failure degrades to lexical-only search rather than blocking registration or
search.
"""

from __future__ import annotations

import json
import math

from botocore.config import Config

from fangorn.heartwood.aws import aws_client
from fangorn.heartwood.logging import logger

# Amazon Nova Multimodal Embeddings output dimensionality (text modality).
NOVA_MM_EMBED_DIMS = 3072

# Default Bedrock retry/timeout policy for a client constructed without explicit
# values (e.g. in tests). The running service overrides all three from
# XylemConfig (XYLEM_TOOL_SEARCH_EMBEDDINGS_MAX_ATTEMPTS / _CONNECT_TIMEOUT /
# _READ_TIMEOUT). Embedding runs at registration time in a small sequential
# batch (~100 tools), never on the search hot path, so the aim is to ride out
# transient throttling / 5xx rather than to minimise latency. botocore
# "standard" mode retries throttling and transient errors with exponential
# backoff; when it gives up, invoke_model raises and embed() returns None (the
# lexical-only degrade) — which curation now preserves the prior vector against.
# The timeouts bound a hung call so a stuck model surfaces as a logged failure
# rather than blocking registration indefinitely.
_BEDROCK_MAX_ATTEMPTS = 4
_BEDROCK_CONNECT_TIMEOUT_S = 5.0
_BEDROCK_READ_TIMEOUT_S = 30.0
_BEDROCK_RETRY_MODE = "standard"


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity of two equal-length vectors, in [-1, 1].

    Pure Python (no numpy dependency on the hot path). Returns 0.0 for
    empty, mismatched-length, or zero-magnitude inputs so a bad/missing
    embedding never crashes ranking — it just contributes no signal.
    """
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


class BedrockEmbeddingsClient:
    """Async client for Amazon Bedrock text embeddings.

    Infrastructure adapter implementing the domain ``EmbeddingProvider`` port
    (``model_id`` / ``embed`` / ``embed_batch``). Consumers (the server
    registry) depend on the port, not this concrete class.
    """

    def __init__(
        self,
        model_id: str = "amazon.nova-2-multimodal-embeddings-v1:0",
        *,
        region_name: str,
        expected_dims: int = NOVA_MM_EMBED_DIMS,
        max_attempts: int = _BEDROCK_MAX_ATTEMPTS,
        connect_timeout: float = _BEDROCK_CONNECT_TIMEOUT_S,
        read_timeout: float = _BEDROCK_READ_TIMEOUT_S,
    ) -> None:
        """Initialize the embeddings client.

        Args:
            model_id: Bedrock embeddings model id.
            region_name: AWS region for the embeddings client (required). The
                running service supplies it from
                ``XylemConfig.tool_search_embeddings_region``; it is passed
                explicitly so the client never falls back to an ambient region.
            expected_dims: Output vector width to enforce — a returned embedding
                of a different length is rejected (see ``embed``). Defaults to
                Nova Multimodal's 3072; pass the new model's width when
                overriding ``model_id``, or 0 to disable the check.
            max_attempts: Total Bedrock attempts per call (botocore "standard"
                retry mode). The running service supplies this from
                ``XylemConfig.tool_search_embeddings_max_attempts``.
            connect_timeout: Per-attempt TCP connect timeout in seconds.
            read_timeout: Per-attempt read timeout in seconds.
        """
        self._model_id = model_id
        self._region_name = region_name
        self._expected_dims = expected_dims
        # Built once and reused for every client: the retry/backoff policy is
        # what turns a transient Bedrock blip into a retried call rather than an
        # immediate degrade-to-None.
        self._client_config = Config(
            retries={"max_attempts": max_attempts, "mode": _BEDROCK_RETRY_MODE},
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
        )

    @property
    def model_id(self) -> str:
        return self._model_id

    async def embed(self, text: str) -> list[float] | None:
        """Embed a single text string.

        Returns the embedding vector, or None if embedding failed (so callers
        degrade gracefully to lexical-only behaviour).
        """
        clean = (text or "").strip()
        if not clean:
            return None
        try:
            async with aws_client(
                "bedrock-runtime",
                region_name=self._region_name,
                config=self._client_config,
            ) as client:
                # Nova Multimodal Embeddings request shape (text modality).
                body = {
                    "taskType": "SINGLE_EMBEDDING",
                    "singleEmbeddingParams": {
                        "embeddingPurpose": "GENERIC_INDEX",
                        "text": {"truncationMode": "END", "value": clean},
                    },
                }
                response = await client.invoke_model(
                    modelId=self._model_id,
                    body=json.dumps(body),
                    contentType="application/json",
                )
                payload = await response["body"].read()
            embedding = self._extract_embedding(json.loads(payload))
            if not embedding:
                logger.warning("Bedrock embeddings: empty/invalid embedding returned")
                return None
            # Dimensionality guard: a vector of unexpected length means the model
            # changed shape under us — e.g. a production model-id override
            # without a matching dims override. Reject explicitly rather than
            # store a mismatched vector: cosine_similarity's length-mismatch
            # guard would otherwise score it 0.0 for every query, which reads as
            # "semantic search silently stopped working" with no error.
            # ``expected_dims=0`` disables the check for callers not pinning a
            # width.
            if self._expected_dims and len(embedding) != self._expected_dims:
                logger.warning(
                    f"Bedrock embeddings: expected {self._expected_dims} dims for "
                    f"{self._model_id}, got {len(embedding)} — rejecting. If this "
                    "is an intentional model change, set "
                    "XYLEM_TOOL_SEARCH_EMBEDDINGS_DIMS to match."
                )
                return None
            return [float(x) for x in embedding]
        except Exception as e:  # noqa: BLE001 — never let embedding break the caller
            logger.warning(f"Bedrock embeddings failed ({type(e).__name__}): {e}")
            return None

    @staticmethod
    def _extract_embedding(payload: dict) -> list[float] | None:
        """Pull the float vector out of a Bedrock embeddings response.

        Handles Nova Multimodal's nested shape
        ``{"embeddings": [{"embeddingType": ..., "embedding": [...]}]}`` and
        tolerates a flat ``{"embedding": [...]}`` (Titan) as a fallback.
        """
        embs = payload.get("embeddings")
        if isinstance(embs, list) and embs:
            first = embs[0]
            if isinstance(first, dict):
                vec = first.get("embedding") or first.get("float")
                return vec if isinstance(vec, list) and vec else None
            if isinstance(first, (int, float)):
                return embs  # already a flat vector
        flat = payload.get("embedding")
        return flat if isinstance(flat, list) and flat else None

    async def embed_batch(self, texts: list[str]) -> list[list[float] | None]:
        """Embed several texts, returning one vector (or None) per input.

        There is no batch endpoint, so this issues sequential calls. The tool
        set is small (~100), and this runs at registration time, not on the
        hot search path.
        """
        results: list[list[float] | None] = []
        for text in texts:
            results.append(await self.embed(text))
        failed = sum(1 for vector in results if vector is None)
        if failed and texts:
            logger.warning(
                f"Bedrock embeddings degraded: {failed}/{len(texts)} inputs "
                "returned no vector after client-side retries; those tools fall "
                "back to lexical-only search until the next successful refresh."
            )
        return results
