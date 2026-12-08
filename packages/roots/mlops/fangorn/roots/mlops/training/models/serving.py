"""Model serving endpoint models."""

from datetime import datetime

from pydantic import BaseModel, Field


class ModelEndpoint(BaseModel):
    """Status of a KServe InferenceService endpoint.

    Model-agnostic: model-specific metadata (feature columns, input format,
    etc.) lives in the model_metadata dict, keyed by fangorn.* annotation names.
    """

    name: str = Field(description="InferenceService name")
    model_name: str = Field(description="MLflow registered model name")
    model_version: str = Field(description="Model version deployed")
    url: str | None = Field(default=None, description="Cluster-internal prediction URL")
    status: str = Field(
        default="UNKNOWN",
        description="Endpoint status: READY, PENDING, FAILED, UNKNOWN",
    )
    workspace_id: str = Field(description="Owning workspace")
    created_at: datetime = Field(description="Endpoint creation time")
    framework: str = Field(
        default="sklearn",
        description="Model framework: sklearn, pytorch, tensorflow, custom",
    )
    model_metadata: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Model metadata from ISVC annotations (fangorn.* keys). "
            "Includes feature columns, target column, execution context, etc."
        ),
    )


# The exact models:/<name>/<version> an InferenceService serves, stamped by
# Deploy so roots-mlops-capabilities can read what an endpoint serves.
SERVED_MODEL_ANNOTATION = "fangorn.deploy/model-uri"


class ServedArtifact(BaseModel):
    """Files an endpoint serves: every object under one S3 prefix.

    Nothing under ``uri`` is ever replaced. Predictor code is identified by its
    digest, a model by the exact model it was copied from.
    """

    uri: str = Field(description="s3:// URI of the prefix")
    sha256: str | None = Field(
        default=None,
        description="Predictor code: SHA-256 of its sha256sum manifest",
    )
    model_uri: str | None = Field(
        default=None,
        description="A model: models:/<name>/<version>, or the s3:// URI given",
    )
    framework: str | None = Field(
        default=None,
        description="A bare model: the KServe built-in runtime serving it",
    )
