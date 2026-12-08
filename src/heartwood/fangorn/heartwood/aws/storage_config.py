"""Settings for workspace-scoped storage credentials."""

from __future__ import annotations

from pydantic import Field, field_validator
from pydantic_settings import SettingsConfigDict

from fangorn.heartwood.config.base import BaseLoadableSettings

# The reader role's MaxSessionDuration, and the cap AWS puts on a chained
# AssumeRole (the platform role is itself an assumed Pod Identity session).
MAX_SESSION_SECONDS = 3600
MIN_SESSION_SECONDS = 900


class StorageCredentialsConfig(BaseLoadableSettings):
    """Which credentials readers of workspace data use.

    Environment variables (prefix ``FANGORN_STORAGE_``):

    - ``FANGORN_STORAGE_SCOPED_CREDENTIALS``: read workspace data with
      per-workspace credentials instead of the platform role.
    - ``FANGORN_STORAGE_READER_ROLE_ARN``: the workspace reader role. When
      set, credentials come from ``sts:AssumeRole`` on it, tagged with the
      workspace (``assume-role``). When unset, only a local deployment may
      turn the flag on, and it reads with its own credentials (``local``).
    - ``FANGORN_STORAGE_ALLOW_LOCAL_CREDENTIALS``: marks a local deployment
      (only the local k3s overlay sets it), the one place ``local`` is allowed.
    - ``FANGORN_STORAGE_SESSION_SECONDS``: reader session lifetime.
    """

    model_config = SettingsConfigDict(
        env_prefix="FANGORN_STORAGE_",
        extra="ignore",
        hide_input_in_errors=True,
    )

    scoped_credentials: bool = Field(
        default=False,
        description="Read workspace data with per-workspace credentials",
    )
    reader_role_arn: str | None = Field(
        default=None,
        description="ARN of the workspace reader role (assume-role source)",
    )
    allow_local_credentials: bool = Field(
        default=False,
        description="Allow reading with the process's own credentials (local only)",
    )
    session_seconds: int = Field(
        default=MAX_SESSION_SECONDS,
        ge=MIN_SESSION_SECONDS,
        le=MAX_SESSION_SECONDS,
        description="Lifetime of a reader-role session",
    )

    @field_validator("reader_role_arn", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        """Treat an empty ARN (an unset template variable) as no role."""
        if isinstance(value, str) and not value.strip():
            return None
        return value
