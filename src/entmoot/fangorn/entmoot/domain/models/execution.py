"""Models for the unified execution API.

Request and response models for POST /executions, GET /executions/{id},
and POST /executions/{id}/cancel.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import (
    BaseModel,
    Discriminator,
    Field,
    Tag,
    field_validator,
    model_validator,
)

from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.execution_request import ExecutionType
from fangorn.entmoot.domain.models.llm import ModelRef
from fangorn.entmoot.domain.models.map_state import UIStateSnapshot
from fangorn.entmoot.domain.models.script_params import ScriptParamValue
from fangorn.heartwood.enums import MessageRole

if TYPE_CHECKING:
    from fangorn.entmoot.domain.models.call_log import CallLogEntry

# Width (chars) of the message store's id columns (chat, message and parent ids).
# They hold 21-char nanoids and 38-char scheduled-run ids ("sched-" + 32 hex). A
# session_id wider than this is rejected at the boundary; otherwise every persist
# for the conversation fails silently and all cross-turn history is lost.
STORABLE_ID_MAX_LENGTH = 64


class MessageInput(BaseModel):
    """Single message in the execution submission."""

    role: MessageRole = Field(
        description='Message author: "user", "assistant", "system", or "tool".',
    )
    content: str = Field(description="Plain-text message body.")


class AgentExecutionParams(BaseModel):
    """Params for LLM-driven agent execution."""

    type: Literal["agent"] = "agent"
    agent_id: str = Field(
        description=(
            'Which agent to run. Use the builtin "chat" agent for '
            "interactive analysis with no setup, or the id of an agent "
            "created via POST /agents. Required — there is no default."
        ),
        examples=["chat"],
    )
    messages: list[MessageInput] = Field(
        min_length=1,
        description=(
            "Conversation turns, oldest first, ending with the new user "
            "message. A caller that sends no session_id must include the "
            "full transcript. A session-backed chat replays prior turns for "
            "its session_id from the message store, so it need only send the "
            "new turn."
        ),
    )
    session_id: str | None = Field(
        default=None,
        max_length=STORABLE_ID_MAX_LENGTH,
        description=(
            "Groups turns into a conversation for persistence. Must be at most "
            f"{STORABLE_ID_MAX_LENGTH} characters — the width of the message "
            "store's id columns. A longer value is rejected here rather than "
            "silently failing every persist for the whole conversation."
        ),
    )
    parent_message_id: str | None = Field(
        default=None,
        description="Thread parent for branching. ID of the message being replied to.",
    )
    regenerate_request_id: str | None = Field(
        default=None,
        description=(
            "ID of an EXISTING persisted request message to regenerate from. "
            "When set, the server validates the message belongs to the "
            "submitted chat, workspace, and principal, is a request, and "
            "matches the terminal user content — then reuses its ID for the "
            "final user message so no duplicate request row is created and "
            "the new response becomes a sibling under the original request."
        ),
    )
    client_capabilities: list[ClientCapability] = Field(
        default_factory=list,
        description=(
            "Requests the submitting client can answer during this turn. A "
            "browser showing the chat's map sends `map_snapshot`, and only "
            "then is the agent offered ui.snapshot(). Other API clients and "
            "scheduled scripts send none, so the agent never waits on a "
            "client that cannot reply."
        ),
    )
    ui_state: UIStateSnapshot | None = Field(
        default=None,
        description=(
            "What the user's open map viewports show as this turn is sent: "
            "layers in draw order, camera and visible extent. The agent reads "
            "it as a <map_state> block on the turn. Omit when the client has "
            "no map; an empty `maps` list says no map is open."
        ),
    )


class ScriptExecutionParams(BaseModel):
    """Params for running an agent-authored script (plans-as-code)."""

    type: Literal["script"] = "script"
    script_id: str
    parameter_overrides: dict[str, ScriptParamValue] = Field(default_factory=dict)


def _params_discriminator(v: Any) -> str:
    if isinstance(v, dict):
        return v.get("type", "")
    return getattr(v, "type", "")


ExecutionParams = Annotated[
    Annotated[AgentExecutionParams, Tag("agent")]
    | Annotated[ScriptExecutionParams, Tag("script")],
    Discriminator(_params_discriminator),
]


class ExecutionSubmission(BaseModel):
    """Unified execution submission request.

    Type-specific fields live in `params`, discriminated by the `type`
    field on each params variant. `execution_type` is derived from
    `params.type` -- callers may omit it.
    """

    execution_type: ExecutionType | None = Field(
        default=None,
        description=(
            "Optional and redundant — the execution type is derived from "
            "params.type. Omit it. If supplied it must match params.type, "
            "otherwise the request is rejected."
        ),
    )
    params: ExecutionParams
    workspace_id: str | None = None

    @model_validator(mode="after")
    def _check_type_consistency(self) -> "ExecutionSubmission":
        if self.execution_type is not None:
            derived = ExecutionType(self.params.type)
            if self.execution_type != derived:
                raise ValueError(
                    f"execution_type={self.execution_type.value!r} conflicts "
                    f"with params.type={self.params.type!r}"
                )
        return self

    @property
    def resolved_type(self) -> ExecutionType:
        return ExecutionType(self.params.type)


class ExecutionSubmissionResponse(BaseModel):
    """202 response from POST /executions.

    The execution runs asynchronously. Subscribe to `events_url` (SSE) to
    receive output as it streams, or poll GET /executions/{id}/status for
    state. The POST itself never returns the result.
    """

    execution_id: str
    status: ExecutionStatus = ExecutionStatus.QUEUED
    events_url: str = Field(
        description="Relative URL of the SSE event stream carrying the output.",
    )


class ExecutionStateResponse(BaseModel):
    """Response from GET /executions/{id} for polling."""

    execution_id: str
    status: ExecutionStatus
    execution_type: str | None = None
    script_id: str | None = Field(
        default=None,
        description=(
            "The script this execution ran, for script-type executions. A script "
            "execution is uniquely (script_id, execution_id)."
        ),
    )
    created_at: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    duration_ms: int | None = None
    output_summary: str | None = None
    output_refs: list[dict] | None = Field(
        default=None,
        description=(
            "Datasets this run produced; script runs only. Compact identity "
            "refs ({id, title?/name?}) the caller can read directly instead of "
            "hunting the produced dataset in free-text output_summary."
        ),
    )
    error: str | None = None
    resolved_model_ref: ModelRef | None = None
    attempted_model_refs: list[ModelRef] = Field(default_factory=list)
    events_url: str | None = Field(
        default=None,
        description="Relative URL to the SSE event stream for this execution.",
    )

    # Both fields below are read off a Valkey hash, where every value is a
    # string. Coercing here rather than in the route means the "what shape can
    # this actually be" rule lives with the field it constrains, and the route
    # stops hand-decoding JSON before constructing the model.
    #
    # Malformed input degrades to None rather than raising: this model backs a
    # status poll, and a bad cached value must not turn a legitimate
    # "your run finished" into a 500.

    @field_validator("output_refs", mode="before")
    @classmethod
    def _decode_output_refs(cls, value: object) -> object:
        """Accept the JSON-encoded form lifecycle.complete writes to the hash."""
        if not isinstance(value, str):
            return value
        try:
            decoded = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return None
        if not isinstance(decoded, list):
            return None
        return [ref for ref in decoded if isinstance(ref, dict)]

    @field_validator("duration_ms", mode="before")
    @classmethod
    def _coerce_duration(cls, value: object) -> object:
        """Hash values are strings; a non-numeric one is dropped, not fatal."""
        if value is None or isinstance(value, int):
            return value
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None

    @field_validator("resolved_model_ref", mode="before")
    @classmethod
    def _decode_resolved_model_ref(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            decoded = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return None
        if not isinstance(decoded, dict):
            return None
        try:
            ModelRef.model_validate(decoded)
        except ValueError:
            return None
        return decoded

    @field_validator("attempted_model_refs", mode="before")
    @classmethod
    def _decode_attempted_model_refs(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            decoded = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return []
        if not isinstance(decoded, list):
            return []
        valid: list[dict] = []
        for item in decoded:
            if not isinstance(item, dict):
                continue
            try:
                ModelRef.model_validate(item)
            except ValueError:
                continue
            valid.append(item)
        return valid


class CancelResponse(BaseModel):
    """Response from POST /executions/{id}/cancel."""

    execution_id: str
    status: ExecutionStatus
    message: str


class ToolErrorSummary(BaseModel):
    """Summary of the tools that errored during a turn.

    Stamped onto a terminal event's ``metadata["tool_errors"]`` so the UI and the
    ExecutionRecord can see which tool failed and why without parsing the raw
    call log. A tool that returns its failure as result content
    does not raise, so without this a turn that produced no real result would
    read as a clean success outside the eval harness.
    """

    count: int = Field(description="Number of errored tool calls in the turn.")
    tools: list[str] = Field(
        description="Distinct qualified names of the errored tools, capped."
    )
    first_error: str = Field(description="Truncated detail of the first error.")

    @classmethod
    def from_call_log(
        cls,
        entries: list[CallLogEntry],
        *,
        max_tools: int,
        detail_max_chars: int,
    ) -> ToolErrorSummary | None:
        """Summarize an agent's errored tool calls, or None if there were none.

        A tool that returns its failure as result CONTENT (``status: error``, an
        "Unknown tool" message, a tool-side traceback) does not raise, so the
        agent reads it, works around it, and its turn ends ``completed`` — a
        task that produced no real result looked like a success.

        Reporting a tool error does NOT make the turn a failure: the agent very
        often recovers, and calling a recovered turn "error" would be its own
        false signal. The summary lets the UI, the ExecutionRecord and a lead
        reading a worker's result see WHICH tool failed and why.

        Args:
            entries: The agent's SDK call log.
            max_tools: Most distinct tool names to list.
            detail_max_chars: Chars of the first error's detail to keep.

        Returns:
            A summary when any entry errored, else None.
        """
        errored = [entry for entry in entries if entry.is_error]
        if not errored:
            return None
        tools: list[str] = []
        for entry in errored:
            if entry.tool_name and entry.tool_name not in tools:
                tools.append(entry.tool_name)
        detail = errored[0].result
        if not isinstance(detail, str):
            detail = json.dumps(detail, default=str)
        return cls(
            count=len(errored),
            tools=tools[:max_tools],
            first_error=detail[:detail_max_chars],
        )
