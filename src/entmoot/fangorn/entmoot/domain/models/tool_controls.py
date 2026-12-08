"""Platform tool-control models: how fast agents may call tools."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fangorn.heartwood.utils.naming import (
    decode_qualified_name,
    validate_server_id,
    validate_tool_name,
)

MAX_RATE_LIMIT_ENTRIES = 500

# Built-in fallbacks for the per-scope ceilings. A deployment overrides them with
# ``EntmootConfig.tool_rate_limit_default_per_minute`` / ``..._server_...``, which
# are injected into the settings store so ``rate_limit_defaults`` reports what is
# actually in force; these only apply when nothing is injected (tests).
DEFAULT_TOOL_RATE_LIMIT_PER_MINUTE = 400
DEFAULT_SERVER_RATE_LIMIT_PER_MINUTE = 100_000

# A deployment starts with no per-user ceiling anyone would notice, so turning the
# feature on changes no behaviour until an administrator lowers it.
DEFAULT_TOOL_CALLS_PER_MINUTE = 100_000
MAX_TOOL_CALLS_PER_MINUTE = 10_000_000


class ToolRateLimit(BaseModel):
    """Per-user ceiling on tool calls, counted across every execution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    calls_per_minute: int = Field(
        default=DEFAULT_TOOL_CALLS_PER_MINUTE,
        ge=1,
        le=MAX_TOOL_CALLS_PER_MINUTE,
        description="Tool calls one principal may make per fixed one-minute "
        "window, across all executions and worker replicas.",
    )


class ToolRateLimitDefaults(BaseModel):
    """The per-scope ceilings that apply where no explicit limit is stored."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: int = Field(default=DEFAULT_TOOL_RATE_LIMIT_PER_MINUTE, ge=1)
    server: int = Field(default=DEFAULT_SERVER_RATE_LIMIT_PER_MINUTE, ge=1)


def _validate_limits(limits: dict[str, int], *, what: str) -> dict[str, int]:
    """Check each ceiling's range; order keys so equal maps audit identically."""
    for key, calls in limits.items():
        if not 1 <= calls <= MAX_TOOL_CALLS_PER_MINUTE:
            raise ValueError(
                f"{what} {key!r}: calls per minute must be between 1 and "
                f"{MAX_TOOL_CALLS_PER_MINUTE}"
            )
    return dict(sorted(limits.items()))


def _validate_server_limits(limits: dict[str, int]) -> dict[str, int]:
    for server_id in limits:
        if not validate_server_id(server_id):
            raise ValueError(f"invalid server id: {server_id!r}")
    return _validate_limits(limits, what="server")


def _validate_tool_limits(limits: dict[str, int]) -> dict[str, int]:
    for qualified_name in limits:
        try:
            server_id, tool_name = decode_qualified_name(qualified_name)
        except ValueError:
            raise ValueError(f"invalid tool name: {qualified_name!r}") from None
        if not (validate_server_id(server_id) and validate_tool_name(tool_name)):
            raise ValueError(f"invalid tool name: {qualified_name!r}")
    return _validate_limits(limits, what="tool")


class ToolControlSettings(BaseModel):
    """Singleton platform tool controls.

    A tool or server absent from its map carries the ``rate_limit_defaults``
    ceiling, and every call is also held to the global ``rate_limit``.
    """

    rate_limit: ToolRateLimit = Field(default_factory=ToolRateLimit)
    server_rate_limits: dict[str, int] = Field(
        default_factory=dict,
        max_length=MAX_RATE_LIMIT_ENTRIES,
        description="Per-user calls per minute for one server's tools, by server "
        "id. A server absent here has the default server limit.",
    )
    tool_rate_limits: dict[str, int] = Field(
        default_factory=dict,
        max_length=MAX_RATE_LIMIT_ENTRIES,
        description="Per-user calls per minute for one tool, by qualified name "
        "(server-id_ToolName). A tool absent here has the default tool limit.",
    )
    rate_limit_defaults: ToolRateLimitDefaults = Field(
        default_factory=ToolRateLimitDefaults,
        description="The limits that apply to a tool or server absent from the "
        "maps above. Read-only: a client shows these as the starting values.",
    )
    revision: int = Field(default=0, ge=0)
    updated_at: datetime | None = None
    updated_by: str | None = None

    @field_validator("server_rate_limits")
    @classmethod
    def _check_server_limits(cls, value: dict[str, int]) -> dict[str, int]:
        return _validate_server_limits(value)

    @field_validator("tool_rate_limits")
    @classmethod
    def _check_tool_limits(cls, value: dict[str, int]) -> dict[str, int]:
        return _validate_tool_limits(value)

    def tool_limit(self, qualified_name: str) -> int:
        """The per-user calls per minute allowed for one tool."""
        return self.tool_rate_limits.get(qualified_name, self.rate_limit_defaults.tool)

    def server_limit(self, server_id: str) -> int:
        """The per-user calls per minute allowed across one server's tools."""
        return self.server_rate_limits.get(server_id, self.rate_limit_defaults.server)


class ToolControlUpdateRequest(BaseModel):
    """Replacement of the platform tool controls."""

    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=0)
    calls_per_minute: int = Field(ge=1, le=MAX_TOOL_CALLS_PER_MINUTE)
    server_rate_limits: dict[str, int] | None = Field(
        default=None,
        max_length=MAX_RATE_LIMIT_ENTRIES,
        description="Replacement per-server limits. Omit to keep the stored "
        "ones; an empty object clears them.",
    )
    tool_rate_limits: dict[str, int] | None = Field(
        default=None,
        max_length=MAX_RATE_LIMIT_ENTRIES,
        description="Replacement per-tool limits. Omit to keep the stored ones; "
        "an empty object clears them.",
    )

    @field_validator("server_rate_limits")
    @classmethod
    def _check_server_limits(
        cls, value: dict[str, int] | None
    ) -> dict[str, int] | None:
        return None if value is None else _validate_server_limits(value)

    @field_validator("tool_rate_limits")
    @classmethod
    def _check_tool_limits(cls, value: dict[str, int] | None) -> dict[str, int] | None:
        return None if value is None else _validate_tool_limits(value)


class ToolControlHistoryEntry(BaseModel):
    """Append-only snapshot of a tool-control mutation."""

    id: int
    revision: int
    rate_limit: ToolRateLimit = Field(default_factory=ToolRateLimit)
    server_rate_limits: dict[str, int] = Field(default_factory=dict)
    tool_rate_limits: dict[str, int] = Field(default_factory=dict)
    action: str
    changed_at: datetime
    changed_by: str


__all__ = [
    "DEFAULT_SERVER_RATE_LIMIT_PER_MINUTE",
    "DEFAULT_TOOL_CALLS_PER_MINUTE",
    "DEFAULT_TOOL_RATE_LIMIT_PER_MINUTE",
    "MAX_RATE_LIMIT_ENTRIES",
    "MAX_TOOL_CALLS_PER_MINUTE",
    "ToolControlHistoryEntry",
    "ToolControlSettings",
    "ToolControlUpdateRequest",
    "ToolRateLimit",
    "ToolRateLimitDefaults",
]
