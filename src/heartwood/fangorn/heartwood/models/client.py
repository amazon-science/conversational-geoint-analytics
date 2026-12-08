"""Client domain models."""

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ClientInfo(BaseModel):
    """Information about a client/user."""

    model_config = ConfigDict(frozen=True)

    client_id: str = Field(description="Unique client identifier")
    name: str | None = Field(default=None, description="Optional client name")
    email: str | None = Field(default=None, description="Optional client email")
    organization: str | None = Field(default=None, description="Optional organization")
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="Additional client metadata"
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp when client was created",
    )
