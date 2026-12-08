"""Port for durable storage of context-offloaded payloads.

Offloading moves oversized payloads (large tool results, oversized user
messages) out of the model context, leaving an in-context reference the
model can retrieve on demand. Chat is stateless per-turn and workers are
replicated, so references must resolve on any worker at any later time —
in-process storage cannot satisfy this.

Mirrors the strands ``Storage`` protocol method-for-method rather than
importing it (domain must not depend on strands); both are structural
Protocols, so one implementation satisfies both and plugs directly into
``ContextOffloader(storage=...)``.

Contracts: content is opaque bytes (byte-exact round-trip, callers own
serialization); references are durable strings with no in-process state;
lifecycle/retention is an implementation concern, per the strands protocol.
"""

from typing import Protocol, runtime_checkable


@runtime_checkable
class IOffloadStorage(Protocol):
    """Durable store/retrieve for offloaded context payloads.

    Signature-compatible with the strands ``Storage`` protocol so that any
    implementation can be handed to ``ContextOffloader(storage=...)`` directly.
    """

    async def store(
        self, key: str, content: bytes, content_type: str = "text/plain"
    ) -> str:
        """Store a content blob and return a durable reference.

        Args:
            key: Caller-supplied identifier (e.g. tool-use id). Informational —
                the returned reference is the retrieval handle, not the key.
            content: Raw bytes, round-tripped exactly.
            content_type: MIME type of the content.

        Returns:
            A reference string resolvable by ``retrieve`` on any process.
        """
        ...

    async def retrieve(self, reference: str) -> tuple[bytes, str]:
        """Retrieve a stored blob by reference.

        Returns:
            Tuple of (content bytes, content type).

        Raises:
            KeyError: If the reference does not resolve (the contract the
                strands retrieval tool depends on).
        """
        ...


__all__ = ["IOffloadStorage"]
