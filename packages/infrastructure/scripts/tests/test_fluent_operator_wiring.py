"""Fluent Operator wiring outside the chart: pins, manifests, deploy, teardown.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_fluent_operator_wiring.py

Fluent Bit is helm/observability's FluentBit CR and its Cluster* pipeline CRs,
which the Fluent Operator runs as the fangorn-fluent-bit DaemonSet. For that
to hold everywhere:

- the chart, operator and Fluent Bit images are pinned for Renovate, and the
  pins, the two manifests (what is mirrored to ECR and bundled air-gapped) and
  chart_url (what install-operators.sh pulls) name the same artifacts; the
  aws-for-fluent-bit image is neither pinned, mirrored nor deployed;
- helm-deploy-observability.sh sets the CR's image in both modes, reads the
  local node's container runtime, and does not return before the DaemonSet is
  rolled out;
- teardown removes the CRs while the operator runs, then the operator, then
  both CRD groups (its chart installs them from crds/, which no uninstall
  removes). helm-destroy.sh is checked here;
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


def _pin(var: str) -> str:
    match = re.search(rf"^{var}=(\S+)$", _PINS.read_text(), re.M)
    assert match, f"{var} is not pinned in operator-versions.env"
    return match.group(1)


_RENOVATE = {
    "FLUENT_OPERATOR_VERSION": (
        "# renovate: datasource=helm depName=fluent-operator "
        "registryUrl=https://fluent.github.io/helm-charts"
    ),
    # The chart's appVersion and default fluentbit.image.tag, read from the
    # chart by sync-derived-versions.py.
    "FLUENT_OPERATOR_IMAGE_VERSION": (
        "# derived by sync-derived-versions.py from chart fluent-operator "
        f"{_pin('FLUENT_OPERATOR_VERSION')} appVersion: "
        f"{_pin('FLUENT_OPERATOR_IMAGE_VERSION')}"
    ),
    "FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION": (
        "# derived by sync-derived-versions.py from chart fluent-operator "
        f"{_pin('FLUENT_OPERATOR_VERSION')} fluentbit.image.tag: "
        f"{_pin('FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION')}"
    ),
}


def _rows(name: str) -> dict[str, list[str]]:
    lines = (_INFRA / name).read_text().splitlines()
    rows = [
        line.split("|") for line in lines if line.strip() and not line.startswith("#")
    ]
    return {row[0]: row for row in rows}


def _chart_url(mode: str) -> str:
    return chart_url(mode, "fluent-operator")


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

    @pytest.mark.parametrize("var", sorted(_RENOVATE))
    def test_each_pin_is_a_literal_semver(self, var):
        assert re.fullmatch(r"\d+\.\d+\.\d+", _pin(var))

    def test_the_hand_written_daemonsets_image_is_gone(self):
        """Nothing pins, mirrors, deploys or syncs aws-for-fluent-bit any more."""
        for path in (
            _PINS,
            _INFRA / "operator-images.manifest",
            _INFRA / "helm" / "observability" / "values.yaml",
            _DEPLOY,
            _SCRIPTS / "sync-derived-versions.py",
        ):
            text = path.read_text()
            assert "aws-for-fluent-bit" not in text, path
            assert not re.search(r"\bFLUENT_BIT_IMAGE_VERSION\b", text), path


class TestPinManifestsAndChartUrlAgree:
    def test_the_chart_row_is_the_local_chart_url_at_the_pin(self):
        row = _rows("operator-charts.manifest")["fluent-operator"]
        assert row == [
            "fluent-operator",
            "https",
            _chart_url("local"),
            "${FLUENT_OPERATOR_VERSION}",
        ]

    def test_aws_pulls_the_chart_mirror_charts_pushes(self):
        """mirror-charts.sh pushes a chart row to ${ECR_HELM}/<name>."""
        assert _chart_url("aws") == "oci://ecr.example/fangorn-x-helm/fluent-operator"

    def test_the_install_uses_the_chart_pin(self):
        text = _INSTALL.read_text()
        assert (
            "install_operator_with_crds fluent-operator fangorn-infrastructure "
            '"$FLUENT_OPERATOR_VERSION"'
        ) in text

    def test_the_operator_image_row_is_the_repo_the_install_redirects_to(self):
        row = _rows("operator-images.manifest")["fluent-operator"]
        assert row[1:3] == [
            "ghcr.io/fluent/fluent-operator/fluent-operator",
            "${FLUENT_OPERATOR_IMAGE_VERSION}",
        ]
        text = _INSTALL.read_text()
        # The chart joins <registry>/<repository>: the image prefix (the
        # environment's ECR on EKS, the values' registry elsewhere), then the
        # row's mirror path.
        assert f"--set operator.image.repository={row[3]}\n" in text
        assert '--set "operator.image.registry=${IMAGE_PREFIX}"' in text
        assert '--set "operator.image.tag=${FLUENT_OPERATOR_IMAGE_VERSION}"' in text

    def test_the_fluent_bit_image_the_cr_names_is_mirrored(self):
        """helm-deploy-observability.sh points the CR's image at this repo."""
        row = _rows("operator-images.manifest")["fluent-bit"]
        assert row[1:3] == [
            "ghcr.io/fluent/fluent-operator/fluent-bit",
            "${FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION}",
        ]
        text = _DEPLOY.read_text()
        # The AWS deploy puts every image at its upstream path under the mirror
        # (global.imageRegistry), so the chart's own repository is the mirror path.
        assert (
            '--set "global.imageRegistry=$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")"'
            in text
        )
        values = yaml.safe_load((_INFRA / "helm/observability/values.yaml").read_text())
        assert values["fluentBit"]["image"]["repository"] == row[3]
        assert '"fluentBit.image.tag=${FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION}"' in (
            text
        )

    def test_the_local_image_is_the_charts_default_repository(self):
        values = (_INFRA / "helm" / "observability" / "values.yaml").read_text()
        block = values[values.index("\nfluentBit:") :]
        block = block[: block.index("\n\n")]
        assert "    registry: ghcr.io\n" in block
        assert "    repository: fluent/fluent-operator/fluent-bit\n" in block
        # The tag is the pin's copy, which sync-derived-versions.py --check holds.
        tag = _pin("FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION")
        assert f'    tag: "{tag}"\n' in block


