"""Job payload that carries a submitted capability build to the worker."""

from pydantic import Field

from fangorn.entmoot.domain.models.build import BuildSpec
from fangorn.heartwood.models.job import BaseJobPayload


class ModelBuildJobPayload(BaseJobPayload):
    """A build on its way from the turn that submitted it to a worker."""

    job_type: str = Field(default="model_build", description="Job type discriminator.")
    session_id: str = Field(
        min_length=1, description="Chat session the build belongs to."
    )
    spec: BuildSpec = Field(description="The validated build request.")


__all__ = ["ModelBuildJobPayload"]
