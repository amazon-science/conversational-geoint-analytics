"""Open/closed property: every provider has exactly one registered adapter."""

import pytest
from pydantic import ValidationError

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.llm import LLMProvider
from fangorn.entmoot.infrastructure.llm import base
from fangorn.entmoot.infrastructure.llm.aws import DiscoveryScope
from fangorn.entmoot.infrastructure.llm.model_factory import (
    LLMModelFactory,
    create_provider_adapters,
)


def test_discovery_scope_rejects_an_unknown_region_scope() -> None:
    with pytest.raises(ValidationError):
        DiscoveryScope(region_scope="single_region")


def test_every_provider_has_a_registered_adapter() -> None:
    # A new LLMProvider member fails this until its adapter is registered —
    # the guard that keeps "add a provider" a one-module change honest.
    adapters = create_provider_adapters(config=EntmootConfig())
    assert set(adapters) == set(LLMProvider)


def test_each_adapter_declares_its_own_provider() -> None:
    adapters = create_provider_adapters(config=EntmootConfig())
    for provider, adapter in adapters.items():
        assert adapter.provider is provider


def test_settings_store_is_threaded_to_the_openai_compatible_adapter() -> None:
    # Only openai_compatible reads LLMSettings.openai_gateway; the Bedrock
    # adapters have no concept of a stored override.
    class _FakeStore:
        async def get(self) -> object:
            raise AssertionError("not called by this test")

    store = _FakeStore()
    adapters = create_provider_adapters(config=EntmootConfig(), settings_store=store)

    assert adapters[LLMProvider.OPENAI_COMPATIBLE]._settings_store is store


def test_settings_store_defaults_to_none() -> None:
    adapters = create_provider_adapters(config=EntmootConfig())

    assert adapters[LLMProvider.OPENAI_COMPATIBLE]._settings_store is None


def _region_scoped_adapters(adapters: dict) -> list:
    """Adapters that fan out over AWS regions (excludes OpenAI-compatible)."""
    return [
        adapter for adapter in adapters.values() if hasattr(adapter, "_region_scope")
    ]


def test_parallel_region_limit_defaults_to_config() -> None:
    adapters = create_provider_adapters(
        config=EntmootConfig(catalog_max_parallel_regions=3)
    )

    scoped = _region_scoped_adapters(adapters)
    assert scoped
    assert {adapter._max_parallel for adapter in scoped} == {3}


def test_parallel_region_limit_allows_an_explicit_override() -> None:
    adapters = create_provider_adapters(
        config=EntmootConfig(catalog_max_parallel_regions=3),
        scope=DiscoveryScope(max_parallel_regions=2),
    )

    scoped = _region_scoped_adapters(adapters)
    assert scoped
    assert {adapter._max_parallel for adapter in scoped} == {2}


def test_region_scope_defaults_to_single_region() -> None:
    adapters = create_provider_adapters(config=EntmootConfig())

    scoped = _region_scoped_adapters(adapters)
    assert scoped
    assert {adapter._region_scope for adapter in scoped} == {"single-region"}


def test_region_scope_allows_an_explicit_override() -> None:
    adapters = create_provider_adapters(
        config=EntmootConfig(),
        scope=DiscoveryScope(region_scope="all-regions"),
    )

    scoped = _region_scoped_adapters(adapters)
    assert scoped
    assert {adapter._region_scope for adapter in scoped} == {"all-regions"}


def test_startup_warnings_fire_for_a_gateway_with_no_auth() -> None:
    config = EntmootConfig(openai_base_url="https://gateway.example/v1")
    factory = LLMModelFactory(config)

    logged: list[tuple[str, dict]] = []

    class _Logger:
        def warning(self, message: str, **fields: object) -> None:
            logged.append((message, dict(fields)))

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("fangorn.entmoot.infrastructure.llm.model_factory.logger", _Logger())
        factory.log_startup_warnings()

    assert len(logged) == 1
    message, fields = logged[0]
    assert "neither an API key nor a client certificate" in message
    assert fields["provider"] == LLMProvider.OPENAI_COMPATIBLE.value


def test_startup_warnings_are_silent_for_a_bedrock_only_deploy() -> None:
    factory = LLMModelFactory(EntmootConfig())

    logged: list[str] = []

    class _Logger:
        def warning(self, message: str, **_fields: object) -> None:
            logged.append(message)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("fangorn.entmoot.infrastructure.llm.model_factory.logger", _Logger())
        factory.log_startup_warnings()

    assert logged == []


async def test_aclose_closes_every_adapter() -> None:
    # aclose() through the factory — the only path composition roots use.
    class _ClosableAdapter(base.LLMProviderAdapter):
        provider = LLMProvider.OPENAI_COMPATIBLE

        def __init__(self) -> None:
            self.close_count = 0

        async def aclose(self) -> None:
            self.close_count += 1

    class _NonClosableAdapter(base.LLMProviderAdapter):
        provider = LLMProvider.BEDROCK_RUNTIME

    closable = _ClosableAdapter()
    non_closable = _NonClosableAdapter()
    factory = LLMModelFactory(
        EntmootConfig(),
        adapters={
            LLMProvider.OPENAI_COMPATIBLE: closable,
            LLMProvider.BEDROCK_RUNTIME: non_closable,
        },
    )

    await factory.aclose()

    assert closable.close_count == 1


def test_factory_delegates_startup_warnings_to_its_adapters() -> None:
    config = EntmootConfig(openai_base_url="https://gateway.example/v1")
    factory = LLMModelFactory(config)

    logged: list[str] = []

    class _Logger:
        def warning(self, message: str, **_fields: object) -> None:
            logged.append(message)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("fangorn.entmoot.infrastructure.llm.model_factory.logger", _Logger())
        factory.log_startup_warnings()

    assert len(logged) == 1
