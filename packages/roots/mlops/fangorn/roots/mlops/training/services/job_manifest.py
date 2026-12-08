"""Kubernetes Job manifest builder for ML training."""

from __future__ import annotations

import json
import re
from typing import Any

from fangorn.roots.mlops.training.models import ResourceHints
from fangorn.roots.mlops.training.release import RELEASE_ANNOTATION, RELEASE_RUN_TAG
from fangorn.roots.mlops.training.services.scoping import JOB_WORKSPACE_LABEL

# The MLflow run tag naming the training Job that started the run.
JOB_RUN_TAG = "fangorn.job_id"

# The Job's one container, the one that runs the training code.
TRAINING_CONTAINER = "main"

# MLflow run tags naming the image a Job's code ran in, written after the Job
# succeeds: they outlive the Job and its pod, and training code that has
# exited cannot overwrite them.
TRAINING_IMAGE_RUN_TAG = "fangorn.training_image"
TRAINING_IMAGE_ID_RUN_TAG = "fangorn.training_image_id"
# The environment a run recorded, by the key GetTrainingJobStatus reports it
# under: the release from the Job's run context, the rest from the wrapper.
ENVIRONMENT_RUN_TAGS = {
    "release": RELEASE_RUN_TAG,
    "python_version": "fangorn.python_version",
    "sklearn_version": "fangorn.sklearn_version",
    "packages_sha256": "fangorn.packages_sha256",
}

# Where the training code writes the held-out rows it scored the model on.
HOLDOUT_LOCATION_ENV = "FANGORN_OUTPUT_HOLDOUT_LOCATION"

# Run by the wrapper before the training code: adds the environment the code
# runs in to the tags MLflow puts on every run it starts. The packages are
# hashed as sorted "<normalized name>==<version>" lines, one per installed
# distribution. A failure here is reported and never stops training.
_RECORD_ENVIRONMENT = """\
def _record_environment():
    import hashlib, platform, re
    from importlib import metadata

    packages = sorted({
        re.sub(r"[-_.]+", "-", d.name).lower() + "==" + d.version
        for d in metadata.distributions()
        if d.name
    })
    tags = json.loads(os.environ.get("MLFLOW_RUN_CONTEXT") or "{}")
    tags["fangorn.python_version"] = platform.python_version()
    tags["fangorn.packages_sha256"] = hashlib.sha256(
        "".join(p + "\\n" for p in packages).encode()
    ).hexdigest()
    try:
        tags["fangorn.sklearn_version"] = metadata.version("scikit-learn")
    except metadata.PackageNotFoundError:
        pass
    os.environ["MLFLOW_RUN_CONTEXT"] = json.dumps(tags)


try:
    _record_environment()
except Exception:
    sys.stderr.write(
        "Could not record the training environment:\\n" + traceback.format_exc()
    )
"""

_TRAINING_WRAPPER_TEMPLATE = """\
import sys, io, os, json, traceback, contextlib

{record_environment}
_user_code = {user_code_repr}
_stdout_capture = io.StringIO()

_error = None
try:
    with contextlib.redirect_stdout(_stdout_capture):
        exec(_user_code)
except Exception:
    _error = traceback.format_exc()

# Echo captured output to real stdout for pod log collection.
sys.stdout.write(_stdout_capture.getvalue())
sys.stdout.flush()

# Non-zero exit on error puts the K8s Job into a Failed state, which is
# how the polling path (GetTrainingJobStatus) detects training failure.
if _error:
    sys.stderr.write(_error)
    sys.exit(1)
"""


def _wrap_training_code(code: str) -> str:
    """Wrap user training code with stdout capture and failure signaling."""
    return _TRAINING_WRAPPER_TEMPLATE.format(
        record_environment=_RECORD_ENVIRONMENT, user_code_repr=repr(code)
    )


