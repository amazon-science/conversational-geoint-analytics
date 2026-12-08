"""Grafana Operator wiring outside the chart: pins, manifests, deploy, teardown.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_grafana_operator_wiring.py

Grafana is helm/observability's Grafana CR `grafana` (plus GrafanaDatasource CRs),
which the Grafana Operator turns into grafana-deployment and grafana-service. For
that to hold everywhere:

- the chart and image versions are pinned for Renovate, and the pin, the two
  manifests (what is mirrored to ECR and bundled air-gapped) and chart_url (what
  install-operators.sh pulls) name the same artifact;
- helm-deploy-observability.sh does not return before the operator's Grafana is
  rolled out;
- teardown removes the CRs while the operator runs, then the operator, then its
  CRDs (the chart keeps them with helm.sh/resource-policy: keep). helm-destroy.sh is checked here;
  `make clean-all` (teardown-local.sh) in test_teardown_local.py.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl
from packages.infrastructure.scripts.tests._operator_scheme import chart_url

_REPO = Path(__file__).resolve().parents[4]
_INFRA = _REPO / "packages" / "infrastructure"
_SCRIPTS = _INFRA / "scripts"
_PINS = _INFRA / "operator-versions.env"
_INSTALL = _SCRIPTS / "install-operators.sh"
_DEPLOY = _SCRIPTS / "helm-deploy-observability.sh"

_RENOVATE = {
    "GRAFANA_OPERATOR_VERSION": (
        "# renovate: datasource=docker depName=grafana/helm-charts/grafana-operator "
        "registryUrl=https://ghcr.io"
    ),
    "GRAFANA_OPERATOR_IMAGE_VERSION": (
        "# renovate: datasource=docker depName=grafana/grafana-operator "
        "registryUrl=https://ghcr.io extractVersion=^v(?<version>.+)$"
    ),
}


def _pin(var: str) -> str:
    match = re.search(rf"^{var}=(\S+)$", _PINS.read_text(), re.M)
    assert match, f"{var} is not pinned in operator-versions.env"
    return match.group(1)


def _rows(name: str) -> dict[str, list[str]]:
    lines = (_INFRA / name).read_text().splitlines()
    rows = [
        line.split("|") for line in lines if line.strip() and not line.startswith("#")
    ]
    return {row[0]: row for row in rows}


def _chart_url(mode: str) -> str:
    return chart_url(mode, "grafana-operator")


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
    raise AssertionError(f"no line matches {pattern!r}")


class TestPins:
    @pytest.mark.parametrize("var", sorted(_RENOVATE))
    def test_each_pin_carries_its_renovate_comment(self, var):
        lines = _PINS.read_text().splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith(f"{var}="))
        assert lines[at - 1] == _RENOVATE[var]

    def test_the_chart_version_is_literal_semver(self):
        assert re.fullmatch(r"\d+\.\d+\.\d+", _pin("GRAFANA_OPERATOR_VERSION"))

    def test_the_image_is_the_charts_app_version(self):
        """The chart's appVersion is `v<chart version>`; the image runs it.

        A literal, not `v${GRAFANA_OPERATOR_VERSION}`, so Renovate tracks it.
        """
        image = _pin("GRAFANA_OPERATOR_IMAGE_VERSION")
        assert "$" not in image
        assert image == f"v{_pin('GRAFANA_OPERATOR_VERSION')}"


class TestPinManifestsAndChartUrlAgree:
    def test_the_chart_row_is_the_local_chart_url_at_the_pin(self):
        row = _rows("operator-charts.manifest")["grafana-operator"]
        assert row == [
            "grafana-operator",
            "oci",
            _chart_url("local"),
            "${GRAFANA_OPERATOR_VERSION}",
        ]

    def test_aws_pulls_the_chart_mirror_charts_pushes(self):
        """mirror-charts.sh pushes a chart row to ${ECR_HELM}/<name>."""
        assert _chart_url("aws") == "oci://ecr.example/fangorn-x-helm/grafana-operator"

    def test_the_install_uses_the_chart_pin(self):
        text = _INSTALL.read_text()
        assert (
            "install_operator grafana-operator fangorn-infrastructure "
            '"$(chart_url grafana-operator "$GRAFANA_OPERATOR_VERSION")" '
            '"$GRAFANA_OPERATOR_VERSION"'
        ) in text

    def test_the_image_row_is_the_repo_the_install_redirects_to(self):
        row = _rows("operator-images.manifest")["grafana-operator"]
        assert row[1:3] == [
            "ghcr.io/grafana/grafana-operator",
            "${GRAFANA_OPERATOR_IMAGE_VERSION}",
        ]
        text = _INSTALL.read_text()
        # The chart joins <registry>/<repository>: the image prefix (the
        # environment's ECR on EKS, the values' registry elsewhere), then the
        # row's mirror path.
        assert f"--set image.repository={row[3]}\n" in text
        assert '--set "image.registry=${IMAGE_PREFIX}"' in text
        assert '--set "image.tag=${GRAFANA_OPERATOR_IMAGE_VERSION}"' in text

    def test_the_grafana_image_the_cr_names_is_mirrored(self):
        """helm-deploy-observability.sh points the CR's image at this repo."""
        row = _rows("operator-images.manifest")["grafana"]
        assert row[2] == "${GRAFANA_IMAGE_VERSION}"
        text = _DEPLOY.read_text()
        # The AWS deploy puts every image at its upstream path under the mirror
        # (global.imageRegistry), so the chart's own repository is the mirror path.
        assert (
            '--set "global.imageRegistry=$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")"'
            in text
        )
        values = yaml.safe_load((_INFRA / "helm/observability/values.yaml").read_text())
        assert values["grafana"]["image"]["repository"] == row[3]
        assert '"grafana.image.tag=${GRAFANA_IMAGE_VERSION}"' in text


