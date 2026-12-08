"""Contracts for a capability build the worker runs on an agent's behalf.

An agent authors a ``BuildSpec`` and submits it. The worker executes the recipe
without an LLM and reports either a ``BuildCompleted`` or a ``BuildFailed``.
"""

from __future__ import annotations

import ast
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

from fangorn.entmoot.domain.script_parameters import (
    referenced_parameter_names,
    substitute_parameters,
)

BUILD_STATUS_DEFAULT_WAIT_S = 10.0
"""How long a status request waits when the caller does not say.

Short, so a turn that only wants to know where a build stands does not sit on a
worker slot that a queued build may need. A caller that must wait asks for more,
up to ``BUILD_STATUS_MAX_WAIT_S``.
"""

BUILD_STATUS_MAX_WAIT_S = 240.0
"""Longest a status request waits for a build to finish.

The waiting turn holds a worker slot that a queued build may need to start, so
a longer wait returns the build as it stands for the caller to ask again.
"""

# Metric names the training code logs to MLflow and the worker reads back.
_METRICS_BY_TASK: dict[str, frozenset[str]] = {
    "classification": frozenset({"accuracy", "balanced_accuracy", "f1_macro"}),
    "regression": frozenset({"r2"}),
    "anomaly_detection": frozenset({"anomaly_rate"}),
    "compute": frozenset(),
}


class TaskType(StrEnum):
    """What a build produces. ``COMPUTE`` deploys code and trains nothing."""

    CLASSIFICATION = "classification"
    REGRESSION = "regression"
    ANOMALY_DETECTION = "anomaly_detection"
    COMPUTE = "compute"


class BuildStage(StrEnum):
    """The worker step a failed build stopped at.

    ``PUBLISH`` follows ``REGISTER`` when the model was registered as a
    candidate: roots scores it on the training holdout and then makes it the
    version that serves.
    """

    TRAIN = "train"
    EVALUATE = "evaluate"
    DEPLOY = "deploy"
    REGISTER = "register"
    PUBLISH = "publish"
    WORKER_LOST = "worker_lost"


def inference_script_name(capability_name: str) -> str:
    """Name a capability's inference script is saved under."""
    return f"{capability_name}-inference"


class InferenceScript(BaseModel):
    """A script that derives a capability's features from raw data and scores them.

    Checked the way ``scripts.check`` checks one, so a script that cannot run is
    refused when the spec is submitted rather than after a training run.
    """

    code: str = Field(
        description="Script source. Reference what varies per run as $params.<name>.",
    )
    params: dict[str, Any] = Field(
        default_factory=dict, description="Default values for the $params it uses."
    )
    description: str = Field(default="", description="What the script scores.")

    @model_validator(mode="after")
    def _is_runnable(self) -> Self:
        """Require non-empty code, a default for every $params.<name>, and a parse."""
        if not self.code.strip():
            raise ValueError("code is empty")
        missing = sorted(referenced_parameter_names(self.code) - set(self.params))
        if missing:
            raise ValueError(
                f"code references $params.{{{', '.join(missing)}}} not in params"
            )
        try:
            ast.parse(substitute_parameters(self.code, self.params))
        except SyntaxError as e:
            raise ValueError(f"SyntaxError: {e.msg} (line {e.lineno})") from e
        return self


