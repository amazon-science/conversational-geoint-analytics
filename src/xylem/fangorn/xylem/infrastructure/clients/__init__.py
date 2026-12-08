"""External service clients for Xylem infrastructure."""

from fangorn.xylem.infrastructure.clients.bedrock_embeddings import (
    BedrockEmbeddingsClient,
    cosine_similarity,
)

__all__ = ["BedrockEmbeddingsClient", "cosine_similarity"]
