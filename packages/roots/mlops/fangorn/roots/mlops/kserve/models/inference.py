"""KServe inference models."""

import json
from datetime import datetime

from pydantic import BaseModel, Field

from fangorn.heartwood.exceptions.codes import EndpointNotReadyCause


class EndpointCondition(BaseModel):
    """One KServe status condition, verbatim.

    ``status`` alone answers "is it up?"; ``reason`` and ``message`` are the only
    place the *cause* is recorded. KServe writes the specific failure to the
    sub-conditions (``PredictorReady``, ``PredictorConfigurationReady``,
    ``IngressReady``) more often than to ``Ready``, which is why the whole list is
    carried rather than just the aggregate.
    """

    type: str = Field(description="Condition type, e.g. Ready, PredictorReady")
    status: str = Field(
        default="Unknown", description='Condition status: "True", "False", "Unknown"'
    )
    reason: str = Field(default="", description="Machine-readable failure reason")
    message: str = Field(default="", description="Human-readable failure detail")

    @property
    def is_satisfied(self) -> bool:
        return self.status == "True"

    def summary(self) -> str:
        """One-line rendering: ``Type: Status (Reason) — message``."""
        text = f"{self.type}: {self.status}"
        if self.reason:
            text += f" ({self.reason})"
        if self.message:
            text += f" — {self.message}"
        return text


# Container exit codes worth naming. A bare "exit 139" is a number; the name is
# the diagnosis. 139 in particular is the failure mode the predictor image's
# Python-minor pin exists to prevent: a cloudpickled class unpickled under a
# different CPython minor builds a malformed code object that segfaults on first
# call, so the pod dies on its first request rather than at load.
EXIT_CODE_MEANINGS = {
    137: "SIGKILL — usually the OOM killer (raise memory limits)",
    139: "SIGSEGV — segmentation fault (a cloudpickle/CPython version skew "
    "produces exactly this on first call)",
    143: "SIGTERM — terminated, usually a failed probe or a rollout",
}


class ContainerDiagnostic(BaseModel):
    """One container's state inside a predictor pod.

    Init containers are included and matter most: KServe's
    ``storage-initializer`` is where a model artifact download fails, and a pod
    stuck there never reaches the predictor container at all.
    """

    name: str = Field(description="Container name")
    is_init: bool = Field(default=False, description="An initContainer")
    ready: bool = Field(default=False, description="Passing its readiness probe")
    restart_count: int = Field(default=0, description="Restarts so far")
    state: str = Field(
        default="unknown", description="waiting, running, terminated, or unknown"
    )
    reason: str = Field(default="", description="Waiting/terminated reason")
    message: str = Field(default="", description="Waiting/terminated message")
    exit_code: int | None = Field(
        default=None, description="Exit code if it has terminated"
    )
    image: str = Field(default="", description="Image the container runs")
    image_id: str = Field(
        default="",
        description="Digest of the image the node pulled; empty until it has",
    )

    def summary(self) -> str:
        """One-line rendering, with the exit code interpreted where known."""
        label = f"initContainer {self.name}" if self.is_init else self.name
        text = f"{label}: {self.state}"
        if self.reason:
            text += f" ({self.reason})"
        if self.exit_code is not None:
            text += f" exit={self.exit_code}"
            meaning = EXIT_CODE_MEANINGS.get(self.exit_code)
            if meaning:
                text += f" [{meaning}]"
        if self.restart_count:
            text += f" restarts={self.restart_count}"
        if self.message:
            text += f" — {self.message}"
        return text


class PodDiagnostic(BaseModel):
    """A predictor pod's state, plus the log tail if it failed.

    Exists because the InferenceService's own conditions bottom out at
    ``MinimumReplicasUnavailable`` / "Deployment does not have minimum
    availability" — true for a pod still pulling its image, a pod whose artifact
    download 403'd, and a pod crash-looping on import, which are three different
    problems with three different fixes.
    """

    name: str = Field(description="Pod name")
    phase: str = Field(default="Unknown", description="Pod phase")
    containers: list[ContainerDiagnostic] = Field(
        default_factory=list, description="Container states, init containers first"
    )
    logs: str = Field(
        default="",
        description=(
            "Log tail from the container that failed, when one could be read. "
            "For a restarted container this is the PREVIOUS instance's output — "
            "the crash itself, not the fresh start that followed it."
        ),
    )

    @property
    def unready_containers(self) -> list[ContainerDiagnostic]:
        return [c for c in self.containers if not c.ready]


