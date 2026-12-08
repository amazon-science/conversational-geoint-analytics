"""Agent job model for Valkey Stream dispatch.

Defines the job payload that is serialized into Valkey Streams
for worker pool consumption.
"""

from pydantic import Field

from fangorn.entmoot.domain.models.client_capability import ClientCapability
from fangorn.entmoot.domain.models.llm import ModelRef
from fangorn.entmoot.domain.models.map_state import UIStateSnapshot
from fangorn.heartwood.models.job import BaseJobPayload


class AgentJob(BaseJobPayload):
    """Job payload for async agent execution via Valkey Streams.

    Serialized into a Valkey Stream entry. Workers deserialize this
    to execute the agent.
    """

    job_type: str = Field(
        default="agent",
        description="Job type: 'agent' for standard execution, 'chat' for user chat",
    )
    agent_config: str = Field(
        default="", description="JSON-serialized AgentDefinition (agent jobs)"
    )
    message: str = Field(
        default="", description="Message to send to the agent (agent jobs)"
    )
    messages_json: str = Field(
        default="",
        description="JSON-serialized list[MessageInput] for full conversation history",
    )
    session_id: str = Field(
        default="", description="Session ID for conversation continuity"
    )
    parent_message_id: str = Field(
        default="", description="Parent message ID for threading"
    )
    regenerate_request_id: str = Field(
        default="",
        description=(
            "Validated ID of an existing request message to reuse for the "
            "final user message (regeneration). Empty for normal turns."
        ),
    )
    model_candidates: list[ModelRef] = Field(
        default_factory=list,
        description="Immutable provider-qualified route resolved at submission",
    )
    client_capabilities: list[ClientCapability] = Field(
        default_factory=list,
        description="Requests the submitting client answers during the turn",
    )
    ui_state: UIStateSnapshot | None = Field(
        default=None,
        description="The user's open maps as the turn was sent; None if not sent",
    )
