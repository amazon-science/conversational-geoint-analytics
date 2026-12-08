"""Train tool — submit ML training code as a Kubernetes Job.

Submits a training Job and returns its job_id. Completion is detected by
polling GetTrainingJobStatus until the Job reaches a terminal state.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from datetime import UTC, datetime
from textwrap import dedent
from typing import Any

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.core.data_prefix import DataPrefixSettings
from fangorn.roots.core.workspace_location import require_workspace_location
from fangorn.roots.mlops.common.holdouts import holdout_location
from fangorn.roots.mlops.training.app import app, config, tool_scope
from fangorn.roots.mlops.training.services.code_sanitize import sanitize_training_code
from fangorn.roots.mlops.training.services.job_manifest import (
    build_training_job,
    job_input_location,
)
from fangorn.roots.mlops.training.services.scoping import scope_experiment, scope_model
from fangorn.roots.mlops.training.services.training_dataset import (
    MAX_INPUT_OBJECTS,
    NoInputObjectsError,
    TooManyInputObjectsError,
    UnrecordableKeyError,
    record_training_dataset,
)

MAX_TRAIN_ATTEMPTS = 2
_MAX_TRACKED = 256
_DATA_PREFIX = DataPrefixSettings().data_prefix
_train_attempts: OrderedDict[str, int] = OrderedDict()


@app.tool(
    name="Train",
    description=dedent("""
        Submit model training as a Kubernetes Job.

        Submits training code to run in an isolated container with access
        to MLflow for experiment tracking and model registration. Returns
        immediately after submission with a job_id.

        The training script should:
        - Read data from FANGORN_INPUT_TRAIN_LOCATION env var
        - Call mlflow.set_experiment(os.environ["FANGORN_EXPERIMENT_NAME"])
        - Register model via mlflow.sklearn.log_model(...,
          registered_model_name=os.environ["FANGORN_MODEL_NAME"],
          serialization_format=mlflow.sklearn.SERIALIZATION_FORMAT_CLOUDPICKLE)
          IMPORTANT: always pass serialization_format=cloudpickle — the
          KServe sklearn server cannot load the default skops format.
        - Print run_id=<mlflow_run_id> so the platform can fetch metadata
        - Write the held-out rows it scored the model on, as callers will
          send them plus the label column, to
          os.environ["FANGORN_OUTPUT_HOLDOUT_LOCATION"] with df.to_parquet

        Returns a submission confirmation with job_id and the
        holdout_location the Job was given. Poll
        GetTrainingJobStatus with that job_id until the Job reaches a
        terminal state (Succeeded/Failed) to detect completion.

        The confirmation's dataset identifies what the Job reads: every
        object at the dataset's location, listed in a stored manifest whose
        sha256 names them. Every MLflow run the Job starts carries the same
        fields as fangorn.dataset.* tags. Refused when the location is outside
        this workspace, holds no objects or more than 100,000, or has a key
        with a tab or a line break.
    """),
)
async def train(
    ctx: Context,
    code: str = Field(description="Python training script source code."),
    capability_name: str = Field(
        description="Identifier for this capability (drives naming)."
    ),
    dataset: dict | None = Field(
        default=None,
        description="Training dataset (WorkspaceObject dict with location).",
    ),
    resources: dict | None = Field(
        default=None,
        description="Resource hints: {memory_gb, cpu, gpu}.",
    ),
    framework: str = Field(
        default="sklearn",
        description="Model framework (sklearn, pytorch, xgboost, tensorflow).",
    ),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        execution_id = getattr(tc.worker, "execution_id", None) or ""

        if execution_id:
            _train_attempts[execution_id] = _train_attempts.get(execution_id, 0) + 1
            _train_attempts.move_to_end(execution_id)
            while len(_train_attempts) > _MAX_TRACKED:
                _train_attempts.popitem(last=False)
            if _train_attempts[execution_id] > MAX_TRAIN_ATTEMPTS:
                tc.raise_error(
                    f"Training retry limit reached ({MAX_TRAIN_ATTEMPTS} attempts). "
                    f"Failing build to prevent resource exhaustion. "
                    f"Check cluster capacity and resolve scheduling issues before retrying.",
                    ErrorCode.INVOCATION_ERROR,
                )

        from fangorn.roots.mlops.training.models import ResourceHints  # noqa: PLC0415

        parsed_resources = None
        if resources:
            try:
                raw = json.loads(resources) if isinstance(resources, str) else resources
                parsed_resources = ResourceHints(**(raw or {}))
            except (json.JSONDecodeError, ValueError) as e:
                tc.raise_error(f"Invalid resources: {e}", ErrorCode.QUERY_ERROR)

        scoped_experiment = scope_experiment(capability_name, workspace_id)
        scoped_model = scope_model(capability_name, workspace_id)

        # Build inputs dict from dataset. The training wrapper exports each
        # input as FANGORN_INPUT_<NAME>_LOCATION (= input_value["location"], "" if
        # absent) and the generated script reads FANGORN_INPUT_TRAIN_LOCATION.
        # Three failure modes, all fixed by validating here at the boundary:
        #   * No dataset at all → zero inputs → script crashes ~30s into a K8s
        #     Job with `KeyError: 'FANGORN_INPUT_TRAIN_LOCATION'`.
        #   * Dataset dict with a missing/empty `location` → the env var is set
        #     to "" → the script reads an empty path and dies with
        #     `FileNotFoundError: ... ''`.
        #   * A `location` the Job pod cannot read: a bare unresolvable
        #     dataset id that never got resolved to an s3:// ref, or a local
        #     notebook path (`/mnt/x.parquet`) — the notebook and the Job run in
        #     separate pods with no shared filesystem, so anything but s3:// dies
        #     ~19 min into a run of retrying Jobs with `FileNotFoundError`.
        # Each wastes a full Job cycle and leaves a confusing Failed pod. Fail
        # fast here with an actionable message the agent can correct from.
        inputs: dict[str, Any] = {}
        if dataset:
            if isinstance(dataset, dict):
                inputs["train"] = dataset
            else:
                inputs["train"] = {"location": str(dataset)}

        train_location = ""
        train_input = inputs.get("train")
        if isinstance(train_input, dict):
            train_location = str(train_input.get("location") or "").strip()
        elif train_input:
            train_location = str(train_input).strip()
        if not train_location:
            tc.raise_error(
                "ml.train() requires a `dataset` with a non-empty `location` "
                "(a WorkspaceObject dict, e.g. the output of a data tool). The "
                "training script reads FANGORN_INPUT_TRAIN_LOCATION from it; "
                f"received dataset={dataset!r}, which resolves to no location. "
                "Pass the dataset you want to train on.",
                ErrorCode.QUERY_ERROR,
            )
        if not train_location.startswith("s3://"):
            # The Job pod is separate from the notebook pod and shares no
            # filesystem — it can ONLY read an s3:// location. A non-s3:// value
            # is either a bare dataset id that never resolved to a ref (the
            # gateway couldn't find it) or a local notebook path
            # (df.to_parquet("/mnt/...")). Both make the Job die with
            # FileNotFoundError far from the cause. Name the fix at the boundary.
            tc.raise_error(
                "ml.train() cannot read training data at "
                f"{train_location!r}: the training Job runs in a separate pod "
                "with no access to the notebook filesystem, so the dataset "
                "`location` must be an s3:// URI. This value is either a local "
                "path (e.g. df.to_parquet('/mnt/x.parquet') — the Job can't see "
                "it) or a dataset id that did not resolve to a stored dataset. "
                "To train on data you built in the notebook, persist it first "
                "with workspace.save(df, name=...) and pass the returned handle "
                "as `dataset`; to train on an existing dataset, pass a handle "
                "from data.query()/analytics.sql() or a valid dataset id.",
                ErrorCode.QUERY_ERROR,
            )

        # The location the Job reads, which Train also lists with the pod's
        # role, must be inside the caller's workspace. The gateway resolves it
        # from the catalogue, but this server can also be called directly.
        job_location = job_input_location(train_input)
        require_workspace_location(
            job_location,
            workspace_id=workspace_id,
            bucket=config.s3_bucket,
            data_prefix=_DATA_PREFIX,
            argument="dataset",
        )
        try:
            async with tc.s3_session.create_client("s3") as s3:
                dataset_identity = await record_training_dataset(
                    s3,
                    location=job_location,
                    dataset_id=train_input.get("id"),
                    bucket=config.s3_bucket,
                    prefix=config.dataset_manifest_s3_prefix,
                    workspace_id=workspace_id,
                )
        except NoInputObjectsError:
            tc.raise_error(
                f"The training dataset has no objects at {job_location}, so the "
                "training Job would have nothing to read. Pass a dataset that "
                "holds data.",
                ErrorCode.QUERY_ERROR,
            )
        except TooManyInputObjectsError:
            tc.raise_error(
                f"The training dataset at {job_location} holds more than "
                f"{MAX_INPUT_OBJECTS} objects. Train records every object the "
                "Job reads and refuses more than that. Train on a dataset "
                "stored in fewer files.",
                ErrorCode.QUERY_ERROR,
            )
        except UnrecordableKeyError:
            tc.raise_error(
                f"An object in the training dataset at {job_location} has a tab "
                "or a line break in its key, which Train cannot record. Rename "
                "the object or train on another dataset.",
                ErrorCode.QUERY_ERROR,
            )
        except Exception as e:
            logger.exception(f"Could not record the training dataset: {e}")
            tc.raise_error(
                f"Could not record the training dataset at {job_location}: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        ts = datetime.now(tz=UTC).strftime("%Y%m%d-%H%M%S")
        run_name = f"{capability_name}-{ts}"
        # K8s names must be <= 63 chars, lowercase, alphanumeric + hyphens
        run_name = run_name[:63].lower().replace("_", "-")
        holdout = holdout_location(
            run_name,
            workspace_id=workspace_id,
            bucket=config.s3_bucket,
            data_prefix=_DATA_PREFIX,
        )

        # Defensive repair: strip sklearn kwargs the agent sometimes emits that
        # current sklearn has removed (e.g. LogisticRegression(multi_class=...)),
        # which would otherwise TypeError, crash the Job, and burn the retry
        # budget. Behavior-preserving; logged when it fires.
        code, _stripped = sanitize_training_code(code)

        labels: dict[str, str] = {}
        execution_id = getattr(tc.worker, "execution_id", None) or ""
        if execution_id:
            labels["fangorn.dev/execution-id"] = execution_id

        try:
            await tc.mlflow.ensure_registered_model(scoped_model)
        except Exception as e:
            logger.warning(f"Could not pre-create registered model {scoped_model}: {e}")

        manifest = build_training_job(
            code=code,
            inputs=inputs,
            resources=parsed_resources,
            workspace_id=workspace_id,
            run_name=run_name,
            experiment_name=scoped_experiment,
            model_name=scoped_model,
            namespace=config.training_namespace,
            image=config.training_image,
            mlflow_tracking_uri=config.mlflow_tracking_uri,
            aws_region=config.aws_region,
            labels=labels,
            env_from=tc.env_from,
            timeout_seconds=config.training_timeout_seconds,
            service_account=tc.service_account,
            default_cpu=config.training_default_cpu,
            default_memory_gb=config.training_default_memory_gb,
            release=config.release,
            run_tags=dataset_identity.run_tags(),
            holdout_location=holdout,
        )

        try:
            result = await tc.jobs.create_job(manifest)
            job_id = result.get("metadata", {}).get("name", run_name)
        except Exception as e:
            logger.exception(f"Job submission failed: {e}")
            tc.raise_error(
                f"Training submission failed: {e}", ErrorCode.INVOCATION_ERROR
            )

        logger.info(f"Training submitted: {job_id}")

        response_data = {
            "capability_name": capability_name,
            "model_name": scoped_model,
            "job_id": job_id,
            "framework": framework,
            "status": "submitted",
            "dataset": dataset_identity.model_dump(),
            "holdout_location": holdout,
        }

        lines = [
            json.dumps(response_data),
            "",
            "# Training Submitted",
            "",
            f"**Job:** {job_id}",
            f"**Model name:** {scoped_model}",
            f"**Framework:** {framework}",
            f"**Dataset:** {dataset_identity.objects} objects, "
            f"{dataset_identity.bytes} bytes, manifest "
            f"{dataset_identity.manifest_sha256}",
            "",
            "Training is running. Poll GetTrainingJobStatus with this job_id",
            "until the Job reaches a terminal state (Succeeded/Failed).",
        ]
        return tc.text_response("\n".join(lines))
