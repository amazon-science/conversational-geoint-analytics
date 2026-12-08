"""valkey-operator wiring outside the chart: version pins, manifests, Makefile.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_valkey_operator_wiring.py

The local Valkey is a valkey-operator ValkeyCluster (AWS stays on ElastiCache
Serverless). Its versions are pinned in operator-versions.env for Renovate and
listed in both manifests, `make dev-infra` (helm-deploy-data.sh) must not
return before the
ValkeyCluster is Ready. The Makefile checks read `make -n`, the recipe make
would actually run. `make clean-all`'s teardown (teardown-local.sh) is covered
in test_teardown_local.py.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_INFRA = _REPO / "packages" / "infrastructure"
_PINS = _INFRA / "operator-versions.env"
_DEPLOY_DATA = _INFRA / "scripts" / "helm-deploy-data.sh"

_RENOVATE = {
    "VALKEY_OPERATOR_VERSION": (
        "# renovate: datasource=helm depName=valkey-operator "
        "registryUrl=https://valkey.io/valkey-helm"
    ),
    "VALKEY_OPERATOR_IMAGE_VERSION": (
        "# renovate: datasource=docker depName=valkey-io/valkey-operator "
        "registryUrl=https://ghcr.io extractVersion=^v(?<version>.+)$"
    ),
    "VALKEY_VERSION": (
        "# renovate: datasource=docker depName=valkey/valkey "
        "registryUrl=https://docker.io versioning=docker"
    ),
}


def _pin(var: str) -> str:
    match = re.search(rf"^{var}=(\S+)$", _PINS.read_text(), re.M)
    assert match, f"{var} is not pinned in operator-versions.env"
    return match.group(1)


def _rows(name: str) -> list[list[str]]:
    lines = (_INFRA / name).read_text().splitlines()
    return [
        line.split("|") for line in lines if line.strip() and not line.startswith("#")
    ]


def _dry_run(target: str) -> list[str]:
    result = subprocess.run(  # nosec B603 B607
        ["make", "--no-print-directory", "-n", target],
        capture_output=True,
        text=True,
        cwd=str(_REPO),
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def _index(lines: list[str], pattern: str) -> int:
    for i, line in enumerate(lines):
        if re.search(pattern, line):
            return i
    raise AssertionError(f"no recipe line matches {pattern!r}")


@pytest.fixture(scope="module")
def dev_infra() -> list[str]:
    return _dry_run("dev-infra")


class TestPins:
    @pytest.mark.parametrize("var", sorted(_RENOVATE))
    def test_each_pin_carries_its_renovate_comment(self, var):
        lines = _PINS.read_text().splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith(f"{var}="))
        assert lines[at - 1] == _RENOVATE[var]

    def test_the_server_image_is_full_semver(self):
        """The operator gates config on the version it parses from the tag."""
        assert re.fullmatch(r"\d+\.\d+\.\d+(-alpine)?", _pin("VALKEY_VERSION"))

    def test_the_image_and_chart_are_the_same_release(self):
        assert _pin("VALKEY_OPERATOR_IMAGE_VERSION") == (
            "v" + _pin("VALKEY_OPERATOR_VERSION")
        )


class TestManifests:
    def test_the_chart_is_listed(self):
        rows = {r[0]: r for r in _rows("operator-charts.manifest")}
        assert rows["valkey-operator"] == [
            "valkey-operator",
            "https",
            "https://valkey.io/valkey-helm",
            "${VALKEY_OPERATOR_VERSION}",
        ]

    def test_the_operator_and_server_images_are_listed(self):
        rows = {r[0]: r for r in _rows("operator-images.manifest")}
        assert rows["valkey-operator"][1:] == [
            "ghcr.io/valkey-io/valkey-operator",
            "${VALKEY_OPERATOR_IMAGE_VERSION}",
            "valkey-io/valkey-operator",
        ]
        assert rows["valkey"][1:] == [
            "docker.io/valkey/valkey",
            "${VALKEY_VERSION}",
            "valkey/valkey",
        ]

    def test_no_exporter_image_is_needed(self):
        """The ValkeyCluster disables the redis_exporter sidecar."""
        assert not [r for r in _rows("operator-images.manifest") if "exporter" in r[1]]


class TestDevInfra:
    """`make dev-infra` runs helm-deploy-data.sh (driven end to end in
    test_helm_deploy_data.py); the script carries the pin and the wait."""

    def test_the_image_comes_from_the_pin(self):
        assert "valkey.image=docker.io/valkey/valkey:${VALKEY_VERSION" in (
            _DEPLOY_DATA.read_text()
        )

    def test_it_waits_for_the_valkey_cluster_after_the_release(self):
        lines = _DEPLOY_DATA.read_text().splitlines()
        helm = _index(lines, r"helm upgrade --install fangorn-data ")
        wait = _index(
            lines,
            r'kubectl wait --for=condition=Ready "valkeycluster/\$\{VALKEY_CLUSTER\}"',
        )
        assert wait > helm

    def test_dev_runs_it(self, dev_infra):
        assert "helm-deploy-data.sh" in "\n".join(dev_infra)
        assert any(
            line.startswith("dev:") and " dev-infra " in line
            for line in (_REPO / "Makefile").read_text().splitlines()
        )


class TestDocs:
    def test_agents_md_does_not_deny_the_aws_mirror(self):
        # ecr-stack.ts makes a repo for every manifest row and the mirror
        # scripts' `all` mirrors every row, valkey-operator's included.
        text = (_INFRA / "AGENTS.md").read_text()
        assert "nothing mirrors it to" not in " ".join(text.split())

    @pytest.mark.parametrize(
        "operator",
        [
            "Envoy",
            "cert-manager",
            "KServe",
            "Flink",
            "Spark",
            "CloudNativePG",
            "Keycloak",
            "Valkey",
            "OpenTelemetry",
            "Grafana",
            "Fluent",
        ],
    )
    def test_the_make_help_header_names_each_local_operator(self, operator):
        makefile = (_REPO / "Makefile").read_text()
        header = re.search(r"^## section: Infrastructure \((.*)\)$", makefile, re.M)
        assert header, "no Infrastructure section header in the Makefile"
        assert operator in header.group(1)
