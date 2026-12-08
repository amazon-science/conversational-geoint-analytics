"""Discovery-grounded registry of Strands model definitions.

Bridges model discovery (what the platform can actually invoke, and where) to
provider construction (how to build a Strands model). Every runnable model the
platform hands out is resolved against the discovered catalog first, so callers
select a model by id or reference and never guess its provider or region.
"""

from strands.models.model import Model

from fangorn.entmoot.domain.interfaces.llm_model_factory import ILLMModelFactory
from fangorn.entmoot.domain.interfaces.model_catalog import IModelCatalogService
from fangorn.entmoot.domain.interfaces.model_registry import (
    ModelNotDiscoveredError,
    ModelNotSelectableError,
)
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    IModelRoutingSession,
    ModelCatalog,
    ModelRef,
)


class ModelRegistry:
    """Turns a model selection into a Strands definition, grounded in discovery."""

    def __init__(
        self,
        catalog: IModelCatalogService,
        factory: ILLMModelFactory,
    ) -> None:
        self._catalog = catalog
        self._factory = factory

    async def definitions(
        self, *, refresh_if_stale: bool = True
    ) -> list[DiscoveredModel]:
        """Return the selectable discovered models."""
        catalog = await self._catalog.get_catalog(refresh_if_stale=refresh_if_stale)
        return [model for model in catalog.models if model.selectable]

    async def resolve(
        self, selector: ModelRef | str, *, refresh_if_stale: bool = True
    ) -> DiscoveredModel:
        """Resolve a selection to a selectable discovered model."""
        catalog = await self._catalog.get_catalog(refresh_if_stale=refresh_if_stale)
        return self._resolve_in(catalog, selector)

    async def strands_model(
        self, selector: ModelRef | str, *, refresh_if_stale: bool = True
    ) -> Model:
        """Build the Strands model for a resolved selection."""
        model = await self.resolve(selector, refresh_if_stale=refresh_if_stale)
        return self._factory.create_model(model.ref)

    async def routing_session(
        self, selectors: list[ModelRef | str], *, refresh_if_stale: bool = True
    ) -> IModelRoutingSession:
        """Build a routing session over resolved selections, preserving order."""
        if not selectors:
            raise ModelNotDiscoveredError(selectors)
        catalog = await self._catalog.get_catalog(refresh_if_stale=refresh_if_stale)
        refs: list[ModelRef] = [
            self._resolve_in(catalog, selector).ref for selector in selectors
        ]
        return self._factory.create_routing_session(refs)

    @staticmethod
    def _resolve_in(catalog: ModelCatalog, selector: ModelRef | str) -> DiscoveredModel:
        found = catalog.find(selector)
        if found is None:
            raise ModelNotDiscoveredError(selector)
        if not found.selectable:
            raise ModelNotSelectableError(found)
        return found


__all__ = ["ModelRegistry"]