class Recipe(BaseModel):
    """The code and serving contract the worker executes."""

    training_code: str | None = Field(
        default=None,
        description="Training script run as a Kubernetes Job.",
    )
    predictor_code: str | None = Field(
        default=None,
        description=(
            "Source defining predict(payload). The whole capability for a compute "
            "build; otherwise optional feature derivation around the trained model."
        ),
    )
    framework: Literal["sklearn", "xgboost"] = Field(
        default="sklearn", description="Framework the trained model is served on."
    )
    input_schema: dict[str, Any] | None = Field(
        default=None,
        description=(
            "JSON Schema of one invocation's input. Required for a new "
            "capability; a retrain that leaves it out keeps the capability's own."
        ),
    )
    output_schema: dict[str, Any] | None = Field(
        default=None,
        description=(
            "JSON Schema of the response callers receive. Required for a new "
            "capability; a retrain that leaves it out keeps the capability's own."
        ),
    )
    sample_input: dict[str, Any] = Field(
        description="Payload the worker smoke-invokes the capability with."
    )
    description: str = Field(min_length=1, description="What the capability does.")
    instructions: str = Field(
        min_length=1, description="How to call the capability and its caveats."
    )
    inference_script: InferenceScript | None = Field(
        default=None,
        description=(
            "Script that turns raw data into the model's features and scores it. "
            "Saved as '<capability_name>-inference' once the capability registers."
        ),
    )

    def output_envelope_problem(self) -> str | None:
        """Why ``output_schema`` misdescribes what callers receive, if it does.

        The serving runtime answers every call with ``{"predictions": [...]}``,
        one entry per record. Checked on submit rather than on every read, so a
        spec stored before the check still loads. A schema left out is the
        capability's stored one, which passed this check when it was submitted.
        """
        if self.output_schema is None:
            return None
        properties = self.output_schema.get("properties")
        if isinstance(properties, dict) and "predictions" in properties:
            return None
        return (
            'callers receive {"predictions": [...]}, one entry per record, so it '
            'must declare a top-level "predictions" array and describe each '
            'entry under its "items"'
        )


class BuildSpec(BaseModel):
    """A request to build one capability, checked for completeness on creation."""

    objective: str = Field(
        min_length=1, description="What the capability is for, in the user's terms."
    )
    capability_name: str = Field(
        pattern=r"^[A-Za-z0-9_-]{1,64}$",
        description="MCP-safe name the capability registers under. An existing "
        "capability of that name is retrained in place.",
    )
    task_type: TaskType = Field(description="What the build produces.")
    dataset_id: str | None = Field(
        default=None, description="Workspace dataset the model trains on."
    )
    target: str | None = Field(default=None, description="Label column.")
    primary_metric: str | None = Field(
        default=None, description="Holdout metric the training code logs."
    )
    recipe: Recipe = Field(description="Code and serving contract to execute.")

    @model_validator(mode="after")
    def _fields_match_task(self) -> Self:
        """Require the fields the task type needs, so the worker never guesses."""
        problems = [f"missing {name}" for name in self._missing_fields()]
        allowed = _METRICS_BY_TASK[self.task_type]
        if self.primary_metric is not None and self.primary_metric not in allowed:
            choices = ", ".join(sorted(allowed)) or "none, since nothing is trained"
            problems.append(
                f"primary_metric {self.primary_metric!r} does not suit "
                f"{self.task_type.value} (allowed: {choices})"
            )
        if self.task_type is TaskType.COMPUTE and self.recipe.training_code:
            problems.append("a compute build has no recipe.training_code")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def _missing_fields(self) -> list[str]:
        if self.task_type is TaskType.COMPUTE:
            required = {"recipe.predictor_code": self.recipe.predictor_code}
        else:
            required = {
                "dataset_id": self.dataset_id,
                "primary_metric": self.primary_metric,
                "recipe.training_code": self.recipe.training_code,
            }
            if self.task_type is not TaskType.ANOMALY_DETECTION:
                required["target"] = self.target
        return [name for name, value in required.items() if not value]


class MetricRegression(BaseModel):
    """How a published version's evaluation compares with the one it replaced.

    Roots compares them when it publishes the version, as it owns the metrics
    and which way each is better. Reported only; a worse score never stops a
    build.
    """

    metric: str = Field(description="Metric both evaluations measured.")
    previous: float = Field(description="The replaced version's value.")
    current: float = Field(description="The new version's value.")
    worse: bool = Field(
        description="The new value is worse: lower for accuracy, F1 and r2, "
        "higher for mae and rmse. Equal is not worse."
    )


