"""Tests for the training Job manifest builder — the user-code wrapper, input
location scheme validation, and the absence of completion-callback wiring."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from importlib import metadata

import pytest
from mlflow.tracking.context.registry import resolve_tags

from fangorn.roots.mlops.training.services.job_manifest import (
    HOLDOUT_LOCATION_ENV,
    _wrap_training_code,
    build_training_job,
    extract_model_name,
    job_env,
    job_input_location,
    pending_reason,
    training_image,
)

# Training code that prints the tags MLflow would put on a run it starts, and
# the installed distributions as the Job's interpreter sees them.
_PRINT_RUN_TAGS = (
    "import json\n"
    "from importlib import metadata\n"
    "from mlflow.tracking.context.registry import resolve_tags\n"
    "print(json.dumps({\n"
    "    'tags': resolve_tags(),\n"
    "    'distributions': [[d.name, d.version] for d in metadata.distributions()],\n"
    "}))\n"
)


def _env_map(manifest: dict) -> dict[str, str]:
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e["value"] for e in container["env"]}


def _run_wrapped(code: str, run_context: str) -> subprocess.CompletedProcess:
    """Run training code in the wrapper, as the Job's container does."""
    return subprocess.run(
        [sys.executable, "-c", _wrap_training_code(code)],
        env={**os.environ, "MLFLOW_RUN_CONTEXT": run_context},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _build(**overrides) -> dict:
    kwargs = {
        "code": "print('train')",
        "inputs": {},
        "resources": None,
        "workspace_id": "ws-1",
        "run_name": "train-spiral-abc123",
        "experiment_name": "exp",
        "model_name": "ws-1__spiral",
        "namespace": "fangorn-mlops",
        "image": "fangorn-python:dev",
        "mlflow_tracking_uri": "http://mlflow:5000",
        "timeout_seconds": 1800,
        "aws_region": "us-east-1",
    }
    kwargs.update(overrides)
    return build_training_job(**kwargs)


class TestNoCompletionCallback:
    """A finished Job is discovered by polling GetTrainingJobStatus, so the Job
    must not carry callback wiring — an endpoint to POST to no longer exists."""

    def test_no_callback_env(self):
        env = _env_map(_build())
        for key in ("FANGORN_CALLBACK_URL", "FANGORN_CALLBACK_TOKEN", "FANGORN_JOB_ID"):
            assert key not in env

    def test_wrapper_makes_no_outbound_request(self):
        wrapped = _wrap_training_code("print('ok')")
        assert "urllib" not in wrapped
        assert "FANGORN_CALLBACK_URL" not in wrapped


class TestWrapper:
    def test_wrapped_code_compiles(self):
        # A bad brace-escape here would break every training Job.
        compile(_wrap_training_code("x = 1"), "<wrap>", "exec")

    def test_failure_drives_a_non_zero_exit(self):
        """The non-zero exit is what puts the Job into Failed, which is the only
        signal the polling path has to detect a training failure."""
        wrapped = _wrap_training_code("print('ok')")
        assert "sys.exit(1)" in wrapped


class TestTrainingEnvironment:
    """Every run the training code starts names the environment it ran in."""

    def test_runs_are_tagged_with_it(self):
        result = _run_wrapped(_PRINT_RUN_TAGS, json.dumps({"fangorn.job_id": "j"}))

        assert result.returncode == 0, result.stderr
        printed = json.loads(result.stdout)
        tags = printed["tags"]
        # One "<normalized name>==<version>" line per distribution, sorted.
        packages = sorted({
            re.sub(r"[-_.]+", "-", name).lower() + "==" + version
            for name, version in printed["distributions"]
            if name
        })
        assert f"scikit-learn=={metadata.version('scikit-learn')}" in packages
        assert tags["fangorn.packages_sha256"] == (
            hashlib.sha256("".join(p + "\n" for p in packages).encode()).hexdigest()
        )
        assert tags["fangorn.sklearn_version"] == metadata.version("scikit-learn")
        assert tags["fangorn.python_version"] == platform.python_version()
        assert tags["fangorn.job_id"] == "j"

    def test_a_failure_to_record_it_never_stops_training(self):
        result = _run_wrapped("print('trained')", "not json")

        assert result.returncode == 0, result.stderr
        assert "trained" in result.stdout
        assert "Could not record the training environment" in result.stderr


class TestInputLocationScheme:
    """Defense-in-depth (#584): the manifest is the last hop before an input
    location becomes FANGORN_INPUT_*_LOCATION. A non-s3:// value is unreadable
    by the Job pod, so materializing it would only defer the failure."""

    def test_s3_input_location_produces_env(self):
        manifest = _build(
            inputs={
                "train": {"location": "s3://bucket/ws-1/ds/data/", "table_name": "t"}
            }
        )
        assert _env_map(manifest)["FANGORN_INPUT_TRAIN_LOCATION"] == (
            "s3://bucket/ws-1/ds/data/"
        )

    def test_local_path_input_rejected(self):
        with pytest.raises(ValueError, match="non-s3://"):
            _build(inputs={"train": {"location": "/mnt/weather.parquet"}})

    def test_bare_string_input_rejected(self):
        # A non-dict input value is stringified verbatim into the location;
        # a bare id/local path must not slip through as an env var.
        with pytest.raises(ValueError, match="non-s3://"):
            _build(inputs={"train": "dataset-isolation-seed-9a0f19e8"})


class TestJobInputLocation:
    """Where the Job reads an input from; Train lists the same objects."""

    @pytest.mark.parametrize(
        ("input_value", "location", "fmt"),
        [
            (
                {"location": "s3://b/xylem/iceberg/ws_1/t", "table_format": "iceberg"},
                "s3://b/xylem/iceberg/ws_1/t/data/",
                "parquet",
            ),
            (
                {
                    "location": "s3://b/xylem/ws-1/up/d.parquet",
                    "table_format": "parquet",
                },
                "s3://b/xylem/ws-1/up/d.parquet",
                "parquet",
            ),
            ("s3://b/xylem/ws-1/d/", "s3://b/xylem/ws-1/d/", "parquet"),
        ],
        ids=["iceberg-data-folder", "parquet-object", "bare-location"],
    )
    def test_it_is_what_the_job_is_given(self, input_value, location: str, fmt: str):
        env = _env_map(_build(inputs={"train": input_value}))

        assert job_input_location(input_value) == location
        assert env["FANGORN_INPUT_TRAIN_LOCATION"] == location
        assert env["FANGORN_INPUT_TRAIN_FORMAT"] == fmt


class TestRelease:
    """The deployed commit reaches the Job, its container and its MLflow runs."""

    def test_it_is_on_the_job_and_tags_every_run(self, monkeypatch):
        manifest = _build(release="4260aa8bd")
        env = _env_map(manifest)
        assert manifest["metadata"]["annotations"] == {
            "fangorn.dev/release": "4260aa8bd"
        }
        assert env["FANGORN_RELEASE"] == "4260aa8bd"
        # MLflow turns MLFLOW_RUN_CONTEXT into tags on each run it starts.
        monkeypatch.setenv("MLFLOW_RUN_CONTEXT", env["MLFLOW_RUN_CONTEXT"])
        assert resolve_tags()["fangorn.release"] == "4260aa8bd"

    def test_unset_it_stamps_nothing(self, monkeypatch):
        manifest = _build()
        env = _env_map(manifest)
        assert "annotations" not in manifest["metadata"]
        assert "FANGORN_RELEASE" not in env
        monkeypatch.setenv("MLFLOW_RUN_CONTEXT", env["MLFLOW_RUN_CONTEXT"])
        assert "fangorn.release" not in resolve_tags()


class TestJobRunTag:
    def test_every_run_the_job_starts_names_the_job(self, monkeypatch):
        """How the Job's status finds the model version the Job registered."""
        env = _env_map(_build(run_name="train-spiral-abc123"))
        monkeypatch.setenv("MLFLOW_RUN_CONTEXT", env["MLFLOW_RUN_CONTEXT"])
        assert resolve_tags()["fangorn.job_id"] == "train-spiral-abc123"

    def test_given_run_tags_are_added_but_never_rename_the_job(self, monkeypatch):
        env = _env_map(
            _build(
                run_name="train-spiral-abc123",
                run_tags={"fangorn.dataset.objects": "3", "fangorn.job_id": "other"},
            )
        )
        monkeypatch.setenv("MLFLOW_RUN_CONTEXT", env["MLFLOW_RUN_CONTEXT"])
        tags = resolve_tags()
        assert tags["fangorn.dataset.objects"] == "3"
        assert tags["fangorn.job_id"] == "train-spiral-abc123"


class TestHoldoutLocation:
    def test_the_job_is_told_where_to_write_its_holdout(self):
        location = "s3://b/xylem/ws-1/roots-mlops-training/holdouts/train-spiral-abc123.parquet"
        manifest = _build(holdout_location=location)

        assert _env_map(manifest)[HOLDOUT_LOCATION_ENV] == location
        assert job_env(manifest, HOLDOUT_LOCATION_ENV) == location

    def test_unset_the_job_is_told_nothing(self):
        manifest = _build()

        assert HOLDOUT_LOCATION_ENV not in _env_map(manifest)
        assert job_env(manifest, HOLDOUT_LOCATION_ENV) is None


class TestExtractModelName:
    """extract_model_name reads FANGORN_MODEL_NAME back out of a Job's
    container env — the job_id -> model_name bridge GetTrainingMetrics uses."""

    def test_returns_value_when_env_present(self):
        manifest = _build(model_name="ws-1__spiral")
        assert extract_model_name(manifest) == "ws-1__spiral"

    def test_returns_none_when_env_missing_from_list(self):
        manifest = _build()
        container = manifest["spec"]["template"]["spec"]["containers"][0]
        container["env"] = [
            e for e in container["env"] if e["name"] != "FANGORN_MODEL_NAME"
        ]
        assert extract_model_name(manifest) is None

    def test_returns_none_when_containers_missing(self):
        assert extract_model_name({"spec": {"template": {"spec": {}}}}) is None

    def test_returns_none_when_containers_empty(self):
        manifest = {
            "spec": {"template": {"spec": {"containers": []}}},
        }
        assert extract_model_name(manifest) is None

    def test_returns_none_for_empty_dict(self):
        assert extract_model_name({}) is None


class TestPendingReason:
    """Why a training pod has not started: what a build waiting on it reports."""

    @pytest.mark.parametrize(
        ("status", "reason"),
        [
            (
                {
                    "phase": "Pending",
                    "conditions": [
                        {
                            "type": "PodScheduled",
                            "status": "False",
                            "reason": "Unschedulable",
                            "message": "0/1 nodes are available: 1 Insufficient cpu.",
                        }
                    ],
                },
                "Unschedulable: 0/1 nodes are available: 1 Insufficient cpu.",
            ),
            (
                {
                    "phase": "Pending",
                    "conditions": [{"type": "PodScheduled", "status": "True"}],
                    "containerStatuses": [
                        {
                            "state": {
                                "waiting": {
                                    "reason": "ImagePullBackOff",
                                    "message": 'Back-off pulling image "train:1"',
                                }
                            }
                        }
                    ],
                },
                'ImagePullBackOff: Back-off pulling image "train:1"',
            ),
            (
                {
                    "phase": "Pending",
                    "containerStatuses": [
                        {"state": {"waiting": {"reason": "ContainerCreating"}}}
                    ],
                },
                "ContainerCreating",
            ),
            ({"phase": "Pending"}, "waiting to start"),
            (
                {"phase": "Running", "containerStatuses": [{"state": {"running": {}}}]},
                None,
            ),
        ],
        ids=["unschedulable", "image-pull", "creating", "no-detail", "running"],
    )
    def test_names_what_the_pod_waits_for(self, status: dict, reason: str | None):
        assert pending_reason({"status": status}) == reason


class TestTrainingImage:
    """The image digest a training Job ran, which its image tag does not pin."""

    @staticmethod
    def _pod(phase: str, *containers: dict) -> dict:
        return {"status": {"phase": phase, "containerStatuses": list(containers)}}

    def test_it_is_the_training_containers_digest(self):
        pods = [
            self._pod(
                "Failed",
                {"name": "main", "image": "train:dev", "imageID": "sha256:failed"},
            ),
            self._pod(
                "Succeeded",
                {"name": "sidecar", "image": "proxy:1", "imageID": "sha256:proxy"},
                {"name": "main", "image": "train:dev", "imageID": "sha256:ran"},
            ),
        ]

        assert training_image(pods) == {"image": "train:dev", "image_id": "sha256:ran"}

    @pytest.mark.parametrize(
        "pods",
        [
            [],
            [{"status": {"phase": "Succeeded"}}],
            [
                {
                    "status": {
                        "containerStatuses": [{"name": "main", "image": "train:dev"}]
                    }
                }
            ],
        ],
        ids=["no-pod", "no-statuses", "no-digest"],
    )
    def test_none_without_a_reported_digest(self, pods: list[dict]):
        assert training_image(pods) is None