class TestAwsTeardown:
    def test_helm_destroy_sweeps_the_operators_cluster_rbac(self):
        text = (_SCRIPTS / "helm-destroy.sh").read_text()
        sweep = text.index(
            "ks get clusterrolebinding,clusterrole -o name | grep '/fluent-operator-fluent-bit'"
        )
        assert text.index("hu fluent-operator -n fangorn-infrastructure") < sweep

    def test_helm_destroy_removes_the_operator_after_the_release(self):
        text = (_SCRIPTS / "helm-destroy.sh").read_text()
        release = text.index("hu fangorn-observability -n fangorn-observability")
        operator = text.index("hu fluent-operator -n fangorn-infrastructure")
        assert release < operator

    @pytest.mark.parametrize("script", ["helm-destroy.sh", "cleanup-orphan-crds.sh"])
    @pytest.mark.parametrize("group", ["fluentbit.fluent.io", "fluentd.fluent.io"])
    def test_the_crd_groups_are_swept(self, script, group):
        text = (_SCRIPTS / script).read_text()
        groups = text[text.index("CRD_GROUPS=(") :]
        groups = groups[: groups.index(")")]
        assert f"    {group}\n" in groups

    def test_orphan_sweep_refuses_while_the_operator_is_installed(self):
        text = (_SCRIPTS / "cleanup-orphan-crds.sh").read_text()
        live = re.search(r"grep -E '\^\(([^)]*)\)'", text)
        assert live, "no live-release guard in cleanup-orphan-crds.sh"
        assert "fluent-operator" in live.group(1).split("|")


# kubectl calls the deploy makes beyond the k3s guard (and the runtime read the
# shared stub answers): logged to ORDER_LOG with helm's so their order is
# visible. ROLLOUT_FAIL names what a failing `kubectl rollout` call is about.
_KUBECTL_FALLTHROUGH = r"""
echo "kubectl $*" >> "$ORDER_LOG"
if [[ "$1" == get && "$*" == *ownerReferences* ]]; then
    exit 1
fi
if [[ "$1" == rollout && -n "${ROLLOUT_FAIL:-}" && "$*" == *"$ROLLOUT_FAIL"* ]]; then
    exit 1
fi
exit 0
"""

# helm records its whole argv, so the values the deploy sets are visible.
_HELM_STUB = """#!/usr/bin/env bash
echo "helm $*" >> "$ORDER_LOG"
exit 0
"""

# `docker info --format {{.DockerRootDir}}` answers DOCKER_ROOT, or fails.
_DOCKER_STUB = """#!/usr/bin/env bash
[[ -n "${DOCKER_ROOT:-}" ]] || exit 1
printf '%s\\n' "$DOCKER_ROOT"
"""


