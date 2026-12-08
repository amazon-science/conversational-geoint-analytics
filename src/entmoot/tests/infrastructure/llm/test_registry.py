"""Discovery-grounded resolution of Strands model definitions."""

from datetime import UTC, datetime

import pytest

from fangorn.entmoot.domain.interfaces.model_registry import (
    ModelNotDiscoveredError,
    ModelNotSelectableError,
)
from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    ModelAvailability,
    ModelCapabilities,
    ModelCatalog,
    ModelRef,
)
from fangorn.entmoot.infrastructure.llm.registry import ModelRegistry


def _model(
    model_id: str,
    *,
    region: str = "us-east-1",
    provider: LLMProvider = LLMProvider.BEDROCK_RUNTIME,
    selectable: bool = True,
    api_surface: str | None = None,
) -> DiscoveredModel:
    return DiscoveredModel(
        ref=ModelRef(
            provider=provider,
            model_id=model_id,
            region=region,
            api_surface=api_surface,
        ),
        display_name=model_id,
        provider_name=provider.value,
        source_type="inference_profile",
        capabilities=ModelCapabilities(
            chat=True, seads=True, streaming=True, tool_use=True
        ),
        availability=ModelAvailability.AVAILABLE,
        selectable=selectable,
        disabled_reasons=[] if selectable else ["not authorized in this region"],
        discovered_at=datetime.now(UTC),
    )


class _Catalog:
    def __init__(self, models: list[DiscoveredModel]) -> None:
        self._catalog = ModelCatalog(models=models, refreshed_at=datetime.now(UTC))
        self.refresh_flags: list[bool] = []

    async def get_catalog(self, *, refresh_if_stale: bool = True) -> ModelCatalog:
        self.refresh_flags.append(refresh_if_stale)
        return self._catalog

    async def get_cached_catalog(self) -> ModelCatalog | None:
        return self._catalog

    async def refresh(self, **_kwargs: object) -> ModelCatalog:
        return self._catalog

    async def test_model(self, ref: ModelRef) -> object:  # pragma: no cover
        raise NotImplementedError


class _Factory:
    def __init__(self) -> None:
        self.created: list[ModelRef] = []
        self.sessions: list[list[ModelRef]] = []

    def create_model(self, model: object) -> object:
        assert isinstance(model, ModelRef)
        self.created.append(model)
        return ("model", model.key)

    def create_routing_session(self, candidates: list[ModelRef]) -> object:
        self.sessions.append(candidates)
        return ("session", [ref.key for ref in candidates])


def _registry(
    models: list[DiscoveredModel],
) -> tuple[ModelRegistry, _Catalog, _Factory]:
    catalog = _Catalog(models)
    factory = _Factory()
    return ModelRegistry(catalog, factory), catalog, factory


@pytest.mark.asyncio
async def test_definitions_returns_only_selectable_models() -> None:
    registry, _catalog, _factory = _registry([
        _model("a"),
        _model("b", selectable=False),
    ])

    definitions = await registry.definitions()

    assert [model.ref.model_id for model in definitions] == ["a"]


@pytest.mark.asyncio
async def test_strands_model_builds_from_the_discovered_ref() -> None:
    # A bare id resolves to the discovered ref, which carries the real region —
    # the registry never assumes a default.
    registry, _catalog, factory = _registry([_model("claude", region="eu-west-1")])

    model = await registry.strands_model("claude")

    assert factory.created[0].region == "eu-west-1"
    assert model == ("model", factory.created[0].key)


@pytest.mark.asyncio
async def test_resolve_raises_when_not_discovered() -> None:
    registry, _catalog, _factory = _registry([_model("claude")])

    with pytest.raises(ModelNotDiscoveredError):
        await registry.resolve("gpt-9")


@pytest.mark.asyncio
async def test_resolve_raises_when_discovered_but_not_selectable() -> None:
    registry, _catalog, _factory = _registry([_model("claude", selectable=False)])

    with pytest.raises(ModelNotSelectableError):
        await registry.resolve("claude")


@pytest.mark.asyncio
async def test_routing_session_resolves_each_selection_in_order() -> None:
    registry, _catalog, factory = _registry([_model("primary"), _model("secondary")])

    session = await registry.routing_session(["primary", "secondary"])

    assert [ref.model_id for ref in factory.sessions[0]] == ["primary", "secondary"]
    assert session == ("session", [ref.key for ref in factory.sessions[0]])


@pytest.mark.asyncio
async def test_strands_model_carries_recorded_surface_on_the_ref() -> None:
    # The discovered ref carries its recorded surface into create_model so the
    # adapter builds the right client — no separate surface channel.
    registry, _catalog, factory = _registry([
        _model("qwen", api_surface="chat_completions")
    ])

    await registry.strands_model("qwen")

    assert factory.created[0].api_surface == "chat_completions"


@pytest.mark.asyncio
async def test_routing_session_candidates_carry_recorded_surfaces() -> None:
    # Each resolved candidate ref keeps its recorded surface (or None); the
    # session receives the refs verbatim.
    registry, _catalog, factory = _registry([
        _model("openai.g5", api_surface="responses"),
        _model("qwen", api_surface="chat_completions"),
        _model("claude"),  # no recorded surface
    ])

    await registry.routing_session(["openai.g5", "qwen", "claude"])

    assert [ref.api_surface for ref in factory.sessions[0]] == [
        "responses",
        "chat_completions",
        None,
    ]


@pytest.mark.asyncio
async def test_routing_session_rejects_empty_selectors() -> None:
    registry, _catalog, factory = _registry([_model("primary")])

    with pytest.raises(ModelNotDiscoveredError, match="No model selectors provided"):
        await registry.routing_session([])
    assert factory.sessions == []


@pytest.mark.asyncio
async def test_routing_session_rejects_an_undiscovered_candidate() -> None:
    registry, _catalog, factory = _registry([_model("primary")])

    with pytest.raises(ModelNotDiscoveredError):
        await registry.routing_session(["primary", "ghost"])
    assert factory.sessions == []


@pytest.mark.asyncio
async def test_refresh_flag_is_forwarded_to_the_catalog() -> None:
    registry, catalog, _factory = _registry([_model("claude")])

    await registry.resolve("claude", refresh_if_stale=False)

    assert catalog.refresh_flags == [False]
