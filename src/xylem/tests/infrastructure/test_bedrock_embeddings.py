"""Tests for the Bedrock embeddings client and semantic-search helpers.

These cover the pure, dependency-light surface: cosine similarity, the
embedding-text builder, and the client's graceful-failure contract (a bad
Bedrock call must return None, never raise, so tool registration/search
degrade to lexical-only instead of breaking).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.models import ToolDefinition
from fangorn.xylem.infrastructure.clients.bedrock_embeddings import (
    BedrockEmbeddingsClient,
    cosine_similarity,
)
from fangorn.xylem.infrastructure.persistence.postgres_registry import (
    PostgresServerRegistry,
)


class TestCosineSimilarity:
    def test_identical_vectors_are_one(self):
        v = [0.1, 0.2, 0.3, 0.4]
        assert cosine_similarity(v, v) == pytest.approx(1.0)

    def test_orthogonal_vectors_are_zero(self):
        assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)

    def test_opposite_vectors_are_negative_one(self):
        assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0)

    def test_mismatched_length_returns_zero(self):
        assert cosine_similarity([1.0, 2.0], [1.0]) == 0.0

    def test_empty_or_zero_vector_returns_zero(self):
        assert cosine_similarity([], [1.0]) == 0.0
        assert cosine_similarity([0.0, 0.0], [1.0, 1.0]) == 0.0

    def test_more_similar_scores_higher(self):
        query = [1.0, 1.0, 0.0]
        near = [0.9, 1.0, 0.1]
        far = [0.0, 0.1, 1.0]
        assert cosine_similarity(query, near) > cosine_similarity(query, far)


class TestEmbeddingText:
    def test_combines_title_name_description(self):
        tool = ToolDefinition(
            name="USGSSeismicDatav1",
            server_id="roots-geospatial-esri-1",
            title="USGS Seismic Data",
            description="Query earthquake events by magnitude.",
            input_schema={},
        )
        text = PostgresServerRegistry._embedding_text(tool)
        assert "USGS Seismic Data" in text
        assert "USGSSeismicDatav1" in text
        assert "earthquake" in text

    def test_handles_missing_fields(self):
        tool = ToolDefinition(
            name="t1", server_id="s1", title=None, description="", input_schema={}
        )
        # Only the name survives; no crash on None/empty.
        assert PostgresServerRegistry._embedding_text(tool) == "t1"


class TestPortConformance:
    """The adapter must implement the domain EmbeddingProvider port (DDD)."""

    def test_client_satisfies_embedding_provider_port(self):
        from fangorn.xylem.domain.interfaces import EmbeddingProvider

        client = BedrockEmbeddingsClient(region_name="us-east-1")
        assert isinstance(client, EmbeddingProvider)


class TestExtractEmbedding:
    """Response parsing handles Nova's nested shape and a flat fallback."""

    def test_nova_nested_shape(self):
        payload = {
            "embeddings": [{"embeddingType": "float", "embedding": [0.1, 0.2, 0.3]}]
        }
        assert BedrockEmbeddingsClient._extract_embedding(payload) == [0.1, 0.2, 0.3]

    def test_flat_fallback_shape(self):
        assert BedrockEmbeddingsClient._extract_embedding({
            "embedding": [1.0, 2.0]
        }) == [1.0, 2.0]

    def test_empty_or_missing_returns_none(self):
        assert BedrockEmbeddingsClient._extract_embedding({}) is None
        assert BedrockEmbeddingsClient._extract_embedding({"embeddings": []}) is None
        assert (
            BedrockEmbeddingsClient._extract_embedding({
                "embeddings": [{"embeddingType": "float"}]
            })
            is None
        )


