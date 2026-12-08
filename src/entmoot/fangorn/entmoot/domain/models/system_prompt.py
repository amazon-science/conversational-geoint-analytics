"""Built-in agent base prompt models.

The chat agent's base prompt ships as a Jinja template. A platform admin can
override it; the override is a template too, rendered sandboxed with the same
variables. With no override, the prompt is the shipped one at revision 0.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class SystemPromptOverride(BaseModel):
    """A stored admin override of a built-in agent's base prompt."""

    agent_id: str
    template: str
    based_on_sha256: str | None = Field(
        description="SHA-256 of the shipped template the override was saved "
        "against; None if that was not recorded."
    )
    revision: int = Field(ge=1)
    updated_by: str | None = None
    updated_at: datetime


class SystemPrompt(BaseModel):
    """A built-in agent's effective base prompt template."""

    agent_id: str
    template: str
    is_modified: bool = Field(description="An admin override replaces the shipped one.")
    shipped_template: str = Field(
        description="The template as shipped, so an admin can compare an "
        "override with it without resetting."
    )
    shipped_template_changed: bool = Field(
        default=False,
        description="The shipped template has changed since the override was "
        "saved, so the override may lack instructions the code now relies on.",
    )
    revision: int = Field(ge=0, description="0 while the shipped prompt is in use.")
    updated_by: str | None = None
    updated_at: datetime | None = None


class SystemPromptUpdate(BaseModel):
    """Request body for replacing the base prompt under optimistic concurrency."""

    expected_revision: int = Field(
        ge=0, description="The revision the edit was based on; a mismatch is a 409."
    )
    template: str = Field(min_length=1, description="Jinja template text.")


class SystemPromptReset(BaseModel):
    """Request body for restoring the shipped base prompt."""

    expected_revision: int = Field(
        ge=1, description="The revision the reset was based on; a mismatch is a 409."
    )


__all__ = [
    "SystemPrompt",
    "SystemPromptOverride",
    "SystemPromptReset",
    "SystemPromptUpdate",
]
