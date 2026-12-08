"""Rolling a capability back to an earlier version: the request and its outcome."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fangorn.heartwood.models.job import BaseJobPayload

# Matches what roots-mlops-capabilities stores with the version.
MAX_ROLLBACK_REASON_LENGTH = 1000

ROLLBACK_EXECUTION_TYPE = "capability_rollback"


class CapabilityRollbackRequest(BaseModel):
    """What an operator asks for: the version to restore, and why."""

    model_config = ConfigDict(extra="forbid")

    to_version: int = Field(ge=1, description="The earlier version to restore.")
    reason: str = Field(
        min_length=1,
        max_length=MAX_ROLLBACK_REASON_LENGTH,
        description="Why the capability is rolled back; recorded with the version.",
    )

    @field_validator("reason")
    @classmethod
    def _reason_has_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason must not be blank")
        return value


class CapabilityRollbackAccepted(BaseModel):
    """The queued rollback, and where to follow it."""

    execution_id: str
    capability_name: str
    to_version: int
    status_url: str = Field(
        description="Poll this for the rollback's status and, when it ends, its "
        "result (output_summary) or error."
    )


class CapabilityRollbackJobPayload(BaseJobPayload):
    """A rollback on its way from the route that accepted it to a worker."""

    job_type: str = Field(
        default=ROLLBACK_EXECUTION_TYPE, description="Job type discriminator."
    )
    capability_name: str = Field(min_length=1)
    to_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=MAX_ROLLBACK_REASON_LENGTH)


class CapabilityRollbackResult(BaseModel):
    """A completed rollback: the new version that now serves the restored model."""

    capability_name: str
    rolled_back_from: int = Field(description="The version that was restored.")
    version: int = Field(description="The new version, now active.")
    endpoint_name: str = Field(description="The new endpoint serving it.")
    model_uri: str = Field(description="The exact model it serves, as before.")
    code_sha256: str | None = Field(
        default=None, description="Digest of the predictor code, when it has any."
    )
    evaluation: dict[str, Any] = Field(
        description="The new version's evaluation on the restored version's holdout."
    )
    replaced_version: int | None = Field(
        default=None, description="The version it replaced, now retired."
    )
    discoverable: bool = False
    duration_ms: int = 0


__all__ = [
    "MAX_ROLLBACK_REASON_LENGTH",
    "ROLLBACK_EXECUTION_TYPE",
    "CapabilityRollbackAccepted",
    "CapabilityRollbackJobPayload",
    "CapabilityRollbackRequest",
    "CapabilityRollbackResult",
]
