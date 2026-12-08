"""Application port for platform model discovery and verification."""

from collections.abc import Callable
from typing import Protocol

from fangorn.entmoot.domain.models.llm import ModelCatalog, ModelRef, ModelTestResult


class IModelCatalogService(Protocol):
    """Discovers, caches, and verifies provider-qualified models."""

    async def get_catalog(self, *, refresh_if_stale: bool = True) -> ModelCatalog:
        """Return current discovery data, optionally refreshing stale data."""
        ...

    async def get_cached_catalog(self) -> ModelCatalog | None:
        """Return retained discovery data without provider calls."""
        ...

    async def refresh(
        self,
        *,
        previous: ModelCatalog | None = None,
        force: bool = True,
        region_scope: str | None = None,
    ) -> ModelCatalog:
        """Refresh provider discovery data.

        ``region_scope`` overrides the deployment's configured discovery scope
        for this one refresh; ``None`` uses the configured scope.
        """
        ...

    async def test_model(self, ref: ModelRef) -> ModelTestResult:
        """Verify the inference and tool-use contract for one model."""
        ...


class IModelCatalogStore(Protocol):
    """Durable persistence for discovered catalogs, keyed by discovery scope.

    The scope key encodes partition, region scope, and default region, so one
    deployment can retain distinct catalogs for distinct IAM postures.
    """

    async def load(self, scope_key: str) -> ModelCatalog | None:
        """Return the retained catalog for a scope, or None when absent."""
        ...

    async def save(self, scope_key: str, catalog: ModelCatalog) -> None:
        """Persist the catalog for a scope, replacing any prior snapshot."""
        ...

    async def update(
        self,
        scope_key: str,
        fn: Callable[[ModelCatalog | None], ModelCatalog | None],
    ) -> ModelCatalog | None:
        """Atomically read-modify-write the catalog for a scope.

        ``fn`` receives the current snapshot (``None`` when absent) and returns
        the catalog to persist, or ``None`` to leave the row unchanged. The read
        and the write are serialized against every other ``update`` on the same
        scope — across processes, not just within one — so concurrent writers
        cannot lose each other's changes. ``fn`` must be pure and synchronous:
        it may be invoked more than once if a concurrent first insert races.

        Returns:
            The catalog ``fn`` returned (and that was persisted), or ``None``
            when ``fn`` declined to write.
        """
        ...


__all__ = ["IModelCatalogService", "IModelCatalogStore"]
