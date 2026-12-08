"""Application port for discovery-grounded model resolution.

The registry is the one place that turns a model *selection* into a runnable
Strands model definition. It refuses to guess: a selection is resolved against
the discovered catalog — which already knows each model's provider, region, and
routing — before any provider model is built.
"""

from typing import Protocol

from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    IModelRoutingSession,
    ModelRef,
)


class ModelNotDiscoveredError(RuntimeError):
    """Raised when a selection has no matching model in the catalog.

    Also raised when a routing session is requested with no selectors at all
    (an empty ``list``), which is reported distinctly rather than as an empty
    selection string.
    """

    def __init__(self, selector: ModelRef | str | list[ModelRef | str]) -> None:
        self.selector = selector
        if isinstance(selector, list):
            super().__init__("No model selectors provided to resolve against.")
            return
        identity = selector.key if isinstance(selector, ModelRef) else selector
        super().__init__(f"No discovered model matches selection {identity!r}")


class ModelNotSelectableError(RuntimeError):
    """Raised when a selection resolves to a discovered but unusable model."""

    def __init__(self, model: DiscoveredModel) -> None:
        self.model = model
        reasons = "; ".join(model.disabled_reasons) or "not selectable"
        super().__init__(
            f"Discovered model {model.ref.model_id!r} is not selectable ({reasons})"
        )


class IModelRegistry(Protocol):
    """Provides Strands model definitions grounded in model discovery."""

    async def definitions(
        self, *, refresh_if_stale: bool = True
    ) -> list[DiscoveredModel]:
        """Return the selectable discovered models."""
        ...

    async def resolve(
        self, selector: ModelRef | str, *, refresh_if_stale: bool = True
    ) -> DiscoveredModel:
        """Resolve a selection to a selectable discovered model."""
        ...

    async def strands_model(
        self, selector: ModelRef | str, *, refresh_if_stale: bool = True
    ) -> object:
        """Return a Strands model definition for a resolved selection."""
        ...

    async def routing_session(
        self, selectors: list[ModelRef | str], *, refresh_if_stale: bool = True
    ) -> IModelRoutingSession:
        """Return an execution-scoped routing session over resolved selections."""
        ...


__all__ = [
    "IModelRegistry",
    "ModelNotDiscoveredError",
    "ModelNotSelectableError",
]
