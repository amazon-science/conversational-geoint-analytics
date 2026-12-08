"""Execution-scoped LLM routing and fallback tests."""

from collections.abc import AsyncIterator

import httpx
import pytest
from botocore.exceptions import BotoCoreError
from openai import APIConnectionError
from strands.models.model import Model

from fangorn.entmoot.domain.models.llm import LLMProvider, ModelRef
from fangorn.entmoot.infrastructure.llm.routing import (
    ModelRoutingSession,
    RoutedModel,
)


def _ref(model_id: str) -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id=model_id,
        region="us-east-1",
    )


class _Model(Model):
    def __init__(
        self,
        events: list[dict] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.events = events or []
        self.error = error
        self.calls = 0

    def update_config(self, **_model_config) -> None:
        pass

    def get_config(self) -> dict:
        return {}

    async def structured_output(self, *_args, **_kwargs) -> AsyncIterator[dict]:
        # Mirror stream() so the shared _route_stream engine can be driven
        # through the structured_output entry point too.
        self.calls += 1
        for event in self.events:
            yield event
        if self.error is not None:
            raise self.error

    async def stream(self, *_args, **_kwargs) -> AsyncIterator[dict]:
        self.calls += 1
        for event in self.events:
            yield event
        if self.error is not None:
            raise self.error


class _Factory:
    """Stand-in provider factory: the adapter classifies candidate failures.

    ``candidate_failures`` mimics one provider adapter's ``is_candidate_failure``
    contract, so routing-mechanic tests stay independent of any real adapter's
    error taxonomy.
    """

    def __init__(
        self,
        models: dict[str, _Model | Exception],
        *,
        candidate_failures: tuple[type[Exception], ...] = (),
    ) -> None:
        self.models = models
        self.created: list[str] = []
        self._candidate_failures = candidate_failures

    def create_provider_model(self, ref: ModelRef) -> Model:
        self.created.append(ref.model_id)
        model = self.models[ref.model_id]
        if isinstance(model, Exception):
            raise model
        return model

    def is_candidate_failure(self, ref: ModelRef, error: Exception) -> bool:
        return isinstance(error, self._candidate_failures)


async def _collect(model: RoutedModel) -> list[dict]:
    return [event async for event in model.stream([])]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "primary_error",
    [
        TimeoutError("timed out"),
        httpx.ConnectError(
            "connection failed",
            request=httpx.Request("POST", "https://example.test"),
        ),
        APIConnectionError(request=httpx.Request("POST", "https://example.test")),
    ],
)
async def test_pre_output_transport_failure_uses_fallback(
    primary_error: Exception,
) -> None:
    primary = _ref("primary")
    fallback = _ref("fallback")
    factory = _Factory(
        {
            "primary": _Model(error=primary_error),
            "fallback": _Model(events=[{"text": "ok"}]),
        },
        candidate_failures=(httpx.ConnectError, APIConnectionError),
    )
    session = ModelRoutingSession([primary, fallback], factory)

    assert await _collect(RoutedModel(session)) == [{"text": "ok"}]
    assert session.attempted == [primary, fallback]
    assert session.bound_ref == fallback


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "primary_error",
    [ImportError("provider dependency unavailable"), BotoCoreError()],
)
async def test_non_provider_failure_does_not_use_fallback(
    primary_error: Exception,
) -> None:
    primary = _ref("primary")
    fallback = _ref("fallback")
    factory = _Factory({
        "primary": primary_error,
        "fallback": _Model(events=[{"text": "ok"}]),
    })
    session = ModelRoutingSession([primary, fallback], factory)

    with pytest.raises(type(primary_error)):
        await _collect(RoutedModel(session))
    assert factory.created == ["primary"]
    assert session.bound_ref is None


@pytest.mark.asyncio
async def test_empty_stream_uses_fallback() -> None:
    primary = _ref("primary")
    fallback = _ref("fallback")
    factory = _Factory({
        "primary": _Model(),
        "fallback": _Model(events=[{"text": "ok"}]),
    })
    session = ModelRoutingSession([primary, fallback], factory)

    assert await _collect(RoutedModel(session)) == [{"text": "ok"}]
    assert session.attempted == [primary, fallback]
    assert session.bound_ref == fallback


@pytest.mark.asyncio
async def test_failure_after_first_event_never_uses_fallback() -> None:
    primary = _ref("primary")
    fallback = _ref("fallback")
    fallback_model = _Model(events=[{"text": "wrong route"}])
    factory = _Factory({
        "primary": _Model(
            events=[{"text": "partial"}],
            error=TimeoutError("stream interrupted"),
        ),
        "fallback": fallback_model,
    })
    session = ModelRoutingSession([primary, fallback], factory)
    stream = RoutedModel(session).stream([])

    assert await anext(stream) == {"text": "partial"}
    with pytest.raises(TimeoutError, match="stream interrupted"):
        await anext(stream)

    assert session.bound_ref == primary
    assert session.attempted == [primary]
    assert fallback_model.calls == 0


@pytest.mark.asyncio
async def test_bound_fallback_is_reused_for_later_model_turns() -> None:
    primary = _ref("primary")
    fallback = _ref("fallback")
    primary_model = _Model(error=TimeoutError("timed out"))
    fallback_model = _Model(events=[{"text": "ok"}])
    factory = _Factory({
        "primary": primary_model,
        "fallback": fallback_model,
    })
    session = ModelRoutingSession([primary, fallback], factory)
    routed = RoutedModel(session)

    assert await _collect(routed) == [{"text": "ok"}]
    assert await _collect(routed) == [{"text": "ok"}]
    assert primary_model.calls == 1
    assert fallback_model.calls == 2
    assert session.attempted == [primary, fallback]


@pytest.mark.asyncio
async def test_structured_output_uses_pre_output_fallback() -> None:
    # structured_output forwards positionally into the shared _route_stream
    # engine; drive it end-to-end so a method-name/forwarding mismatch on this
    # entry point would be caught, not just stream().
    primary = _ref("primary")
    fallback = _ref("fallback")
    fallback_model = _Model(events=[{"output": "ok"}])
    factory = _Factory({
        "primary": _Model(error=TimeoutError("timed out")),
        "fallback": fallback_model,
    })
    session = ModelRoutingSession([primary, fallback], factory)

    result = [event async for event in RoutedModel(session).structured_output(dict, [])]

    assert result == [{"output": "ok"}]
    assert session.attempted == [primary, fallback]
    assert session.bound_ref == fallback
    assert fallback_model.calls == 1


@pytest.mark.asyncio
async def test_non_retryable_error_does_not_use_fallback() -> None:
    primary = _ref("primary")
    fallback = _ref("fallback")
    fallback_model = _Model(events=[{"text": "wrong route"}])
    factory = _Factory({
        "primary": _Model(error=ValueError("invalid request")),
        "fallback": fallback_model,
    })
    session = ModelRoutingSession([primary, fallback], factory)

    with pytest.raises(ValueError, match="invalid request"):
        await _collect(RoutedModel(session))

    assert session.bound_ref is None
    assert session.attempted == [primary]
    assert fallback_model.calls == 0
