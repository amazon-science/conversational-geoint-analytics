"""LLMModelFactory: provider dispatch, str coercion, session and adapter guards.

The factory is the production ``ILLMModelFactory`` injected at every composition
root. Its ``create_model`` dispatch — bare-``str`` back-compat coercion, foreign
routing-session rejection, and the unregistered-provider guard — is exercised
here with an injected fake-adapter mapping (no boto, no provider SDK).
"""

import pytest

from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.llm import (
    IModelRoutingSession,
    LLMProvider,
    ModelRef,
    ModelRoutingScope,
)
from fangorn.entmoot.infrastructure.llm import base
from fangorn.entmoot.infrastructure.llm.model_factory import LLMModelFactory
from fangorn.entmoot.infrastructure.llm.routing import ModelRoutingSession, RoutedModel


class _FakeModel:
    """Stand-in for a Strands model returned by an adapter."""


class _FakeAdapter(base.LLMProviderAdapter):
    provider = LLMProvider.BEDROCK_RUNTIME

    def __init__(self) -> None:
        self.created: list[ModelRef] = []

    def create_model(self, ref: ModelRef) -> _FakeModel:
        self.created.append(ref)
        return _FakeModel()

    def is_candidate_failure(self, error: Exception) -> bool:
        return isinstance(error, TimeoutError)


def _factory(
    adapter: _FakeAdapter | None = None,
) -> tuple[LLMModelFactory, _FakeAdapter]:
    adapter = adapter or _FakeAdapter()
    factory = LLMModelFactory(
        EntmootConfig(aws_region="us-east-1"),
        adapters={LLMProvider.BEDROCK_RUNTIME: adapter},
    )
    return factory, adapter


def test_bare_str_coerces_to_regional_bedrock_runtime_ref() -> None:
    factory, adapter = _factory()

    model = factory.create_model("anthropic.claude-sonnet-4-6")

    assert isinstance(model, _FakeModel)
    assert len(adapter.created) == 1
    ref = adapter.created[0]
    assert ref.provider == LLMProvider.BEDROCK_RUNTIME
    assert ref.model_id == "anthropic.claude-sonnet-4-6"
    assert ref.region == "us-east-1"
    assert ref.routing_scope == ModelRoutingScope.REGIONAL


def test_model_ref_delegates_to_the_providers_adapter() -> None:
    factory, adapter = _factory()
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="us.anthropic.claude-sonnet-4-6",
        region="us-west-2",
    )

    model = factory.create_model(ref)

    assert isinstance(model, _FakeModel)
    assert adapter.created == [ref]


def test_create_provider_model_passes_the_ref_surface_to_the_adapter() -> None:
    factory, adapter = _factory()
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="qwen.q3",
        region="us-east-1",
        api_surface="chat_completions",
    )

    factory.create_provider_model(ref)

    assert adapter.created[-1].api_surface == "chat_completions"


def test_routing_session_from_this_factory_builds_a_routed_model() -> None:
    factory, _ = _factory()
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="us.anthropic.claude-sonnet-4-6",
        region="us-east-1",
    )
    session = factory.create_routing_session([ref])

    assert isinstance(session, ModelRoutingSession)
    assert isinstance(factory.create_model(session), RoutedModel)


def test_routing_session_builds_candidate_on_its_ref_surface() -> None:
    factory, adapter = _factory()
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="qwen.q3",
        region="us-east-1",
        api_surface="chat_completions",
    )
    session = factory.create_routing_session([ref])

    # Building the candidate model hands the surface-bearing ref to the adapter.
    session.model_for(ref)
    assert adapter.created[-1].api_surface == "chat_completions"


def test_foreign_routing_session_is_rejected() -> None:
    factory, _ = _factory()

    class _ForeignSession:
        candidates: list[ModelRef] = []
        attempted: list[ModelRef] = []
        bound_ref: ModelRef | None = None

    foreign = _ForeignSession()
    assert isinstance(foreign, IModelRoutingSession)
    with pytest.raises(TypeError, match="not created by this factory"):
        factory.create_model(foreign)


def test_unregistered_provider_raises_value_error() -> None:
    factory, _ = _factory()
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_MANTLE,
        model_id="gpt-oss",
        region="us-east-1",
    )
    with pytest.raises(ValueError, match="No adapter registered"):
        factory.create_model(ref)


def test_is_candidate_failure_dispatches_to_the_ref_provider() -> None:
    factory, _ = _factory()
    ref = ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id="anthropic.claude-sonnet-4-6",
        region="us-east-1",
    )
    assert factory.is_candidate_failure(ref, TimeoutError()) is True
    assert factory.is_candidate_failure(ref, ValueError()) is False


class _RefreshableAdapter(_FakeAdapter):
    """Adapter exposing the optional refresh_overrides capability."""

    provider = LLMProvider.OPENAI_COMPATIBLE

    def __init__(self) -> None:
        super().__init__()
        self.refresh_calls = 0

    async def refresh_overrides(self) -> None:
        self.refresh_calls += 1


@pytest.mark.asyncio
async def test_refresh_provider_overrides_calls_adapters_that_support_it() -> None:
    # The worker calls this per execution so an adapter (e.g. openai_compatible)
    # picks up an admin-stored override without running discovery/probe.
    refreshable = _RefreshableAdapter()
    plain = _FakeAdapter()  # inherits the no-op refresh_overrides
    factory = LLMModelFactory(
        EntmootConfig(aws_region="us-east-1"),
        adapters={
            LLMProvider.OPENAI_COMPATIBLE: refreshable,
            LLMProvider.BEDROCK_RUNTIME: plain,
        },
    )

    await factory.refresh_provider_overrides()

    assert refreshable.refresh_calls == 1


@pytest.mark.asyncio
async def test_refresh_provider_overrides_is_a_noop_without_capable_adapters() -> None:
    factory, _ = _factory()  # only the plain _FakeAdapter

    await factory.refresh_provider_overrides()  # must not raise