class TestBedrockEmbeddingsClientFailureModes:
    @pytest.mark.asyncio
    async def test_empty_text_returns_none_without_calling_bedrock(self):
        client = BedrockEmbeddingsClient(region_name="us-east-1")
        # Should short-circuit — no session needed.
        assert await client.embed("   ") is None

    @pytest.mark.asyncio
    async def test_bedrock_error_returns_none(self, monkeypatch):
        """A Bedrock failure degrades to None (lexical-only), never raises."""
        client = BedrockEmbeddingsClient(region_name="us-east-1")

        failing_ctx = MagicMock()
        failing_ctx.__aenter__ = AsyncMock(side_effect=RuntimeError("boom"))
        failing_ctx.__aexit__ = AsyncMock(return_value=False)
        with patch(
            "fangorn.xylem.infrastructure.clients.bedrock_embeddings.aws_client",
            return_value=failing_ctx,
        ):
            assert await client.embed("recent earthquakes") is None

    @pytest.mark.asyncio
    async def test_embed_batch_aligns_with_inputs(self, monkeypatch):
        client = BedrockEmbeddingsClient(region_name="us-east-1")

        async def fake_embed(text: str):
            return [1.0, 2.0] if text else None

        monkeypatch.setattr(client, "embed", fake_embed)
        out = await client.embed_batch(["a", "", "c"])
        assert out == [[1.0, 2.0], None, [1.0, 2.0]]

    @pytest.mark.asyncio
    async def test_region_is_forwarded_to_bedrock_client(self):
        """A configured region must reach the boto client so the call targets
        the region where the embeddings model actually exists (the Nova model
        is us-east-1 only; without this it inherits the pod region and fails
        with 'model identifier is invalid')."""
        client = BedrockEmbeddingsClient(region_name="us-east-1")

        captured: dict[str, object] = {}
        bedrock = AsyncMock()
        body = MagicMock()
        body.read = AsyncMock(return_value=b'{"embeddings": []}')
        bedrock.invoke_model = AsyncMock(return_value={"body": body})
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=bedrock)
        cm.__aexit__ = AsyncMock(return_value=False)

        def capture_client(service: str, **kwargs):
            captured["service"] = service
            captured.update(kwargs)
            return cm

        with patch(
            "fangorn.xylem.infrastructure.clients.bedrock_embeddings.aws_client",
            side_effect=capture_client,
        ):
            await client.embed("recent earthquakes")
        assert captured["service"] == "bedrock-runtime"
        assert captured.get("region_name") == "us-east-1"

    @pytest.mark.asyncio
    async def test_retry_and_timeout_config_flow_to_the_boto_client(self):
        """max_attempts / connect_timeout / read_timeout — supplied by XylemConfig
        in the running service — reach the botocore client config, so a transient
        Bedrock blip is retried rather than an immediate degrade to None (which
        would fall out of semantic search)."""
        client = BedrockEmbeddingsClient(
            region_name="us-east-1",
            max_attempts=7,
            connect_timeout=3.0,
            read_timeout=11.0,
        )

        captured: dict[str, object] = {}
        bedrock = AsyncMock()
        body = MagicMock()
        body.read = AsyncMock(return_value=b'{"embeddings": []}')
        bedrock.invoke_model = AsyncMock(return_value={"body": body})
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=bedrock)
        cm.__aexit__ = AsyncMock(return_value=False)

        def capture_client(service: str, **kwargs):
            captured.update(kwargs)
            return cm

        with patch(
            "fangorn.xylem.infrastructure.clients.bedrock_embeddings.aws_client",
            side_effect=capture_client,
        ):
            await client.embed("recent earthquakes")

        config = captured.get("config")
        assert config is not None, "no botocore config passed to the client"
        assert config.retries["max_attempts"] == 7
        assert config.retries["mode"] == "standard"
        assert config.connect_timeout == 3.0
        assert config.read_timeout == 11.0

    @pytest.mark.asyncio
    async def test_embed_batch_warns_when_some_inputs_degrade(self, monkeypatch):
        """A batch with any None vector emits one operator-visible warning — the
        "is embedding working?" signal, at the batch granularity that matters."""
        client = BedrockEmbeddingsClient(region_name="us-east-1")

        async def fake_embed(text: str):
            return [1.0, 2.0] if text == "ok" else None

        monkeypatch.setattr(client, "embed", fake_embed)
        with patch(
            "fangorn.xylem.infrastructure.clients.bedrock_embeddings.logger.warning"
        ) as warn:
            out = await client.embed_batch(["ok", "bad", "bad"])

        assert out == [[1.0, 2.0], None, None]
        warn.assert_called_once()
        assert "2/3" in warn.call_args.args[0]

    @pytest.mark.asyncio
    async def test_embed_batch_is_quiet_when_all_succeed(self, monkeypatch):
        client = BedrockEmbeddingsClient(region_name="us-east-1")

        async def fake_embed(text: str):
            return [1.0, 2.0]

        monkeypatch.setattr(client, "embed", fake_embed)
        with patch(
            "fangorn.xylem.infrastructure.clients.bedrock_embeddings.logger.warning"
        ) as warn:
            out = await client.embed_batch(["a", "b"])

        assert out == [[1.0, 2.0], [1.0, 2.0]]
        warn.assert_not_called()


