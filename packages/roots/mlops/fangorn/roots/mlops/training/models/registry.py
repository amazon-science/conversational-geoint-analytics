"""Model registry models for MLflow integration."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class ModelStage(str, Enum):
    """Model version lifecycle stage."""

    NONE = "None"
    STAGING = "Staging"
    PRODUCTION = "Production"
    ARCHIVED = "Archived"


class ModelVersion(BaseModel):
    """A versioned instance of a registered model."""

    name: str = Field(description="Registered model name")
    version: str = Field(description="Version number")
    creation_timestamp: datetime | None = Field(
        default=None, description="Creation time"
    )
    last_updated_timestamp: datetime | None = Field(
        default=None, description="Last update time"
    )
    current_stage: ModelStage = Field(
        default=ModelStage.NONE, description="Current lifecycle stage"
    )
    source: str | None = Field(default=None, description="URI of the model artifact")
    run_id: str | None = Field(
        default=None, description="MLflow run that produced this version"
    )
    status: str = Field(default="READY", description="Model version status")
    tags: dict[str, str] = Field(default_factory=dict, description="Version tags")

    @classmethod
    def from_mlflow(cls, data: dict) -> "ModelVersion":
        """Create from MLflow API response."""
        tags = {t["key"]: t["value"] for t in data.get("tags", [])}
        creation = None
        if data.get("creation_timestamp"):
            creation = datetime.fromtimestamp(data["creation_timestamp"] / 1000)
        updated = None
        if data.get("last_updated_timestamp"):
            updated = datetime.fromtimestamp(data["last_updated_timestamp"] / 1000)

        return cls(
            name=data["name"],
            version=data["version"],
            creation_timestamp=creation,
            last_updated_timestamp=updated,
            current_stage=ModelStage(data.get("current_stage", "None")),
            source=data.get("source"),
            run_id=data.get("run_id"),
            status=data.get("status", "READY"),
            tags=tags,
        )


class RegisteredModel(BaseModel):
    """A registered model in the MLflow model registry."""

    name: str = Field(description="Unique model name")
    creation_timestamp: datetime | None = Field(
        default=None, description="Creation time"
    )
    last_updated_timestamp: datetime | None = Field(
        default=None, description="Last update time"
    )
    description: str | None = Field(default=None, description="Model description")
    latest_versions: list[ModelVersion] = Field(
        default_factory=list, description="Latest version per stage"
    )
    tags: dict[str, str] = Field(default_factory=dict, description="Model tags")

    @classmethod
    def from_mlflow(cls, data: dict) -> "RegisteredModel":
        """Create from MLflow API response."""
        tags = {t["key"]: t["value"] for t in data.get("tags", [])}
        versions = [
            ModelVersion.from_mlflow(v) for v in data.get("latest_versions", [])
        ]
        creation = None
        if data.get("creation_timestamp"):
            creation = datetime.fromtimestamp(data["creation_timestamp"] / 1000)
        updated = None
        if data.get("last_updated_timestamp"):
            updated = datetime.fromtimestamp(data["last_updated_timestamp"] / 1000)

        return cls(
            name=data["name"],
            creation_timestamp=creation,
            last_updated_timestamp=updated,
            description=data.get("description"),
            latest_versions=versions,
            tags=tags,
        )
