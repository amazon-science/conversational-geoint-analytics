"""Workspace metadata store protocol."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Coroutine
from typing import Any

from fangorn.heartwood.models import DatasetStatusUpdate
from fangorn.heartwood.models.annotation import AnnotationPatch
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.utils.pagination import KeysetKey


class WorkspaceMetadataStore(ABC):
    """Abstract base class for workspace-scoped dataset metadata storage.

    This class defines the interface for storing and retrieving dataset
    metadata within workspaces. Implementations can use different backends
    (S3, PostgreSQL, etc.) while maintaining a consistent API.

    Lifecycle:
        All implementations must support initialize() and close() for
        consistent resource management.
    """

    @abstractmethod
    async def initialize(self) -> None:
        """Initialize the metadata store.

        Must be called before using any other methods. Implementations
        should set up connections, pools, or other resources here.
        """
        ...

    @abstractmethod
    async def close(self) -> None:
        """Close the metadata store and release resources.

        Should be called during application shutdown to clean up
        connections, pools, or other resources.
        """
        ...

    @abstractmethod
    async def list_datasets(
        self,
        workspace_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
        include_hidden: bool = False,
        source: str | None = None,
        structure: str | None = None,
    ) -> list[WorkspaceObjectMeta]:
        """List datasets in a workspace, most recent first.

        Pagination, visibility, and source/structure filtering are pushed into
        SQL so cost scales with the page size, not the workspace size. Without
        this a large workspace (observed: 279 datasets) fetches +
        deserializes every row on every call, slowing the UI table and
        plans/aspen.

        Args:
            workspace_id: The workspace identifier
            limit: Max rows to return. None means no limit (callers that truly
                need every row, e.g. GC; prefer a bounded page otherwise).
            offset: Rows to skip, for pagination.
            include_hidden: When False (default), expired and EMPTY datasets are
                filtered in SQL and never fetched. Set True to include them.
            source: If set, only datasets whose metadata.source matches.
            structure: If set, only datasets whose metadata.structure matches.

        Returns:
            List of dataset metadata objects, newest first.
        """
        ...

    @abstractmethod
    async def count_datasets(
        self,
        workspace_ids: list[str],
        *,
        include_hidden: bool = False,
    ) -> int:
        """Count datasets across workspaces without fetching rows.

        Lets callers report a total for pagination metadata without paying the
        fetch-and-deserialize cost of pulling every row.

        Args:
            workspace_ids: Workspaces to count across.
            include_hidden: When False (default), expired/EMPTY are excluded so
                the count matches what list_datasets returns.

        Returns:
            Number of matching datasets.
        """
        ...

    @abstractmethod
    async def list_datasets_keyset(
        self,
        workspace_ids: list[str],
        *,
        limit: int,
        after: KeysetKey | None = None,
        include_hidden: bool = False,
        source: str | None = None,
        structure: str | None = None,
    ) -> tuple[list[WorkspaceObjectMeta], KeysetKey | None]:
        """One page of datasets, seeking past a row instead of skipping rows.

        Prefer this over offset pagination for any list a client scrolls while
        it is being written to. An offset names a position, so rows inserted
        between two page reads shift every later page and the reader skips
        exactly as many rows as were inserted; it also forces a client to
        re-read every loaded page to refresh any of them. A key names a row, so
        pages already read stay valid.

        Args:
            workspace_ids: Workspaces to query.
            limit: Page size. One extra row is read internally to detect more.
            after: Resume past this row's key; None starts at the newest.
            include_hidden: When False (default), expired/EMPTY excluded in SQL.
            source: If set, only datasets whose metadata.source matches.
            structure: If set, only datasets whose metadata.structure matches.

        Returns:
            The page (newest first) and the key to resume from, which is set
            only when further rows exist.
        """
        ...

    @abstractmethod
    async def get_datasets_by_ids(
        self, workspace_ids: list[str], dataset_ids: list[str]
    ) -> list[WorkspaceObjectMeta]:
        """Fetch metadata for specific datasets by ID across workspaces.

        Args:
            workspace_ids: Workspaces to search
            dataset_ids: Dataset identifiers to fetch

        Returns:
            Metadata for the datasets that were found
        """
        ...

    @abstractmethod
    async def get_dataset(
        self, workspace_id: str, dataset_id: str
    ) -> WorkspaceObjectMeta | None:
        """Get metadata for a specific dataset.

        Args:
            workspace_id: The workspace identifier
            dataset_id: The dataset identifier

        Returns:
            Dataset metadata or None if not found
        """
        ...

    @abstractmethod
    async def put_dataset(self, workspace_id: str, meta: WorkspaceObjectMeta) -> None:
        """Store dataset metadata.

        Args:
            workspace_id: The workspace identifier
            meta: Dataset metadata to store
        """
        ...

    @abstractmethod
    async def delete_dataset(self, workspace_id: str, dataset_id: str) -> bool:
        """Delete dataset metadata.

        Args:
            workspace_id: The workspace identifier
            dataset_id: The dataset identifier

        Returns:
            True if deleted, False if not found
        """
        ...

    @abstractmethod
    async def update_status(
        self,
        workspace_id: str,
        dataset_id: str,
        update: DatasetStatusUpdate,
    ) -> WorkspaceObjectMeta | None:
        """Update the status of a dataset.

        Args:
            workspace_id: The workspace identifier
            dataset_id: The dataset identifier
            update: The status update to apply

        Returns:
            Updated dataset metadata or None if not found
        """
        ...

    @abstractmethod
    async def update_annotations(
        self,
        workspace_id: str,
        dataset_id: str,
        annotations: list[dict],
    ) -> WorkspaceObjectMeta | None:
        """Replace annotations on a dataset.

        Args:
            workspace_id: The workspace identifier
            dataset_id: The dataset identifier
            annotations: Full list of annotations to set

        Returns:
            Updated dataset metadata or None if not found
        """
        ...

    @abstractmethod
    async def merge_annotations(
        self,
        workspace_id: str,
        dataset_id: str,
        patches: list[AnnotationPatch],
    ) -> WorkspaceObjectMeta | None:
        """Atomically merge annotation patches into a dataset.

        Reads current annotations under row lock, applies upsert/delete
        operations, and writes the merged result in one transaction.

        Args:
            workspace_id: The workspace identifier.
            dataset_id: The dataset identifier.
            patches: Typed patch operations (upsert or delete by key).

        Returns:
            Updated dataset metadata or None if not found.
        """
        ...

    @abstractmethod
    async def atomic_update(
        self,
        workspace_id: str,
        dataset_id: str,
        mutate: Callable[
            [WorkspaceObjectMeta], Coroutine[Any, Any, WorkspaceObjectMeta]
        ],
    ) -> WorkspaceObjectMeta | None:
        """Read-modify-write a dataset row under row lock.

        Implementations must hold a row-level lock (e.g. SELECT FOR UPDATE)
        for the duration of the mutate callback to prevent lost-update races.

        Args:
            workspace_id: The workspace identifier.
            dataset_id: The dataset identifier.
            mutate: Async callable that receives the locked metadata and returns
                the modified version to be persisted.

        Returns:
            The updated metadata, or None if the dataset was not found.
        """
        ...

    @abstractmethod
    async def search_datasets(
        self,
        workspace_ids: list[str],
        query: str | None = None,
        dataset_type: str | None = None,
        source: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[tuple[WorkspaceObjectMeta, float]]:
        """Search datasets across multiple workspaces with full-text search.

        Args:
            workspace_ids: Workspaces to search across
            query: Full-text search query (optional, browse mode if None)
            dataset_type: Filter by dataset type (SPATIAL, TABULAR)
            source: Filter by data source
            limit: Maximum results
            offset: Pagination offset

        Returns:
            List of (WorkspaceObjectMeta, relevance_score) tuples, scores normalized 0-1
        """
        ...
