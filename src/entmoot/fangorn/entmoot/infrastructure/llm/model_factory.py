"""ILLMModelFactory implementation dispatching to provider adapters.

The application layer depends only on the ``ILLMModelFactory`` port; this
factory owns the ``LLMProvider`` → adapter mapping and never branches on the
provider itself beyond looking one up.

This module is also the composition root for the adapter registry
(``create_provider_adapters``): it may import both the ``base`` port and the
concrete adapters because nothing imports it back, so the mapping is assembled
here with ordinary top-level imports rather than from ``base`` (which the
adapters import transitively, and so cannot import them without a cycle).
"""

from __future__ import annotations

from collections.abc import Mapping

from strands.models.model import Model

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.interfaces.llm_settings_store import ILLMSettingsStore
from fangorn.entmoot.domain.models.llm import (
    IModelRoutingSession,
    LLMProvider,
    ModelRef,
    ModelSelector,
)
from fangorn.entmoot.infrastructure.llm.aws import DiscoveryScope
from fangorn.entmoot.infrastructure.llm.base import LLMProviderAdapter
from fangorn.entmoot.infrastructure.llm.bedrock_mantle import BedrockMantleAdapter
from fangorn.entmoot.infrastructure.llm.bedrock_runtime import BedrockRuntimeAdapter
from fangorn.entmoot.infrastructure.llm.openai_compatible import OpenAICompatibleAdapter
from fangorn.entmoot.infrastructure.llm.routing import ModelRoutingSession, RoutedModel
from fangorn.heartwood.logging import logger


def create_provider_adapters(
    *,
    config: EntmootConfig,
    scope: DiscoveryScope | None = None,
    settings_store: ILLMSettingsStore | None = None,
) -> dict[LLMProvider, LLMProviderAdapter]:
    """Build one adapter per supported provider.

    ``scope`` overrides the discovery posture for this build; its unset region
    and concurrency fields fall back to ``config``. ``settings_store`` lets the
    ``openai_compatible`` adapter read an admin-stored gateway override on top
    of its static env config; omitted, it's env-config-only.
    """
    scope = scope or DiscoveryScope()
    region = scope.default_region or config.aws_region
    parallel_regions = (
        config.catalog_max_parallel_regions
        if scope.max_parallel_regions is None
        else scope.max_parallel_regions
    )
    adapters: dict[LLMProvider, LLMProviderAdapter] = {
        LLMProvider.BEDROCK_RUNTIME: BedrockRuntimeAdapter(
            config=config,
            region_scope=scope.region_scope,
            default_region=region,
            max_parallel_regions=parallel_regions,
            regions=scope.regions,
        ),
        LLMProvider.BEDROCK_MANTLE: BedrockMantleAdapter(
            config=config,
            region_scope=scope.region_scope,
            default_region=region,
            max_parallel_regions=parallel_regions,
            regions=scope.regions,
        ),
        LLMProvider.OPENAI_COMPATIBLE: OpenAICompatibleAdapter(
            config=config, settings_store=settings_store
        ),
    }
    missing = set(LLMProvider) - set(adapters)
    if missing:
        raise ValueError(
            "No adapter registered for providers: "
            f"{sorted(provider.value for provider in missing)}"
        )
    return adapters


def log_provider_startup_warnings(
    adapters: Mapping[LLMProvider, LLMProviderAdapter],
) -> None:
    """Emit each adapter's configuration warning once at process startup.

    Adapters report a valid-but-likely-wrong auth config via ``auth_warning()``
    (``None`` when there is nothing to warn about); only openai_compatible does.
    """
    for provider, adapter in adapters.items():
        message = adapter.auth_warning()
        if message:
            logger.warning(message, provider=provider.value)


class LLMModelFactory:
    """Builds Strands models and routing sessions from provider adapters."""

    def __init__(
        self,
        config: EntmootConfig | None = None,
        *,
        adapters: Mapping[LLMProvider, LLMProviderAdapter] | None = None,
        settings_store: ILLMSettingsStore | None = None,
    ) -> None:
        self._config = config or EntmootConfig()
        self._adapters = adapters or create_provider_adapters(
            config=self._config, settings_store=settings_store
        )

    def log_startup_warnings(self) -> None:
        """Emit each adapter's configuration warning once (composition-root use)."""
        log_provider_startup_warnings(self._adapters)

    async def aclose(self) -> None:
        """Close any adapter that owns long-lived clients (composition-root use)."""
        for adapter in self._adapters.values():
            await adapter.aclose()

    async def refresh_provider_overrides(self) -> None:
        """Refresh each adapter's admin-stored overrides; the worker calls it per execution."""
        for adapter in self._adapters.values():
            await adapter.refresh_overrides()

    def create_routing_session(self, candidates: list[ModelRef]) -> ModelRoutingSession:
        """Create execution-scoped fallback and binding state."""
        return ModelRoutingSession(candidates, self)

    def create_model(self, model: ModelSelector) -> Model:
        """Create a concrete provider model or a routed execution model."""
        if isinstance(model, IModelRoutingSession):
            if not isinstance(model, ModelRoutingSession):
                raise TypeError("Routing session was not created by this factory")
            return RoutedModel(model)
        if isinstance(model, str):
            model = ModelRef(
                provider=LLMProvider.BEDROCK_RUNTIME,
                model_id=model,
                region=self._config.aws_region,
            )
        return self.create_provider_model(model)

    def create_provider_model(self, ref: ModelRef) -> Model:
        """Build the concrete Strands model for one reference (routing hook)."""
        return self._require_adapter(ref).create_model(ref)

    def is_candidate_failure(self, ref: ModelRef, error: Exception) -> bool:
        """Whether the ref's provider permits fallback after this error."""
        return self._require_adapter(ref).is_candidate_failure(error)

    def _require_adapter(self, ref: ModelRef) -> LLMProviderAdapter:
        adapter = self._adapters.get(ref.provider)
        if adapter is None:
            raise ValueError(
                f"No adapter registered for provider {ref.provider.value!r}"
            )
        return adapter


__all__ = [
    "LLMModelFactory",
    "create_provider_adapters",
]
