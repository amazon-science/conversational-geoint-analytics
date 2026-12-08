"""The operator install, the bundle, the mirror and the chart agree on what runs.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

A cluster's `features` can sit in components.yaml, its global.yaml or its
values.yaml, and helm takes them in that order. install-operators.sh, bundle.sh
and the chart render must give the same answer for each placement, or a bundle
ships without the operator a deploy installs, or the operators skip a controller
the chart's pods need. On EKS, deploy-aws.sh's mirror phase must check exactly
the operator images install-operators.sh installs, Flink's and Spark's included.
Each case builds a copy of packages/infrastructure with a cluster `acme` and
asks each reader, with stub cluster, registry and AWS tools.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.scripts.tests._install_operators_harness import (
    INFRA,
    installs,
    run_install_operators,
)

_EKS = {
    "MODE": "aws",
    "TARGET": "acme",
    "CLUSTER_SPEC": "acme",
    "AWS_DEFAULT_REGION": "us-west-2",
    "AWS_ACCOUNT": "111122223333",
    "FANGORN_SKIP_CONFIG": "true",
}
_OPERATOR_IMAGES = {
    "mlops": ("kserve", "kserve/kserve-controller"),
    "flink": ("flink-kubernetes-operator", "apache/flink-kubernetes-operator"),
    "spark": ("spark-operator", "kubeflow/spark-operator/controller"),
}

_REQUIRED = {
    "global": {"imageRegistry": "registry.example.com/fangorn-acme"},
    "database": {"host": "db", "superuserSecretName": "db"},
    "objectStorage": {"bucket": "bucket"},
    "externalAuth": {
        "provider": "keycloak",
        "keycloak": {"url": "http://kc", "realm": "fangorn"},
    },
    "valkey": {"mode": "off", "url": "redis://valkey:6379"},
}
_ON = "features:\n  mlops: {enabled: true}\n"
_OFF = "features:\n  mlops: {enabled: false}\n"


def _infra(tmp_path: Path, global_yaml: str | None, values_yaml: str) -> Path:
    infra = tmp_path / "repo" / "packages" / "infrastructure"
    for name in ("scripts", "config", "helm/fangorn"):
        shutil.copytree(
            INFRA / name, infra / name, ignore=shutil.ignore_patterns("tests")
        )
    for name in (
        "operator-versions.env",
        "operator-images.manifest",
        "operator-charts.manifest",
        # The fork's Keycloak Operator files, which _manifest-lib.sh loads too.
        "operator-files.manifest",
        "first-party-images.env",
    ):
        shutil.copy(INFRA / name, infra / name)
    cluster = infra / "clusters" / "acme"
    cluster.mkdir(parents=True)
    if global_yaml is not None:
        (cluster / "global.yaml").write_text(global_yaml)
    (cluster / "values.yaml").write_text(values_yaml)
    return infra


def _operators(tmp_path: Path, infra: Path) -> bool:
    result, calls = run_install_operators(
        tmp_path,
        env={"MODE": "local", "CLUSTER_SPEC": "acme", "FANGORN_SKIP_CONFIG": "true"},
        script=infra / "scripts" / "install-operators.sh",
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr
    return "kserve" in installs(calls)


def _bundle(tmp_path: Path, infra: Path) -> bool:
    bindir = tmp_path / "bundle-bin"
    bindir.mkdir()
    calls = tmp_path / "bundle-calls.txt"
    calls.write_text("")
    for tool in ("helm", "skopeo", "curl", "docker"):
        (bindir / tool).write_text(
            '#!/usr/bin/env bash\necho "$(basename "$0") $*" >> "$CALLS"\n'
        )
        (bindir / tool).chmod(0o755)
    result = subprocess.run(  # nosec B603 B607
        [str(infra / "scripts" / "bundle.sh"), "operators", "--env", "acme"]
        + ["--output-dir", str(tmp_path / "dist")],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(tmp_path),
            "VERSION_OVERRIDE": "1.2.3",
            "CALLS": str(calls),
        },
        timeout=300,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr
    return "/images/kserve-controller:" in calls.read_text()


def _chart(tmp_path: Path, infra: Path) -> bool:
    """The chart, with the files the deploy scripts layer for acme."""
    listed = subprocess.run(  # nosec B603 B607
        [
            "bash",
            "-c",
            f'source "{infra}/scripts/_features-lib.sh"; '
            f'cluster_values_files "{infra}" acme',
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    required = tmp_path / "required.yaml"
    required.write_text(yaml.safe_dump(_REQUIRED))
    out = subprocess.run(  # nosec B603 B607
        ["helm", "template", "fangorn", str(infra / "helm" / "fangorn")]
        + ["-n", "fangorn-platform", "-f", str(required)]
        + [a for f in listed for a in ("-f", f)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return any(
        d.get("kind") == "Deployment"
        and d["metadata"]["name"] == "fangorn-roots-mlops-training"
        for d in yaml.safe_load_all(out)
        if d
    )


@pytest.mark.parametrize(
    ("global_yaml", "values_yaml", "mlops"),
    [
        (None, "{}\n", False),
        (_ON, "{}\n", True),
        (_ON, _OFF, False),
        (_OFF, _ON, True),
    ],
    ids=["components-only", "global-on", "values-wins-off", "values-wins-on"],
)
def test_the_three_agree(
    tmp_path: Path, global_yaml: str | None, values_yaml: str, mlops: bool
):
    infra = _infra(tmp_path, global_yaml, values_yaml)
    assert {
        "operators": _operators(tmp_path, infra),
        "bundle": _bundle(tmp_path, infra),
        "chart": _chart(tmp_path, infra),
    } == {"operators": mlops, "bundle": mlops, "chart": mlops}


def _eks_answers(tmp_path: Path, infra: Path) -> dict[str, dict[str, bool]]:
    """Which subsystems' operators install-operators.sh installs on EKS, and which
    of their images the mirror phase checks in ECR, from the same files."""
    result, calls = run_install_operators(
        tmp_path / "operators",
        env=_EKS,
        script=infra / "scripts" / "install-operators.sh",
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr
    installed = installs(calls)
    result, calls = run_install_operators(
        tmp_path / "mirror",
        "--only",
        "mirror",
        env=_EKS,
        script=infra / "scripts" / "deploy-aws.sh",
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr
    described = {
        c.split("--repository-name fangorn-acme/")[1].split()[0]
        for c in calls
        if c.startswith("aws ecr describe-images")
    }
    return {
        "operators": {
            k: release in installed for k, (release, _) in _OPERATOR_IMAGES.items()
        },
        "mirror": {k: repo in described for k, (_, repo) in _OPERATOR_IMAGES.items()},
    }


_STREAMING = "features:\n  mlops: {enabled: true}\n  streaming: {enabled: true}\n"


@pytest.mark.parametrize(
    ("values_yaml", "expected"),
    [
        ("{}\n", {"mlops": False, "flink": False, "spark": False}),
        (_STREAMING, {"mlops": True, "flink": True, "spark": True}),
        (
            _STREAMING + "flinkStreaming:\n  enabled: false\n",
            {"mlops": True, "flink": False, "spark": True},
        ),
        (
            _STREAMING + "sparkCompaction:\n  enabled: false\n",
            {"mlops": True, "flink": True, "spark": False},
        ),
    ],
    ids=["lite", "full", "no-flink", "no-spark"],
)
def test_the_mirror_checks_what_the_eks_install_installs(
    tmp_path: Path, values_yaml: str, expected: dict[str, bool]
):
    """EKS's values template turns flinkStreaming and sparkCompaction on; a
    cluster's values.yaml can turn either off again."""
    infra = _infra(tmp_path, None, values_yaml)
    (tmp_path / "operators").mkdir()
    (tmp_path / "mirror").mkdir()
    assert _eks_answers(tmp_path, infra) == {"operators": expected, "mirror": expected}
