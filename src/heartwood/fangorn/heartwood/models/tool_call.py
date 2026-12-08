"""Tool call type for agent orchestration."""

from typing import Any, Literal, NotRequired, TypedDict


class ToolCall(TypedDict):
    """Represents a request to call a tool.

    Args:
        name: The name of the tool to be called.
        args: The arguments to the tool call.
        id: An identifier associated with the tool call.
        type: Literal discriminator, always "tool_call".
    """

    name: str
    args: dict[str, Any]
    id: str | None
    type: NotRequired[Literal["tool_call"]]