class InferenceEndpoint(BaseModel):
    """A KServe InferenceService discovered via introspection.

    Model-agnostic: supports tabular, image, text, and other modalities.
    Model-specific metadata (feature columns, input format, etc.) lives
    in the model_metadata dict, keyed by fangorn.* annotation names.
    """

    name: str = Field(description="InferenceService name")
    model_name: str = Field(description="Registered model name")
    model_version: str = Field(default="", description="Model version deployed")
    url: str | None = Field(default=None, description="Cluster-internal prediction URL")
    status: str = Field(
        default="UNKNOWN",
        description="Endpoint status: READY, PENDING, FAILED, UNKNOWN",
    )
    status_reason: str = Field(
        default="",
        description="Short reason code from the Ready condition (e.g. why not ready)",
    )
    status_message: str = Field(
        default="",
        description="Human-readable message from the Ready condition; on a "
        "not-ready endpoint this carries the actual cause (image pull, probe "
        "failure, model load error) rather than leaving the caller to guess",
    )
    framework: str = Field(
        default="sklearn",
        description="Model framework: sklearn, pytorch, tensorflow, xgboost, custom",
    )
    workspace_id: str = Field(default="", description="Owning workspace")
    created_at: datetime | None = Field(
        default=None, description="Endpoint creation time"
    )
    model_metadata: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Model metadata from MLflow tags stored as ISVC annotations. "
            "Keys are fangorn.* annotation names (e.g. fangorn.feature_columns, "
            "fangorn.target_column, fangorn.input_format). Values are strings "
            "(JSON-encoded for complex types like lists)."
        ),
    )

    conditions: list[EndpointCondition] = Field(
        default_factory=list,
        description=(
            "KServe status conditions verbatim. Carried so a non-READY endpoint "
            "can report WHY: status alone cannot distinguish a failed artifact "
            "download from a crash-looping container."
        ),
    )
    pod_diagnostics: list[PodDiagnostic] = Field(
        default_factory=list,
        description=(
            "Predictor pod states. Populated on demand (it costs extra API "
            "calls), so an empty list means 'not collected', not 'no pods'."
        ),
    )
    diagnostics_error: str = Field(
        default="",
        description=(
            "Why pod diagnostics could not be collected, if they could not be. "
            "Recorded rather than raised: a diagnostic must never break the "
            "endpoint lookup it is explaining."
        ),
    )

    @property
    def is_ready(self) -> bool:
        return self.status == "READY" and self.url is not None

    @property
    def serving_images(self) -> list[dict[str, str | bool]]:
        """The image each predictor container runs, one entry per container.

        Read off the collected pod states, init containers left out. An
        ``image_id`` is the digest the node pulled, which a tag does not pin;
        it is empty for a container that has not started yet. ``ready`` says
        whether the container passes its readiness probe, i.e. serves. A READY
        endpoint needs only one serving replica, so another can still be
        starting, with no digest; what serves is the ``ready`` entries.
        """
        return [
            {
                "pod": pod.name,
                "container": container.name,
                "image": container.image,
                "image_id": container.image_id,
                "ready": container.ready,
            }
            for pod in self.pod_diagnostics
            for container in pod.containers
            if not container.is_init
        ]

    @property
    def unsatisfied_conditions(self) -> list[EndpointCondition]:
        """Conditions not in ``"True"`` — the diagnostic set for a broken endpoint.

        Ordered with ``Ready`` first, since it is the aggregate verdict, then the
        rest in the order KServe reported them. Empty for a healthy endpoint.
        """
        unsatisfied = [c for c in self.conditions if not c.is_satisfied]
        return sorted(unsatisfied, key=lambda c: c.type != "Ready")

    @property
    def not_ready_cause(self) -> EndpointNotReadyCause | None:
        """Why a not-ready endpoint is not serving, read off its predictor pods.

        The Ready condition says the same thing for a pod that never got a node
        and one that crash-loops, so a caller deciding whether the deployed code
        failed has to look here. None for a ready endpoint, or when no pod
        states were read.
        """
        pods = self.pod_diagnostics
        # No pods reads the same as pods not collected, so it says nothing.
        if self.status == "READY" or self.diagnostics_error or not pods:
            return None
        if all(not pod.containers for pod in pods):
            return EndpointNotReadyCause.UNSCHEDULED
        crashed = any(
            not container.is_init
            and (container.state == "terminated" or container.restart_count > 0)
            for pod in pods
            for container in pod.containers
        )
        return (
            EndpointNotReadyCause.CRASHED if crashed else EndpointNotReadyCause.STARTING
        )

    @property
    def feature_columns(self) -> list[str] | None:
        """Extract feature columns from model metadata (tabular models)."""
        raw = self.model_metadata.get("fangorn.feature_columns")
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else None
        except (json.JSONDecodeError, TypeError):
            return None

    @property
    def target_column(self) -> str | None:
        """Extract target column from model metadata (tabular models)."""
        return self.model_metadata.get("fangorn.target_column")

    @property
    def training_dataset_id(self) -> str | None:
        """Xylem dataset ID of the data used to train this model.

        This is a catalog reference — consumers resolve the current
        location and schema via Xylem. Inference can use any dataset
        with matching columns (e.g. newer data from a live feed).
        """
        return self.model_metadata.get("fangorn.training_dataset_id")


class InferenceResult(BaseModel):
    """Metadata about a completed inference run."""

    total_rows: int = Field(description="Number of rows scored")
    features_used: int = Field(description="Number of feature columns used")
    model_name: str = Field(description="Model that produced predictions")
    model_version: str = Field(description="Model version used")
    endpoint_name: str = Field(description="KServe endpoint used")
    unique_predictions: int | None = Field(
        default=None, description="Distinct prediction values"
    )
