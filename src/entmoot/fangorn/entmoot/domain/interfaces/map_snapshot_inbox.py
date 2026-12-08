"""Port for the browser's replies to ``ui.snapshot()`` requests."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from fangorn.entmoot.domain.models.map_snapshot import MapSnapshotSubmission


@runtime_checkable
class IMapSnapshotInbox(Protocol):
    """Cross-process mailbox between the API (browser reply) and the worker.

    The API process receives the browser's POST; the sandbox waiting for it runs
    in a worker process. At most one image and one error per
    ``(execution_id, request_id)``; an image wins over an error.
    """

    @property
    def wait_s(self) -> float:
        """How long a ``ui.snapshot()`` call waits for the reply."""
        ...

    async def deliver(
        self,
        execution_id: str,
        request_id: str,
        submission: MapSnapshotSubmission,
    ) -> bool:
        """Store a reply. False if a reply of the same kind was already stored."""
        ...

    async def wait_for(
        self,
        execution_id: str,
        request_id: str,
        timeout_s: float,
    ) -> MapSnapshotSubmission | None:
        """Wait up to ``timeout_s`` for the reply; None if none arrived.

        An error is returned only if no image arrives within the grace period.
        """
        ...
