"""Resource hints for training job submissions."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ResourceHints(BaseModel):
    """Compute resource hints for a training job."""

    memory_gb: int | None = Field(default=None, description="Memory limit in GiB")
    cpu: int | None = Field(default=None, description="CPU core limit")
    gpu: str | None = Field(
        default=None, description="GPU type or count (e.g. '1', 't4')"
    )
    runtime_image: str | None = Field(
        default=None,
        description="Custom container image (overrides default training image)",
    )
