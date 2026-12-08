"""Discovery-grounded selection matching on the model catalog."""

from datetime import UTC, datetime

from fangorn.entmoot.domain.models.llm import (
    DiscoveredModel,
    LLMProvider,
    ModelAvailability,
    ModelCapabilities,
    ModelCatalog,
    ModelRef,
)


def _model(
    model_id: str,
    *,
    region: str = "us-east-1",
    provider: LLMProvider = LLMProvider.BEDROCK_RUNTIME,
    selectable: bool = True,
) -> DiscoveredModel:
    return DiscoveredModel(
        ref=ModelRef(provider=provider, model_id=model_id, region=region),
        display_name=model_id,
        provider_name=provider.value,
        source_type="inference_profile",
        capabilities=ModelCapabilities(
            chat=True, seads=True, streaming=True, tool_use=True
        ),
        availability=ModelAvailability.AVAILABLE,
        selectable=selectable,
        discovered_at=datetime.now(UTC),
    )


def _catalog(models: list[DiscoveredModel]) -> ModelCatalog:
    return ModelCatalog(models=models, refreshed_at=datetime.now(UTC))


def test_find_by_ref_matches_exact_identity() -> None:
    east = _model("global.anthropic.claude", region="us-east-1")
    west = _model("global.anthropic.claude", region="us-west-2")
    catalog = _catalog([east, west])

    found = catalog.find(west.ref)

    assert found is west


def test_find_by_ref_returns_none_when_absent() -> None:
    catalog = _catalog([_model("global.anthropic.claude")])
    missing = ModelRef(
        provider=LLMProvider.BEDROCK_MANTLE, model_id="gpt", region="us-west-2"
    )

    assert catalog.find(missing) is None


def test_find_by_id_prefers_selectable() -> None:
    unusable = _model("global.anthropic.claude", region="us-west-2", selectable=False)
    usable = _model("global.anthropic.claude", region="us-east-1", selectable=True)
    catalog = _catalog([unusable, usable])

    assert catalog.find("global.anthropic.claude") is usable


def test_find_by_id_is_deterministic_across_selectable_matches() -> None:
    east = _model("global.anthropic.claude", region="us-east-1")
    west = _model("global.anthropic.claude", region="us-west-2")

    forward = _catalog([east, west]).find("global.anthropic.claude")
    reversed_ = _catalog([west, east]).find("global.anthropic.claude")

    assert forward is not None and reversed_ is not None
    assert forward.ref.key == reversed_.ref.key


def test_find_by_id_returns_none_when_absent() -> None:
    catalog = _catalog([_model("global.anthropic.claude")])

    assert catalog.find("does-not-exist") is None
