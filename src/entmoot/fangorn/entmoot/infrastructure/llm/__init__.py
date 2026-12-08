"""LLM provider discovery, model construction, and routing.

Provider-specific behavior lives behind ``LLMProviderAdapter`` (see ``base``);
the catalog, registry, model factory, and routing session are provider-neutral.
Add a provider by writing one adapter module and registering it in
``create_provider_adapters``.
"""

from fangorn.entmoot.infrastructure.llm.base import (
    LLMProviderAdapter,
    ModelToolProbeError,
    ProviderDiscovery,
)
from fangorn.entmoot.infrastructure.llm.catalog import ModelCatalogService
from fangorn.entmoot.infrastructure.llm.model_factory import (
    LLMModelFactory,
    create_provider_adapters,
)
from fangorn.entmoot.infrastructure.llm.registry import ModelRegistry
from fangorn.entmoot.infrastructure.llm.routing import (
    LLMNotConfiguredError,
    ModelRoutingSession,
    RoutedModel,
)

__all__ = [
    "LLMModelFactory",
    "LLMNotConfiguredError",
    "LLMProviderAdapter",
    "ModelCatalogService",
    "ModelRegistry",
    "ModelRoutingSession",
    "ModelToolProbeError",
    "ProviderDiscovery",
    "RoutedModel",
    "create_provider_adapters",
]
