"""Embedding provider protocol for semantic tool search."""

from typing import Protocol, runtime_checkable


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Protocol for a text-embedding backend.

    The server registry uses this to embed tool text at registration and to
    embed a query at search time, so tool discovery can match on meaning rather
    than lexical overlap. Implementations live in infrastructure (e.g. a Bedrock
    client); the domain and the registry depend only on this port.

    Contract: methods return ``None`` (or a list with ``None`` entries) on
    failure rather than raising, so a degraded embedding backend falls back to
    lexical-only search instead of breaking registration or search.
    """

    @property
    def model_id(self) -> str:
        """Identifier of the underlying embedding model (for provenance)."""
        ...

    async def embed(self, text: str) -> list[float] | None:
        """Embed a single string, or return None if embedding failed."""
        ...

    async def embed_batch(self, texts: list[str]) -> list[list[float] | None]:
        """Embed several strings, one vector (or None) per input, order-aligned."""
        ...
