"""The entmoot-worker process runs unprivileged.

Cell code is in-process Python that reaches whatever the worker process can, so
the pod is what bounds it: a numeric non-root user, no privilege escalation, no
capabilities and the runtime's default seccomp filter. This reads what the
kernel applied to the running worker, not the manifest. The chart renders none
of this when ``global.hostSourcePath`` is set (local hot reload, which keeps the
image's default user), so the check skips only on that switch.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_worker_runs_unprivileged.py -v
"""

from __future__ import annotations

import json
import os

import pytest
from fixtures._cluster import kubectl_json, run

pytestmark = pytest.mark.component

PLATFORM_NAMESPACE = os.getenv("FANGORN_PLATFORM_NAMESPACE", "fangorn-platform")
RELEASE = "fangorn"
WORKER = "fangorn-entmoot-worker"
SECCOMP_FILTER = "2"
NO_CAPABILITIES = "0000000000000000"


@pytest.fixture(scope="module")
def worker_status() -> dict[str, str]:
    """``/proc/self/status`` of a process started in a running worker container."""
    values = json.loads(
        run(
            "helm",
            "get",
            "values",
            RELEASE,
            "-n",
            PLATFORM_NAMESPACE,
            "--all",
            "-o",
            "json",
        )
    )
    if values["global"].get("hostSourcePath"):
        pytest.skip("local hot reload runs the worker with the image's default user")
    deployment = kubectl_json("get", "deployment", WORKER, "-n", PLATFORM_NAMESPACE)
    pod_spec = deployment["spec"]["template"]["spec"]
    selector = ",".join(
        f"{key}={value}"
        for key, value in deployment["spec"]["selector"]["matchLabels"].items()
    )
    pods = kubectl_json(
        "get",
        "pods",
        "-n",
        PLATFORM_NAMESPACE,
        "-l",
        selector,
        "--field-selector=status.phase=Running",
    )["items"]
    assert pods, f"no running {WORKER} pod"
    status = run(
        "kubectl",
        "exec",
        "-n",
        PLATFORM_NAMESPACE,
        pods[0]["metadata"]["name"],
        "-c",
        pod_spec["containers"][0]["name"],
        "--",
        "cat",
        "/proc/self/status",
    )
    return dict(
        (key, value.strip())
        for key, _, value in (line.partition(":") for line in status.splitlines())
    )


class TestTheWorkerRunsUnprivileged:
    def test_it_runs_as_a_non_root_user(self, worker_status: dict[str, str]) -> None:
        assert "0" not in worker_status["Uid"].split()

    def test_it_cannot_gain_privileges(self, worker_status: dict[str, str]) -> None:
        assert worker_status["NoNewPrivs"] == "1"

    def test_it_holds_no_capabilities(self, worker_status: dict[str, str]) -> None:
        assert (worker_status["CapEff"], worker_status["CapBnd"]) == (
            NO_CAPABILITIES,
            NO_CAPABILITIES,
        )

    def test_its_syscalls_are_filtered(self, worker_status: dict[str, str]) -> None:
        assert worker_status["Seccomp"] == SECCOMP_FILTER