class BuildCompleted(BaseModel):
    """A build that registered a working capability.

    A trained model whose Job wrote a holdout is registered as a candidate,
    scored by roots on that holdout and then published (``published_via`` is
    ``candidate``). Anything else is registered directly, as builds always were.
    """

    outcome: Literal["completed"] = "completed"
    build_id: str = Field(description="Execution id of the build job.")
    capability_name: str = Field(description="Name the capability registered under.")
    capability_id: str = Field(description="Server-assigned capability id.")
    endpoint_name: str = Field(description="KServe InferenceService serving it.")
    model_uri: str | None = Field(
        default=None, description="MLflow model served; None for a compute build."
    )
    primary_metric: str | None = Field(
        default=None, description="Holdout metric reported by the training run."
    )
    metric_value: float | None = Field(
        default=None, description="Value of primary_metric on the holdout split."
    )
    baseline_value: float | None = Field(
        default=None,
        description=(
            "primary_metric for random guessing on the same holdout rows, which "
            "metric_value beat. None for a task without labels."
        ),
    )
    created: bool | None = Field(
        default=None,
        description="True for a new capability, False for a retrain of an "
        "existing one; None when roots did not say.",
    )
    inference_script_id: str | None = Field(
        default=None, description="Saved inference script, when the spec had one."
    )
    inference_script_error: str | None = Field(
        default=None,
        description=(
            "Why the spec's inference script was not saved. The capability is "
            "registered regardless."
        ),
    )
    version: int | None = Field(
        default=None, description="Capability version this build made active."
    )
    published_via: Literal["candidate", "direct"] = Field(
        default="direct",
        description="candidate: registered as a candidate, evaluated by roots "
        "on the holdout and published. direct: registered as the active version "
        "without an evaluation.",
    )
    evaluation: dict[str, Any] | None = Field(
        default=None,
        description="roots' evaluation of the endpoint on the holdout "
        "(primary_metric, metric_value, baseline_value, rows, target, "
        "holdout_location, endpoint_name, evaluated_at). None for a direct "
        "registration.",
    )
    schema_change: Literal["new", "none", "compatible"] | None = Field(
        default=None,
        description="How the interface changed from the version it replaced; "
        "new for a first version. None for a direct registration.",
    )
    replaced_version: int | None = Field(
        default=None, description="Version this one replaced, if any."
    )
    regression: MetricRegression | None = Field(
        default=None,
        description="This version's evaluation against the replaced one's, "
        "when both measured the same metric and it has a better direction.",
    )


class BuildFailed(BaseModel):
    """A build that stopped before it registered a capability."""

    outcome: Literal["failed"] = "failed"
    build_id: str = Field(description="Execution id of the build job.")
    stage: BuildStage = Field(description="Worker step the build stopped at.")
    error: str = Field(description="Why the step failed.")
    log_tail: str | None = Field(
        default=None, description="End of the training pod's log, when it ran."
    )
    cluster: bool = Field(
        default=False,
        description="The cluster could not run the spec (no room or time to "
        "train, an endpoint that never became ready without its code crashing, "
        "an endpoint that went missing, provenance the platform did not record "
        "for publishing, a lost worker), so another build of the "
        "same spec would not help. A predictor that runs and crash-loops is the "
        "spec's failure.",
    )


BuildResult = Annotated[BuildCompleted | BuildFailed, Field(discriminator="outcome")]


class BuildStatus(BaseModel):
    """Where a submitted build stands."""

    build_id: str = Field(description="Execution id of the build job.")
    status: str = Field(
        description="queued, running, cancelling, completed, failed or cancelled."
    )
    result: BuildResult | None = Field(
        default=None,
        description="How the build ended; None while it runs, or if it was "
        "cancelled before it started.",
    )
    spec: BuildSpec = Field(description="The build request as submitted.")


__all__ = [
    "BUILD_STATUS_DEFAULT_WAIT_S",
    "BUILD_STATUS_MAX_WAIT_S",
    "BuildCompleted",
    "BuildFailed",
    "BuildResult",
    "BuildSpec",
    "BuildStage",
    "BuildStatus",
    "InferenceScript",
    "MetricRegression",
    "Recipe",
    "TaskType",
    "inference_script_name",
]