def _table_format(input_value: dict[str, Any]) -> str:
    fmt = input_value.get("table_format") or "parquet"
    return fmt.value if hasattr(fmt, "value") else fmt


def job_input_location(input_value: dict[str, Any] | str) -> str:
    """The location a training Job reads an input from.

    An Iceberg table is read as every parquet file under its ``data/`` folder,
    so the training script can use ``pd.read_parquet()`` without the catalog.

    Args:
        input_value: The input's WorkspaceObject dict, or a bare location.

    Returns:
        The location, as the Job's FANGORN_INPUT_<NAME>_LOCATION.
    """
    if not isinstance(input_value, dict):
        return str(input_value)
    location = input_value.get("location", "")
    if _table_format(input_value) == "iceberg" and location:
        return location.rstrip("/") + "/data/"
    return location


def build_training_job(
    code: str,
    inputs: dict[str, dict[str, Any]],
    resources: ResourceHints | None,
    workspace_id: str,
    run_name: str,
    experiment_name: str,
    model_name: str,
    namespace: str,
    image: str,
    mlflow_tracking_uri: str,
    timeout_seconds: int,
    aws_region: str,
    labels: dict[str, str] | None = None,
    env_from: list[dict] | None = None,
    service_account: str = "fangorn-platform",
    default_cpu: str = "4",
    default_memory_gb: int = 4,
    release: str = "",
    run_tags: dict[str, str] | None = None,
    holdout_location: str = "",
) -> dict:
    """Build a batch/v1 Job manifest for a training step.

    MLflow turns MLFLOW_RUN_CONTEXT into tags on every run the training code
    starts: ``fangorn.job_id`` names the Job (``run_name``), which is how its
    status finds the model version it registered, and ``run_tags`` are added
    as given. A non-empty ``release`` (the platform's deployed commit) adds
    the ``fangorn.release`` tag, and is set on the Job as the
    ``fangorn.dev/release`` annotation and FANGORN_RELEASE. The wrapper adds
    the environment the code runs in (``fangorn.python_version``,
    ``fangorn.sklearn_version``, ``fangorn.packages_sha256``). A non-empty
    ``holdout_location`` is where the training code writes its held-out rows,
    given to it as FANGORN_OUTPUT_HOLDOUT_LOCATION.
    """
    context_tags = {**(run_tags or {}), JOB_RUN_TAG: run_name}
    if release:
        context_tags[RELEASE_RUN_TAG] = release
    env_vars = [
        {"name": "MLFLOW_TRACKING_URI", "value": mlflow_tracking_uri},
        {"name": "FANGORN_WORKSPACE_ID", "value": workspace_id},
        {"name": "FANGORN_RUN_NAME", "value": run_name},
        {"name": "FANGORN_EXPERIMENT_NAME", "value": experiment_name},
        {"name": "FANGORN_MODEL_NAME", "value": model_name},
        # boto3 in the training script needs a region or it builds an invalid
        # "https://s3..amazonaws.com" endpoint and the Job dies before reading
        # its S3 input. Set both spellings — different libraries read each.
        {"name": "AWS_REGION", "value": aws_region},
        {"name": "AWS_DEFAULT_REGION", "value": aws_region},
        {"name": "MLFLOW_RUN_CONTEXT", "value": json.dumps(context_tags)},
    ]
    if release:
        env_vars.append({"name": "FANGORN_RELEASE", "value": release})
    if holdout_location:
        env_vars.append({"name": HOLDOUT_LOCATION_ENV, "value": holdout_location})
    for input_name, input_value in inputs.items():
        location = job_input_location(input_value)
        if isinstance(input_value, dict):
            table_name = input_value.get("table_name") or input_value.get(
                "id", input_name
            )
            fmt = _table_format(input_value)
            if fmt == "iceberg" and location:
                fmt = "parquet"
        else:
            table_name = input_name
            fmt = "parquet"
        # Defense-in-depth: the training Job pod shares no filesystem with the
        # notebook, so a non-s3:// input location (a local path, or a bare id
        # that never resolved to a stored ref) is unreadable and would only
        # surface as a FileNotFoundError deep inside the Job. The Train tool
        # fail-fasts on this at its boundary; guard the manifest too so
        # no caller can materialize an env var the Job can't act on. Empty is
        # left to the Train-tool guard (it owns the actionable message).
        if location and not str(location).startswith("s3://"):
            raise ValueError(
                f"Training input {input_name!r} has a non-s3:// location "
                f"({location!r}); the training Job can only read s3:// URIs. "
                "Persist notebook-built data with workspace.save(df, name=...) "
                "and pass the returned handle, or pass an existing dataset."
            )
        env_vars.extend([
            {
                "name": f"FANGORN_INPUT_{input_name.upper()}_LOCATION",
                "value": location,
            },
            {
                "name": f"FANGORN_INPUT_{input_name.upper()}_TABLE_NAME",
                "value": table_name,
            },
            {
                "name": f"FANGORN_INPUT_{input_name.upper()}_FORMAT",
                "value": str(fmt),
            },
        ])

    runtime_image = image
    if resources and resources.runtime_image:
        runtime_image = resources.runtime_image

    # Set requests == limits so Karpenter scheduling reflects actual
    # peak usage. Prior values requested half the limit on cpu and
    # memory, which let Kubernetes pack 4 training Jobs onto a node
    # that could only deliver 1 worth of CPU; pods bursted toward
    # limit, the node CPU-throttled, and unrelated co-tenants (warden,
    # entmoot, tempo) failed liveness probes simultaneously. Setting
    # requests = limits forces honest scheduling: Karpenter provisions
    # a real-sized node when a Job queues, instead of cramming it onto
    # an existing one and starving the neighbors.
    default_mem = f"{default_memory_gb}Gi"
    resource_spec = {
        "requests": {"memory": default_mem, "cpu": default_cpu},
        "limits": {"memory": default_mem, "cpu": default_cpu},
    }
    if resources:
        if resources.memory_gb:
            mem = f"{resources.memory_gb}Gi"
            resource_spec["limits"]["memory"] = mem
            resource_spec["requests"]["memory"] = mem
        if resources.cpu:
            cpu = str(resources.cpu)
            resource_spec["limits"]["cpu"] = cpu
            resource_spec["requests"]["cpu"] = cpu
        if resources.gpu:
            resource_spec["limits"]["nvidia.com/gpu"] = str(resources.gpu)

    job_labels = {
        "app.kubernetes.io/managed-by": "fangorn-mlops",
        JOB_WORKSPACE_LABEL: workspace_id,
        "fangorn.dev/job-type": "train",
    }
    if labels:
        job_labels.update(labels)

    wrapped_code = _wrap_training_code(code)

    container_spec: dict[str, Any] = {
        "name": TRAINING_CONTAINER,
        "image": runtime_image,
        "command": ["/app/.venv/bin/python", "-c", wrapped_code],
        "env": env_vars,
        "resources": resource_spec,
    }
    if env_from:
        container_spec["envFrom"] = env_from

    metadata: dict[str, Any] = {
        "name": run_name,
        "namespace": namespace,
        "labels": job_labels,
    }
    if release:
        metadata["annotations"] = {RELEASE_ANNOTATION: release}

    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": metadata,
        "spec": {
            "activeDeadlineSeconds": timeout_seconds,
            "ttlSecondsAfterFinished": 3600,
            "backoffLimit": 0,
            "template": {
                "metadata": {"labels": job_labels},
                "spec": {
                    "serviceAccountName": service_account,
                    "restartPolicy": "Never",
                    "containers": [container_spec],
                },
            },
        },
    }


