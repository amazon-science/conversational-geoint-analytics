"""Lineage store protocol.

Persistence contract for recording tool invocations and traversing the
dataset-lineage graph. The domain LineageService depends on this port;
infrastructure provides the PostgreSQL implementation.
"""

from abc import ABC, abstractmethod

from fangorn.xylem.domain.models.lineage import (
    INVOCATION_COMPLETE,
    InvocationRow,
    LineageEdgeRow,
)


class LineageStore(ABC):
    """Records tool invocations and traverses the lineage graph."""

    @abstractmethod
    async def record_invocation(
        self,
        workspace_id: str,
        invocation_id: str,
        execution_id: str | None,
        server_id: str,
        tool_name: str,
        input_dataset_ids: list[str],
        output_dataset_ids: list[str],
        arguments: dict | None = None,
        status: str = INVOCATION_COMPLETE,
        read_dataset_ids: list[str] | None = None,
    ) -> None:
        """Record a tool invocation, its dataset edges, and its reads atomically.

        A dataset id is attributed to the writing workspace, the only one a call
        reads, and an id it does not hold is skipped rather than recorded as a
        dangling edge.
        """
        ...

    @abstractmethod
    async def get_read_dataset_ids(
        self,
        workspace_ids: list[str],
        execution_ids: list[str],
    ) -> list[str]:
        """Objects whose data those executions' calls handed back, read-order."""
        ...

    @abstractmethod
    async def producing_invocation_id(
        self,
        workspace_ids: list[str],
        dataset_id: str,
    ) -> str | None:
        """Id of the most recent invocation recorded as producing a dataset."""
        ...

    @abstractmethod
    async def get_lineage_for_dataset(
        self,
        workspace_ids: list[str],
        dataset_id: str,
        direction: str = "both",
        depth: int = 10,
    ) -> tuple[list[InvocationRow], list[LineageEdgeRow]]:
        """Traverse the lineage graph centered on a dataset."""
        ...

    @abstractmethod
    async def get_invocations_for_execution(
        self,
        workspace_ids: list[str],
        execution_ids: list[str],
    ) -> tuple[list[InvocationRow], list[LineageEdgeRow]]:
        """Get all invocations and edges for one or more executions."""
        ...


__all__ = ["LineageStore"]
