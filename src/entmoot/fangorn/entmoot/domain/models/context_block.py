"""Always-on context block models.

A context block is an instruction a platform admin wants every chat agent to
follow. Unlike a skill it is never loaded on demand: every enabled block is
appended, in ``position`` order, to the system prompt.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field

Position = Annotated[int, Field(ge=-(2**31), le=2**31 - 1)]


class ContextBlockContent(BaseModel):
    """What a block adds to the prompt."""

    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, description="Markdown added to the prompt.")


class ContextBlockCreate(ContextBlockContent):
    """Request body for creating a context block."""

    position: Position = Field(default=0, description="Ascending order in the prompt.")
    enabled: bool = True


class ContextBlock(ContextBlockCreate):
    """A stored context block."""

    id: str
    revision: int = Field(ge=1)
    updated_by: str | None = None
    created_at: datetime
    updated_at: datetime


class ContextBlockPatch(BaseModel):
    """Request body for a partial context block update."""

    expected_revision: int = Field(
        ge=1, description="The revision the edit was based on; a mismatch is a 409."
    )
    title: str | None = Field(default=None, min_length=1, max_length=200)
    body: str | None = Field(default=None, min_length=1)
    position: Position | None = None
    enabled: bool | None = None

    def changes(self) -> dict[str, object]:
        """The fields this patch sets."""
        return self.model_dump(exclude={"expected_revision"}, exclude_none=True)


__all__ = [
    "ContextBlock",
    "ContextBlockContent",
    "ContextBlockCreate",
    "ContextBlockPatch",
]