class TestDeploy:
    def _run(
        self, tmp_path: Path, mode: str = "local", **env: str
    ) -> tuple[int, list[str], str]:
        bindir = tmp_path / "bin"
        bindir.mkdir()
        install_fake_kubectl(bindir, _KUBECTL_FALLTHROUGH)
        for name, body in (("helm", _HELM_STUB), ("docker", _DOCKER_STUB)):
            (bindir / name).write_text(body)
            (bindir / name).chmod(0o755)
        order = tmp_path / "order.log"
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(_DEPLOY)],
            capture_output=True,
            text=True,
            cwd=str(_INFRA),
            env={
                "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                "HOME": str(Path.home()),
                "MODE": mode,
                "ORDER_LOG": str(order),
                **env,
            },
            timeout=60,
        )
        lines = order.read_text().splitlines() if order.exists() else []
        return result.returncode, lines, result.stdout + result.stderr

    @staticmethod
    def _upgrade(lines: list[str]) -> str:
        return next(line for line in lines if line.startswith("helm upgrade"))

    def test_it_waits_for_the_daemonset_after_helm(self, tmp_path):
        rc, lines, out = self._run(tmp_path)
        assert rc == 0, out
        helm = lines.index(self._upgrade(lines))
        create = lines.index(
            "kubectl wait --for=create daemonset/fangorn-fluent-bit "
            "-n fangorn-observability --timeout=180s"
        )
        rollout = lines.index(
            "kubectl rollout status daemonset/fangorn-fluent-bit "
            "-n fangorn-observability --timeout=300s"
        )
        assert helm < create < rollout

    def test_a_daemonset_that_never_rolls_out_fails_the_deploy(self, tmp_path):
        rc, _lines, out = self._run(
            tmp_path, ROLLOUT_FAIL="daemonset/fangorn-fluent-bit"
        )
        assert rc != 0
        assert "did not roll out the fangorn-fluent-bit DaemonSet" in out

    def test_the_image_tag_is_the_pin_locally(self, tmp_path):
        rc, lines, out = self._run(tmp_path)
        assert rc == 0, out
        upgrade = self._upgrade(lines)
        pin = _pin("FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION")
        assert f"--set fluentBit.image.tag={pin}" in upgrade
        assert "fluentBit.image.repository" not in upgrade

    def test_containerd_is_the_charts_default_shape(self, tmp_path):
        rc, lines, out = self._run(tmp_path)
        assert rc == 0, out
        upgrade = self._upgrade(lines)
        assert "--set fluentBit.containerRuntime=containerd" in upgrade
        assert "containerLogRealPath" not in upgrade
        assert "--set fluentBit.inotify=false" in upgrade

    def test_docker_reads_its_root_dir(self, tmp_path):
        rc, lines, out = self._run(
            tmp_path,
            FAKE_KUBE_CONTAINER_RUNTIME="docker://25.0.18",
            DOCKER_ROOT="/local/docker",
        )
        assert rc == 0, out
        upgrade = self._upgrade(lines)
        assert "--set fluentBit.containerRuntime=docker" in upgrade
        assert (
            "--set fluentBit.containerLogRealPath=/local/docker/containers" in upgrade
        )

    def test_docker_without_a_root_dir_fails_before_helm(self, tmp_path):
        rc, lines, out = self._run(
            tmp_path, FAKE_KUBE_CONTAINER_RUNTIME="docker://25.0.18"
        )
        assert rc != 0
        assert "does not name its" in out
        assert not [line for line in lines if line.startswith("helm upgrade")]

    def test_an_unknown_runtime_fails_before_helm(self, tmp_path):
        rc, lines, out = self._run(
            tmp_path, FAKE_KUBE_CONTAINER_RUNTIME="cri-o://1.30.0"
        )
        assert rc != 0
        assert "unsupported container runtime 'cri-o://1.30.0'" in out
        assert not [line for line in lines if line.startswith("helm upgrade")]

    def test_aws_runs_the_mirrored_image_and_keeps_inotify(self):
        """AWS sets track=aws and the ECR repo; no local runtime probing."""
        text = _DEPLOY.read_text()
        aws = text[text.index('if [[ "$MODE" == "aws" ]]; then') :]
        aws, local = aws.split("\nelse\n", 1)
        assert (
            '--set "global.imageRegistry=$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")"'
            in aws
        )
        assert "containerRuntimeVersion" not in aws
        assert "fluentBit.inotify" not in aws
        assert "containerRuntimeVersion" in local.split("\nfi\n", 1)[0]

    def test_the_old_chart_daemonset_needs_no_hand_over(self):
        """Its names (fluent-bit, fluent-bit-config) differ from the operator's."""
        text = _DEPLOY.read_text()
        assert "delete daemonset/fluent-bit" not in text
        assert "configmap/fluent-bit-config" not in text
