"""Execution request hierarchy for the unified executor contract.

Discriminated union of request types that different executors consume.
Each executor accepts its specific request subclass plus an EventBuffer.

    executor.run(request: AgentExecutionRequest, buffer: EventBuffer) -> None
    executor.run(request: ScriptExecutionRequest, buffer: EventBuffer) -> None
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionMode
from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.llm import IModelRoutingSession, ModelRef
from fangorn.entmoot.domain.models.map_state import UIStateSnapshot
from fangorn.entmoot.domain.models.script import Script
from fangorn.entmoot.domain.models.script_params import ScriptParamValue
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message


class ExecutionType(StrEnum):
    """Discriminator for execution request routing.

    Distinct from :class:`ExecutionMode`, which names the executor that runs the
    work. This is the *wire* word a client submits (``params.type``); that is the
    *runtime* word. They map one-to-one but do not share spelling — "agent" is
    the public request kind, "chat" is the framework serving it.
    """

    AGENT = "agent"
    SCRIPT = "script"

    @property
    def executor_mode(self) -> ExecutionMode:
        """The executor that serves this request kind.

        Both vocabularies are persisted to the same ``execution_records
        .execution_mode`` column — the API writes the row at submit time and the
        worker rewrites it on pickup — so the write sites must agree on ONE of
        them or a queued row and a running row disagree about the same
        execution. This mapping is that agreement.
        """
        return _EXECUTOR_MODES[self]

    @property
    def required_scope(self) -> str:
        """The scope a token needs to submit this request kind.

        A chat turn needs ``read``, so a viewer chats; what the turn changes
        meets the scope of whatever it calls. Running a saved script is running
        code, so it needs ``execute``.
        """
        return _REQUIRED_SCOPES[self]


_EXECUTOR_MODES: dict[ExecutionType, ExecutionMode] = {
    ExecutionType.AGENT: ExecutionMode.CHAT,
    ExecutionType.SCRIPT: ExecutionMode.SCRIPT,
}

_REQUIRED_SCOPES: dict[ExecutionType, str] = {
    ExecutionType.AGENT: "read",
    ExecutionType.SCRIPT: "execute",
}


class ExecutionRequest(BaseModel):
    """Base for all execution requests.

    Carries identity, tracing, and workspace context that every
    execution type needs. Subclasses add type-specific fields.
    """

    type: ExecutionType
    context: RequestContext
    execution_id: str = Field(
        description="Event channel ID for pub/sub and buffer keys."
    )
    session_id: str | None = Field(
        default=None,
        description="Chat session ID. Only set for chat executions; "
        "defaults to execution_id when absent.",
    )
    traceparent: str | None = None
    cancellation_token: Any = Field(
        default=None,
        exclude=True,
        description="Cooperative cancellation signal. Set by worker, not serialized.",
    )
    execution_timeout: float | None = Field(
        default=None,
        gt=0,
        description="Graceful execution timeout in seconds. "
        "When set, the executor emits ErrorEvent + ResponseEndEvent on expiry.",
    )


class LLMRoutedExecutionRequest(ExecutionRequest):
    """Base for LLM-driven executions that bind a model route.

    Every LLM execution carries a policy-resolved ``model_candidates`` chain and
    an execution-scoped ``routing_session`` shared across a lead agent and its
    spawned workers, so ``resolve_model_selector`` binds one model per execution.
    Typing the resolver against this base (not ``ExecutionRequest``) keeps the
    route a guaranteed attribute — ``ScriptExecutionRequest`` invokes no LLM and
    does not extend it.
    """

    # routing_session is a Protocol, not a BaseModel — LLM-routed requests opt
    # into arbitrary types; the base ExecutionRequest and ScriptExecutionRequest
    # keep Pydantic's guard.
    model_config = ConfigDict(arbitrary_types_allowed=True)

    model_candidates: list[ModelRef] = Field(default_factory=list)
    routing_session: IModelRoutingSession | None = Field(default=None, exclude=True)


class AgentExecutionRequest(LLMRoutedExecutionRequest):
    """LLM-driven execution.

    All LLM-driven modes share this shape: an agent config defines the
    LLM, system prompt, and tool access; messages carry the conversation.
    The execution_mode within AgentDefinition determines which framework
    runs the loop.
    """

    type: ExecutionType = ExecutionType.AGENT
    agent: AgentDefinition
    messages: list[Message]
    client_capabilities: list[ClientCapability] = Field(
        default_factory=list,
        description=(
            "Requests the submitting client answers this turn; gates the SDK "
            "methods (and the snapshot mailbox) the agent is offered."
        ),
    )
    ui_state: UIStateSnapshot | None = Field(
        default=None,
        description="The user's open maps at submission; None when not sent.",
    )


class ScriptExecutionRequest(ExecutionRequest):
    """Deterministic script execution (plans-as-code).

    Runs an agent-authored script fetched from xylem: the ScriptExecutor
    executes ``script.code`` in the sandbox with the script's saved parameter
    defaults, overlaid by any per-run ``parameter_overrides``. No LLM.
    """

    type: ExecutionType = ExecutionType.SCRIPT
    script: Script
    parameter_overrides: dict[str, ScriptParamValue] = Field(default_factory=dict)
