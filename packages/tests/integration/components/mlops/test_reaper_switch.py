"""The MLOps reapers run together, under one switch.

``mlops.reaper.enabled`` turns on or off both the reaper CronJob (stale training
Jobs and orphan pods) and roots-mlops-capabilities' endpoint reaper (InferenceServices
no capability uses). This reads both from the cluster: they must agree, and when
the CronJob is there, its sweep runs to completion against the deployed release.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/mlops/test_reaper_switch.py -v
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator

import pytest
from fixtures._cluster import kubectl_json, run

pytestmark = [
    pytest.mark.component,
    pytest.mark.usefixtures("require_roots_mlops_capabilities"),
]

PLATFORM_NAMESPACE = os.getenv("FANGORN_PLATFORM_NAMESPACE", "fangorn-platform")
MLOPS_NAMESPACE = os.getenv("FANGORN_MLOPS_NAMESPACE", "fangorn-mlops")
CAPABILITIES = "fangorn-roots-mlops-capabilities"
REAPER_SELECTOR = "app.kubernetes.io/component=mlops-reaper"
ENDPOINT_REAPER_SWITCH = "ROOTS_CAPABILITIES_REAPER_ENABLED"
SWEEP_TIMEOUT = "240s"


def _reaper_cronjobs() -> list[dict]:
    return kubectl_json(
        "get", "cronjobs", "-n", MLOPS_NAMESPACE, "-l", REAPER_SELECTOR
    )["items"]


@pytest.fixture
def sweep() -> Iterator[str]:
    """A one-off Job from the reaper CronJob's template, deleted afterwards.

    It is created from the template rather than with ``--from=cronjob``, which
    makes the CronJob its owner, so the CronJob's history limit could prune it
    before the test reads its logs.
    """
    cronjobs = _reaper_cronjobs()
    if not cronjobs:
        pytest.skip("the reaper is switched off in this release")
    name = f"reaper-check-{uuid.uuid4().hex[:8]}"
    template = cronjobs[0]["spec"]["jobTemplate"]
    job = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": name,
            "namespace": MLOPS_NAMESPACE,
            "labels": template.get("metadata", {}).get("labels", {}),
        },
        "spec": template["spec"],
    }
    run("kubectl", "create", "-f", "-", stdin=json.dumps(job))
    yield name
    run(
        "kubectl",
        "delete",
        "job",
        name,
        "-n",
        MLOPS_NAMESPACE,
        "--ignore-not-found",
        "--wait=false",
    )


class TestTheReapersRunTogether:
    def test_the_cronjob_and_the_endpoint_reaper_agree(self) -> None:
        deployment = kubectl_json(
            "get", "deployment", CAPABILITIES, "-n", PLATFORM_NAMESPACE
        )
        env = {
            variable["name"]: variable.get("value")
            for variable in deployment["spec"]["template"]["spec"]["containers"][0][
                "env"
            ]
        }

        assert bool(_reaper_cronjobs()) == (env[ENDPOINT_REAPER_SWITCH] == "true")

    def test_a_sweep_runs_to_completion(self, sweep: str) -> None:
        run(
            "kubectl",
            "wait",
            "-n",
            MLOPS_NAMESPACE,
            "--for=condition=complete",
            f"job/{sweep}",
            f"--timeout={SWEEP_TIMEOUT}",
            timeout=300,
        )

        assert "Reaper complete" in run(
            "kubectl", "logs", "-n", MLOPS_NAMESPACE, f"job/{sweep}"
        )
