"""Experiment and run models for MLflow integration."""

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class ExperimentStatus(str, Enum):
    """MLflow experiment lifecycle status."""

    ACTIVE = "ACTIVE"
    DELETED = "DELETED"


class RunStatus(str, Enum):
    """MLflow run lifecycle status."""

    RUNNING = "RUNNING"
    SCHEDULED = "SCHEDULED"
    FINISHED = "FINISHED"
    FAILED = "FAILED"
    KILLED = "KILLED"


class Param(BaseModel):
    """A key-value parameter logged to a run."""

    key: str
    value: str


class Metric(BaseModel):
    """A metric data point logged to a run."""

    key: str
    value: float
    timestamp: int | None = None
    step: int = 0


class Run(BaseModel):
    """An MLflow run within an experiment."""

    run_id: str = Field(description="Unique run identifier")
    experiment_id: str = Field(description="Parent experiment ID")
    status: RunStatus = Field(description="Current run status")
    start_time: datetime | None = Field(default=None, description="Run start time")
    end_time: datetime | None = Field(default=None, description="Run end time")
    params: list[Param] = Field(default_factory=list, description="Run parameters")
    metrics: list[Metric] = Field(default_factory=list, description="Run metrics")
    tags: dict[str, str] = Field(default_factory=dict, description="Run tags")
    artifact_uri: str | None = Field(
        default=None, description="Root artifact URI for this run"
    )

    @classmethod
    def from_mlflow(cls, data: dict) -> "Run":
        """Create from MLflow API response."""
        info = data.get("info", {})
        run_data = data.get("data", {})

        params = [
            Param(key=p["key"], value=p["value"]) for p in run_data.get("params", [])
        ]
        metrics = [
            Metric(
                key=m["key"],
                value=m["value"],
                timestamp=m.get("timestamp"),
                step=m.get("step", 0),
            )
            for m in run_data.get("metrics", [])
        ]
        tags = {t["key"]: t["value"] for t in run_data.get("tags", [])}

        start_time = None
        if info.get("start_time"):
            start_time = datetime.fromtimestamp(info["start_time"] / 1000)
        end_time = None
        if info.get("end_time"):
            end_time = datetime.fromtimestamp(info["end_time"] / 1000)

        return cls(
            run_id=info["run_id"],
            experiment_id=info.get("experiment_id", ""),
            status=RunStatus(info.get("status", "RUNNING")),
            start_time=start_time,
            end_time=end_time,
            params=params,
            metrics=metrics,
            tags=tags,
            artifact_uri=info.get("artifact_uri"),
        )


class Experiment(BaseModel):
    """An MLflow experiment grouping related runs."""

    experiment_id: str = Field(description="Unique experiment identifier")
    name: str = Field(description="Experiment name")
    artifact_location: str | None = Field(
        default=None, description="Default artifact storage location"
    )
    lifecycle_stage: ExperimentStatus = Field(
        default=ExperimentStatus.ACTIVE,
        description="Experiment lifecycle stage",
    )
    tags: dict[str, str] = Field(default_factory=dict, description="Experiment tags")
    creation_time: datetime | None = Field(default=None, description="Creation time")
    last_update_time: datetime | None = Field(
        default=None, description="Last update time"
    )

    @classmethod
    def from_mlflow(cls, data: dict) -> "Experiment":
        """Create from MLflow API response."""
        tags = {t["key"]: t["value"] for t in data.get("tags", [])}

        creation_time = None
        if data.get("creation_time"):
            creation_time = datetime.fromtimestamp(data["creation_time"] / 1000)
        last_update = None
        if data.get("last_update_time"):
            last_update = datetime.fromtimestamp(data["last_update_time"] / 1000)

        return cls(
            experiment_id=data["experiment_id"],
            name=data["name"],
            artifact_location=data.get("artifact_location"),
            lifecycle_stage=ExperimentStatus(
                data.get("lifecycle_stage", "active").upper()
            ),
            tags=tags,
            creation_time=creation_time,
            last_update_time=last_update,
        )
