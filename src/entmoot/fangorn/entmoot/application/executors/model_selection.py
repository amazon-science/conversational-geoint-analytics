"""Shared model-selector resolution for LLM execution requests.

One rule, one place: every LLM-routed executor resolves the model the same way,
so the precedence and the fail-closed raise cannot drift between them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fangorn.entmoot.infrastructure.llm import LLMNotConfiguredError

if TYPE_CHECKING:
    from fangorn.entmoot.domain.interfaces import ILLMModelFactory
    from fangorn.entmoot.domain.models.execution_request import (
        LLMRoutedExecutionRequest,
    )
    from fangorn.entmoot.domain.models.llm import ModelSelector


def resolve_model_selector(
    request: LLMRoutedExecutionRequest,
    factory: ILLMModelFactory | None,
) -> ModelSelector:
    """Resolve the model selector for an LLM execution request.

    Precedence:

    1. an already-built routing session on the request (shared across a lead
       agent and its spawned workers, so one binding serves the execution);
    2. else a session built from the request's policy-resolved
       ``model_candidates``, cached back onto the request.

    Both branches are guaranteed by the submission and worker routing gates,
    which fail closed with ``503 LLM_NOT_CONFIGURED`` before any executor is
    built. This helper is the last line of that defence.

    Raises ``LLMNotConfiguredError`` when neither resolves, or when candidates
    are present but no model factory was wired.
    """
    selector: ModelSelector | None = request.routing_session
    if selector is None and request.model_candidates:
        if factory is None:
            raise LLMNotConfiguredError("LLM model factory is not configured")
        selector = factory.create_routing_session(request.model_candidates)
        request.routing_session = selector
    if selector is None:
        raise LLMNotConfiguredError("No routing session or model candidates supplied")
    return selector