def parse_job_status(data: dict) -> dict[str, Any]:
    """Parse Job status into a normalized dict."""
    metadata = data.get("metadata", {})
    status = data.get("status", {})
    conditions = status.get("conditions", [])

    job_status = "Pending"
    if status.get("succeeded", 0) > 0:
        job_status = "Succeeded"
    elif status.get("failed", 0) > 0:
        job_status = "Failed"
    elif status.get("active", 0) > 0:
        job_status = "Running"
    else:
        for c in conditions:
            if c.get("type") == "Failed" and c.get("status") == "True":
                job_status = "Failed"
                break
            if c.get("type") == "Complete" and c.get("status") == "True":
                job_status = "Succeeded"
                break

    error = None
    for c in conditions:
        if c.get("type") == "Failed" and c.get("status") == "True":
            error = c.get("message", "Job failed")
            break

    return {
        "job_id": metadata.get("name", ""),
        "status": job_status,
        "started_at": status.get("startTime"),
        "completed_at": status.get("completionTime"),
        "error": error,
    }


def pending_reason(pod: dict) -> str | None:
    """Why a training pod has not started, or None once it has.

    A Job counts a Pending pod as active, so the Job alone cannot tell a pod
    that waits for a node from one that runs. The pod can: an unscheduled one
    carries a ``PodScheduled=False`` condition saying what no node had, and a
    scheduled one that has not started has a waiting container.
    """
    status = pod.get("status") or {}
    if status.get("phase") != "Pending":
        return None
    waiting = [
        c
        for c in status.get("conditions") or []
        if c.get("type") == "PodScheduled" and c.get("status") == "False"
    ]
    waiting += [
        state["waiting"]
        for c in [
            *(status.get("initContainerStatuses") or []),
            *(status.get("containerStatuses") or []),
        ]
        if (state := c.get("state") or {}).get("waiting")
    ]
    for cause in waiting:
        reason, message = cause.get("reason") or "", cause.get("message") or ""
        if reason or message:
            return f"{reason}: {message}" if reason and message else reason or message
    return "waiting to start"


