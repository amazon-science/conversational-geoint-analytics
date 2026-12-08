"""A cluster sizes Xylem by ``xylem.workers`` and keeps the chart's uvicorn flags.

Helm replaces a list wholesale, so an overlay that copied ``xylem.args`` to
change the worker count froze every other flag at the values it copied and lost
the ones added since, the graceful-shutdown timeout among them. The worker count
is a scalar the chart appends instead, and its only source: a render whose args
pass ``--workers`` fails and names ``xylem.workers``.
"""

from __future__ import annotations

import subprocess

import pytest
import yaml
from helm_test_helpers import (
    CHART_PATH,
    find_manifest,
    helm_template_cluster,
    helm_template_with_values,
)

_BASE_ARGS = yaml.safe_load((CHART_PATH / "values.yaml").read_text())["xylem"]["args"]


def _xylem_args(manifests: list[dict]) -> list[str]:
    deployment = find_manifest(manifests, "Deployment", "-xylem")
    assert deployment is not None
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    return container["args"]


def _flag(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def _worker_flags(args: list[str]) -> list[str]:
    return [arg for arg in args if arg.split("=")[0] == "--workers"]


class TestAClusterSizesXylemByWorkers:
    @pytest.mark.parametrize("cluster", ["integ", "template"])
    def test_the_cluster_count_runs_with_the_base_flags(self, cluster: str) -> None:
        args = _xylem_args(helm_template_cluster(cluster))

        assert _worker_flags(args) == ["--workers"]
        assert _flag(args, "--workers") == "2"
        assert _flag(args, "--timeout-graceful-shutdown") == _flag(
            _BASE_ARGS, "--timeout-graceful-shutdown"
        )

    def test_the_chart_default_is_one_worker(self) -> None:
        args = _xylem_args(helm_template_with_values({}))

        assert _worker_flags(args) == ["--workers"]
        assert _flag(args, "--workers") == "1"


class TestArgsThatPassWorkersFailTheRender:
    @pytest.mark.parametrize(
        "passed", [["--workers", "4"], ["--workers=4"]], ids=["separate", "joined"]
    )
    def test_the_error_names_xylem_workers(self, passed: list[str]) -> None:
        values = {"xylem": {"args": [*_BASE_ARGS, *passed]}}

        with pytest.raises(subprocess.CalledProcessError) as failed:
            helm_template_with_values(values)

        assert (
            "xylem: args must not set --workers, the chart sets it from xylem.workers"
            in failed.value.stderr
        )