class TestAwsTeardown:
    def test_helm_destroy_removes_the_operator_after_the_release(self):
        text = (_SCRIPTS / "helm-destroy.sh").read_text()
        release = text.index("hu fangorn-observability -n fangorn-observability")
        operator = text.index("hu grafana-operator -n fangorn-infrastructure")
        assert release < operator

    @pytest.mark.parametrize("script", ["helm-destroy.sh", "cleanup-orphan-crds.sh"])
    def test_the_crd_group_is_swept(self, script):
        text = (_SCRIPTS / script).read_text()
        groups = text[text.index("CRD_GROUPS=(") :]
        groups = groups[: groups.index(")")]
        assert "    grafana.integreatly.org\n" in groups

    def test_orphan_sweep_refuses_while_the_operator_is_installed(self):
        text = (_SCRIPTS / "cleanup-orphan-crds.sh").read_text()
        live = re.search(r"grep -E '\^\(([^)]*)\)'", text)
        assert live, "no live-release guard in cleanup-orphan-crds.sh"
        assert "grafana-operator" in live.group(1).split("|")


# kubectl calls the deploy makes beyond the k3s guard: logged to ORDER_LOG with
# helm's so their order is visible. ROLLOUT_FAIL / WAIT_FAIL name what a failing
# `kubectl rollout` / `kubectl wait` call is about.
_KUBECTL_FALLTHROUGH = r"""
echo "kubectl $*" >> "$ORDER_LOG"
if [[ "$1" == get && "$*" == *ownerReferences* ]]; then
    exit 1
fi
if [[ "$1" == rollout && -n "${ROLLOUT_FAIL:-}" && "$*" == *"$ROLLOUT_FAIL"* ]]; then
    exit 1
fi
if [[ "$1" == wait && -n "${WAIT_FAIL:-}" && "$*" == *"$WAIT_FAIL"* ]]; then
    exit 1
fi
exit 0
"""

_HELM_STUB = """#!/usr/bin/env bash
echo "helm $1" >> "$ORDER_LOG"
exit 0
"""


class TestDeployWaitsForTheOperatorsGrafana:
    def _run(self, tmp_path: Path, **env: str) -> tuple[int, list[str], str]:
        bindir = tmp_path / "bin"
        bindir.mkdir()
        install_fake_kubectl(bindir, _KUBECTL_FALLTHROUGH)
        (bindir / "helm").write_text(_HELM_STUB)
        (bindir / "helm").chmod(0o755)
        order = tmp_path / "order.log"
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(_DEPLOY)],
            capture_output=True,
            text=True,
            cwd=str(_INFRA),
            env={
                "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                "HOME": str(Path.home()),
                "MODE": "local",
                "ORDER_LOG": str(order),
                **env,
            },
            timeout=60,
        )
        lines = order.read_text().splitlines() if order.exists() else []
        return result.returncode, lines, result.stdout + result.stderr

    def test_it_waits_for_grafana_after_helm(self, tmp_path):
        rc, lines, out = self._run(tmp_path)
        assert rc == 0, out
        helm = lines.index("helm upgrade")
        create = lines.index(
            "kubectl wait --for=create deployment/grafana-deployment "
            "-n fangorn-observability --timeout=180s"
        )
        rollout = lines.index(
            "kubectl rollout status deployment/grafana-deployment "
            "-n fangorn-observability --timeout=300s"
        )
        synced = lines.index(
            "kubectl wait --for=condition=DatasourceSynchronized grafanadatasource "
            "--all -n fangorn-observability --timeout=180s"
        )
        assert helm < create < rollout < synced

    def test_a_grafana_that_never_rolls_out_fails_the_deploy(self, tmp_path):
        rc, _lines, out = self._run(tmp_path, ROLLOUT_FAIL="grafana-deployment")
        assert rc != 0
        assert "did not roll out grafana-deployment" in out

    def test_unsynchronized_datasources_fail_the_deploy(self, tmp_path):
        rc, _lines, out = self._run(tmp_path, WAIT_FAIL="DatasourceSynchronized")
        assert rc != 0
        assert "with its datasources" in out

    def test_the_old_chart_grafana_needs_no_hand_over(self):
        """Its names differ from the operator's, so Helm just deletes them."""
        text = _DEPLOY.read_text()
        assert "delete deployment/grafana " not in text
        assert "service/grafana " not in text