def training_image(pods: list[dict]) -> dict[str, str] | None:
    """The image a training Job's code ran in, as its pod reports it.

    ``image_id`` is the digest the kubelet pulled, which a tag such as
    ``fangorn-python:dev`` does not pin. A pod that succeeded is read first.

    Args:
        pods: The Job's pods.

    Returns:
        ``{"image", "image_id"}`` of the training container, or None when no
        pod reports an image digest.
    """
    for pod in sorted(
        pods, key=lambda p: (p.get("status") or {}).get("phase") != "Succeeded"
    ):
        for container in (pod.get("status") or {}).get("containerStatuses") or []:
            if container.get("name") == TRAINING_CONTAINER and container.get("imageID"):
                return {
                    "image": container.get("image", ""),
                    "image_id": container["imageID"],
                }
    return None


def extract_model_name(data: dict) -> str | None:
    """Extract the workspace-scoped model name from a Job's container env.

    ``build_training_job`` always sets ``FANGORN_MODEL_NAME`` on the Job's
    sole container — this reads it back from a ``get_job`` response so a
    caller with only a ``job_id`` can resolve the model name without a new
    lookup table or log parsing.
    """
    return job_env(data, "FANGORN_MODEL_NAME")


def job_env(data: dict, name: str) -> str | None:
    """A variable ``build_training_job`` set on a Job's container, or None.

    Args:
        data: A ``get_job`` response.
        name: The variable's name.

    Returns:
        Its value, or None when the Job's container does not set it.
    """
    containers = (
        data.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    )
    if not containers:
        return None
    for env in containers[0].get("env", []):
        if env.get("name") == name:
            return env.get("value")
    return None


def extract_from_logs(log_tail: str, key: str) -> str | None:
    """Extract a key=value pair from training output."""
    pattern = rf"^{re.escape(key)}=(.+)$"
    for line in log_tail.splitlines():
        m = re.match(pattern, line.strip())
        if m:
            return m.group(1).strip()
    return None
