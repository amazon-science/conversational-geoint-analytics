"""Execution-scoped model routing: candidate fallback before first output.

Provider-neutral. Whether a pre-output error permits trying the next candidate
is delegated to the provider adapter via the factory's ``is_candidate_failure``;
this module therefore imports no provider SDK.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel
from strands.models.model import Model
from strands.types.content import Messages, SystemContentBlock
from strands.types.streaming import StreamEvent
from strands.types.tools import ToolChoice, ToolSpec

from fangorn.entmoot.domain.models.llm import IModelRoutingSession, ModelRef
from fangorn.heartwood.logging import logger

T = TypeVar("T", bound=BaseModel)


class _ProviderModelFactory(Protocol):
    """Provider construction and error classification a routing session needs."""

    def create_provider_model(self, ref: ModelRef) -> Model: ...

    def is_candidate_failure(self, ref: ModelRef, error: Exception) -> bool: ...


class _RoutableSession(IModelRoutingSession, Protocol):
    """Routing state plus the provider lookup used by RoutedModel."""

    _models: dict[str, Model]

    def model_for(self, ref: ModelRef) -> Model: ...

    def is_candidate_failure(self, ref: ModelRef, error: Exception) -> bool: ...


class LLMNotConfiguredError(RuntimeError):
    """Raised when an inherited execution has no configured candidate."""


class _EmptyModelStreamError(RuntimeError):
    """Raised when a provider completes before emitting any model event."""


class ModelRoutingSession:
    """Execution-scoped candidate chain and immutable post-output binding."""

    def __init__(
        self,
        candidates: list[ModelRef],
        factory: _ProviderModelFactory,
    ) -> None:
        if not candidates:
            raise LLMNotConfiguredError("No LLM candidates were configured")
        self.candidates = list(candidates)
        self.attempted: list[ModelRef] = []
        self.bound_ref: ModelRef | None = None
        self._factory = factory
        self._models: dict[str, Model] = {}

    def model_for(self, ref: ModelRef) -> Model:
        """Create each concrete provider model at most once per execution."""
        model = self._models.get(ref.key)
        if model is None:
            model = self._factory.create_provider_model(ref)
            self._models[ref.key] = model
        return model

    def is_candidate_failure(self, ref: ModelRef, error: Exception) -> bool:
        """Whether the ref's provider permits fallback after this error."""
        return self._factory.is_candidate_failure(ref, error)

    def record_attempt(self, ref: ModelRef) -> None:
        if ref.key not in {item.key for item in self.attempted}:
            self.attempted.append(ref)


class RoutedModel(Model):
    """Strands model that falls back only before the first provider event."""

    def __init__(self, session: _RoutableSession) -> None:
        self._session = session

    def update_config(self, **model_config: Any) -> None:
        for model in self._session._models.values():
            model.update_config(**model_config)

    def get_config(self) -> Any:
        ref = self._session.bound_ref or self._session.candidates[0]
        return self._session.model_for(ref).get_config()

    async def stream(
        self,
        messages: Messages,
        tool_specs: list[ToolSpec] | None = None,
        system_prompt: str | None = None,
        *,
        tool_choice: ToolChoice | None = None,
        system_prompt_content: list[SystemContentBlock] | None = None,
        invocation_state: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> AsyncIterable[StreamEvent]:
        """Try candidates until one emits, then bind for the execution."""
        async for event in self._route_stream(
            "stream",
            messages,
            tool_specs=tool_specs,
            system_prompt=system_prompt,
            tool_choice=tool_choice,
            system_prompt_content=system_prompt_content,
            invocation_state=invocation_state,
            **kwargs,
        ):
            yield event

    async def structured_output(
        self,
        output_model: type[T],
        prompt: Messages,
        system_prompt: str | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[dict[str, T | Any], None]:
        """Apply the same pre-output fallback rule to structured output."""
        async for event in self._route_stream(
            "structured_output",
            output_model,
            prompt,
            system_prompt=system_prompt,
            **kwargs,
        ):
            yield event

    async def _route_stream(
        self,
        method_name: str,
        *args: Any,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        bound = self._session.bound_ref
        candidates = [bound] if bound else self._session.candidates
        last_error: Exception | None = None
        for index, ref in enumerate(candidates):
            assert ref is not None
            self._session.record_attempt(ref)
            emitted = False
            try:
                model = self._session.model_for(ref)
                method = getattr(model, method_name)
                async for event in method(*args, **kwargs):
                    if not emitted:
                        emitted = True
                        if self._session.bound_ref is None:
                            self._session.bound_ref = ref
                            logger.info(
                                "LLM route bound",
                                provider=ref.provider.value,
                                model_id=ref.model_id,
                                region=ref.region,
                                fallback_index=index,
                            )
                    yield event
                if emitted:
                    return
                raise _EmptyModelStreamError("Provider returned an empty model stream")
            except Exception as error:
                if emitted or bound is not None or not self._is_retryable(ref, error):
                    raise
                last_error = error
                logger.warning(
                    "LLM candidate failed before output; trying fallback",
                    provider=ref.provider.value,
                    model_id=ref.model_id,
                    region=ref.region,
                    error_type=type(error).__name__,
                )
        if last_error is not None:
            raise last_error
        raise LLMNotConfiguredError("No LLM candidates were configured")

    def _is_retryable(self, ref: ModelRef, error: Exception) -> bool:
        """Empty stream and timeouts are provider-agnostic; the rest is the adapter's."""
        if isinstance(
            error, (_EmptyModelStreamError, asyncio.TimeoutError, TimeoutError)
        ):
            return True
        return self._session.is_candidate_failure(ref, error)


__all__ = [
    "LLMNotConfiguredError",
    "ModelRoutingSession",
    "RoutedModel",
]
