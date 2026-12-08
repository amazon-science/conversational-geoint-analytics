"""LLM model factory protocol.

Executors build Strands ``Agent``s, which need a model provider object
(``Agent(model=...)``). Constructing that object means resolving region,
token limits, and the concrete provider (Bedrock) from config — all
infrastructure concerns. Having executors construct the Bedrock model
directly is a layering leak.

``ILLMModelFactory`` is the port: the application layer asks for a model by id
and receives an opaque provider object to hand to Strands. The concrete
``LLMModelFactory`` lives in infrastructure — dispatching to per-provider
adapters behind ``LLMProviderAdapter`` — and is injected at the composition
root.

The returned object is opaque to the application layer. Per the agreed scope we keep
the Strands coupling rather than abstracting the agent runtime — the port only
removes the *infrastructure construction* leak, not the framework dependency.
"""

from typing import Protocol

from fangorn.entmoot.domain.models.llm import (
    IModelRoutingSession,
    ModelRef,
    ModelSelector,
)


class ILLMModelFactory(Protocol):
    """Creates LLM model provider objects for the agent framework."""

    def create_model(self, model: ModelSelector) -> object:
        """Create a provider model or an execution-scoped routing wrapper.

        Args:
            model: Provider-qualified model reference or routing session.

        Returns:
            An opaque model object ready for ``strands.Agent(model=...)``.
        """
        ...

    def create_routing_session(
        self, candidates: list[ModelRef]
    ) -> IModelRoutingSession:
        """Create mutable execution-scoped binding state for a candidate chain."""
        ...


__all__ = ["ILLMModelFactory"]