@contextmanager
def _client_returning(
    vector: list[float],
    model_id: str = "amazon.nova-2-multimodal-embeddings-v1:0",
    expected_dims: int = 3072,
) -> Iterator[BedrockEmbeddingsClient]:
    """A client whose Bedrock invoke_model returns `vector` (Nova nested shape)."""
    client = BedrockEmbeddingsClient(
        model_id=model_id, region_name="us-east-1", expected_dims=expected_dims
    )
    payload = json.dumps({
        "embeddings": [{"embeddingType": "float", "embedding": vector}]
    }).encode()

    body = MagicMock()
    body.read = AsyncMock(return_value=payload)
    bedrock = AsyncMock()
    bedrock.invoke_model = AsyncMock(return_value={"body": body})
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=bedrock)
    client_cm.__aexit__ = AsyncMock(return_value=False)
    with patch(
        "fangorn.xylem.infrastructure.clients.bedrock_embeddings.aws_client",
        return_value=client_cm,
    ):
        yield client


class TestDimensionGuard:
    """expected_dims guards against a model silently changing output width — and
    is configurable so a production model swap can move the pin with it."""

    @pytest.mark.asyncio
    async def test_correct_dims_accepted(self):
        from fangorn.xylem.infrastructure.clients.bedrock_embeddings import (
            NOVA_MM_EMBED_DIMS,
        )

        vec = [0.01] * NOVA_MM_EMBED_DIMS
        with _client_returning(vec, expected_dims=NOVA_MM_EMBED_DIMS) as client:
            out = await client.embed("earthquake")
        assert out is not None and len(out) == NOVA_MM_EMBED_DIMS

    @pytest.mark.asyncio
    async def test_wrong_dims_rejected(self):
        """A vector of unexpected length is rejected (→ None), not stored —
        avoids a silent all-zeros-cosine failure after a model shape change."""
        with _client_returning([0.1, 0.2, 0.3], expected_dims=3072) as client:
            assert await client.embed("earthquake") is None

    @pytest.mark.asyncio
    async def test_expected_dims_zero_disables_check(self):
        """expected_dims=0 accepts any width — the escape hatch for an operator
        who does not want to pin the model's dimensionality."""
        with _client_returning([0.1] * 512, expected_dims=0) as client:
            out = await client.embed("earthquake")
        assert out is not None and len(out) == 512

    @pytest.mark.asyncio
    async def test_override_dims_matches_new_model(self):
        """A production model override supplies its own width; a vector of that
        width is accepted — the config knob for flipping the model in prod."""
        with _client_returning(
            [0.2] * 1024, model_id="amazon.titan-embed-text-v2:0", expected_dims=1024
        ) as client:
            out = await client.embed("earthquake")
        assert out is not None and len(out) == 1024
