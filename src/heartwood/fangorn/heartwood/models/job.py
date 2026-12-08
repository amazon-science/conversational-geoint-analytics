"""Base job payload model for Valkey Stream dispatch.

All job types (agent, capability, plan) extend BaseJobPayload to
ensure a consistent contract across the stream boundary.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_serializer, model_validator

from fangorn.heartwood.utils.context import RequestContext


class BaseJobPayload(BaseModel):
    """Shared fields for every Valkey Stream job payload.

    Subclasses add job-specific fields. The worker uses ``job_type``
    to route and ``execution_id`` to track lifecycle uniformly.
    """

    job_type: str = Field(description="Discriminator for payload routing.")
    execution_id: str = Field(description="Unique execution identifier.")
    workspace_id: str = Field(default="", description="Workspace context.")
    user_id: str = Field(default="", description="Originating user.")
    request_context: RequestContext | str = Field(
        default="",
        description="RequestContext — accepts JSON string for rolling-deploy compat.",
    )
    traceparent: str = Field(
        default="", description="W3C traceparent header for distributed tracing."
    )

    @model_validator(mode="before")
    @classmethod
    def _parse_request_context(cls, values: dict) -> dict:
        rc = values.get("request_context")
        if isinstance(rc, str) and rc:
            values["request_context"] = RequestContext.model_validate_json(rc)
        return values

    @field_serializer("request_context")
    def _serialize_request_context(self, v: RequestContext | str) -> str:
        if isinstance(v, RequestContext):
            return v.model_dump_json()
        return v

    def get_request_context(self) -> RequestContext:
        """Return a typed RequestContext, parsing from JSON if needed."""
        if isinstance(self.request_context, str):
            if not self.request_context:
                raise ValueError("Job has no request_context")
            return RequestContext.model_validate_json(self.request_context)
        return self.request_context
