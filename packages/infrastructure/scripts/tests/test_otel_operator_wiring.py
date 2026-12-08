"""OpenTelemetry Operator wiring outside the chart: pins, manifests, deploy, teardown.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_otel_operator_wiring.py

The collector is helm/observability's OpenTelemetryCollector `otel`, which the
OpenTelemetry Operator turns into the otel-collector Deployment and Service. For
that to hold everywhere:

- the chart and image versions are pinned for Renovate, and the pin, the two
  manifests (what is mirrored to ECR and bundled air-gapped) and chart_url (what
  install-operators.sh pulls) name the same artifact;
- helm-deploy-observability.sh hands the old, chart-owned otel-collector over to
  the operator once — never applying the CR while the release still lists the
  old objects, which Helm would then prune by name from under the operator — and
  does not return before the operator's collector is rolled out;
- teardown removes the CR while the operator runs, then the operator, then its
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


def _pin(var: str) -> str:
    match = re.search(rf"^{var}=(\S+)$", _PINS.read_text(), re.M)
    assert match, f"{var} is not pinned in operator-versions.env"
    return match.group(1)


_RENOVATE = {
    "OTEL_OPERATOR_VERSION": (
        "# renovate: datasource=docker "
        "depName=open-telemetry/opentelemetry-helm-charts/opentelemetry-operator "
        "registryUrl=https://ghcr.io"
    ),
    # The chart's appVersion, read from the chart by sync-derived-versions.py.
    "OTEL_OPERATOR_IMAGE_VERSION": (
        "# derived by sync-derived-versions.py from chart opentelemetry-operator "
        f"{_pin('OTEL_OPERATOR_VERSION')} appVersion: "
        f"{_pin('OTEL_OPERATOR_IMAGE_VERSION')}"
    ),
}


def _rows(name: str) -> dict[str, list[str]]:
    lines = (_INFRA / name).read_text().splitlines()
    rows = [
        line.split("|") for line in lines if line.strip() and not line.startswith("#")
    ]
    return {row[0]: row for row in rows}


def _chart_url(mode: str) -> str:
    return chart_url(mode, "opentelemetry-operator")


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

    def test_versions_are_literal_semver(self):
        """Renovate and the sync rewrite literals, so no ${VAR} spelling."""
        for var in _RENOVATE:
            assert re.fullmatch(r"\d+\.\d+\.\d+", _pin(var)), var


class TestPinManifestsAndChartUrlAgree:
    def test_the_chart_row_is_the_local_chart_url_at_the_pin(self):
        row = _rows("operator-charts.manifest")["opentelemetry-operator"]
        assert row == [
            "opentelemetry-operator",
            "oci",
            _chart_url("local"),
            "${OTEL_OPERATOR_VERSION}",
        ]

    def test_aws_pulls_the_chart_mirror_charts_pushes(self):
        """mirror-charts.sh pushes a chart row to ${ECR_HELM}/<name>."""
        assert (
            _chart_url("aws")
            == "oci://ecr.example/fangorn-x-helm/opentelemetry-operator"
        )

    def test_the_install_uses_the_chart_pin(self):
        text = _INSTALL.read_text()
        assert (
            "install_operator opentelemetry-operator fangorn-infrastructure "
            '"$(chart_url opentelemetry-operator "$OTEL_OPERATOR_VERSION")" '
            '"$OTEL_OPERATOR_VERSION"'
        ) in text

    def test_the_image_row_is_the_repo_the_install_redirects_to(self):
        row = _rows("operator-images.manifest")["opentelemetry-operator"]
        assert row[1:3] == [
            "ghcr.io/open-telemetry/opentelemetry-operator/opentelemetry-operator",
            "${OTEL_OPERATOR_IMAGE_VERSION}",
        ]
        text = _INSTALL.read_text()
        # Under the image prefix (the environment's ECR on EKS, the values'
        # registry elsewhere) at the row's mirror path.
        assert f'manager.image.repository=${{IMAGE_PREFIX}}/{row[3]}"' in text
        assert '--set "manager.image.tag=${OTEL_OPERATOR_IMAGE_VERSION}"' in text

    def test_the_default_collector_image_is_the_mirrored_core_image(self):
        row = _rows("operator-images.manifest")["otel-collector"]
        text = _INSTALL.read_text()
        assert f'manager.collectorImage.repository=${{IMAGE_PREFIX}}/{row[3]}"' in text
        assert f"manager.collectorImage.repository={row[1]}" in text
        assert (
            '--set "manager.collectorImage.tag=${OTEL_COLLECTOR_IMAGE_VERSION}"' in text
        )


class TestAwsTeardown:
    def test_helm_destroy_removes_the_operator_after_the_release(self):
        text = (_SCRIPTS / "helm-destroy.sh").read_text()
        release = text.index("hu fangorn-observability -n fangorn-observability")
        operator = text.index("hu opentelemetry-operator -n fangorn-infrastructure")
        assert (
            release < operator < text.index("hu cert-manager -n fangorn-infrastructure")
        )

    @pytest.mark.parametrize("script", ["helm-destroy.sh", "cleanup-orphan-crds.sh"])
    def test_the_crd_group_is_swept(self, script):
        text = (_SCRIPTS / script).read_text()
        groups = text[text.index("CRD_GROUPS=(") :]
        groups = groups[: groups.index(")")]
        assert "    opentelemetry.io\n" in groups

    def test_orphan_sweep_refuses_while_the_operator_is_installed(self):
        text = (_SCRIPTS / "cleanup-orphan-crds.sh").read_text()
        live = re.search(r"grep -E '\^\(([^)]*)\)'", text)
        assert live, "no live-release guard in cleanup-orphan-crds.sh"
        assert "opentelemetry-operator" in live.group(1).split("|")


# kubectl calls the deploy makes beyond the k3s guard: answered from env vars,
# and logged to ORDER_LOG with helm's so their order is visible.
_KUBECTL_FALLTHROUGH = r"""
echo "kubectl $*" >> "$ORDER_LOG"
if [[ "$1" == rollout && -n "${ROLLOUT_FAIL:-}" ]]; then
    exit 1
fi
exit 0
"""

_HELM_STUB = """#!/usr/bin/env bash
echo "helm $1" >> "$ORDER_LOG"
exit 0
"""


class TestDeployHandsTheCollectorToTheOperator:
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

    def test_it_waits_for_the_operators_collector_after_helm(self, tmp_path):
        rc, lines, out = self._run(tmp_path)
        assert rc == 0, out
        helm = lines.index("helm upgrade")
        create = lines.index(
            "kubectl wait --for=create deployment/otel-collector "
            "-n fangorn-observability --timeout=180s"
        )
        rollout = lines.index(
            "kubectl rollout status deployment/otel-collector "
            "-n fangorn-observability --timeout=300s"
        )
        assert helm < create < rollout

    def test_a_collector_that_never_rolls_out_fails_the_deploy(self, tmp_path):
        rc, _lines, out = self._run(tmp_path, ROLLOUT_FAIL="1")
        assert rc != 0
        assert "did not roll out otel-collector" in out


# The release record before the operator: the chart's own otel-collector
# Service and Deployment (what 59f0a5d0c's chart rendered), beside an object
# both charts keep.
_LEGACY_RECORD = """---
# Source: fangorn-observability/templates/otel-collector.yaml
apiVersion: v1
kind: Service
metadata:
  name: otel-collector
spec:
  selector:
    app: otel-collector
---
# Source: fangorn-observability/templates/otel-collector.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: otel-collector
spec:
  template:
    spec:
      containers:
        - name: otel-collector
---
# Source: fangorn-observability/templates/tempo.yaml
apiVersion: v1
kind: Service
metadata:
  name: tempo
"""

# A helm that keeps a release record. `get manifest` prints it; `upgrade`
# renders the chart (through --post-renderer when given), logs whether that
# applies the OpenTelemetryCollector and whether the record it replaces still
# lists the chart's otel-collector, then stores the new manifest as the record.
# Helm deletes what the old record lists and the new one does not by name, after
# applying the new one, so a CR applied over such a record has its operator's
# objects of those names deleted.
_RECORDING_HELM_STUB = r"""#!/usr/bin/env bash
case "$1" in
    get)
        [[ "$2" == manifest && -f "$RELEASE_RECORD" ]] || exit 1
        cat "$RELEASE_RECORD"
        exit 0
        ;;
    upgrade)
        renderer=""
        args=("$@")
        for ((i = 0; i < ${#args[@]}; i++)); do
            [[ "${args[i]}" == --post-renderer ]] && renderer="${args[i + 1]}"
        done
        if [[ -n "$renderer" ]]; then
            rendered="$("$renderer" < "$CHART_RENDER")" || exit 1
        else
            rendered="$(cat "$CHART_RENDER")"
        fi
        applies=no
        grep -q '^kind: OpenTelemetryCollector$' <<< "$rendered" && applies=yes
        legacy=no
        if [[ -f "$RELEASE_RECORD" ]] \
            && grep -q '^  name: otel-collector$' "$RELEASE_RECORD"; then
            legacy=yes
        fi
        echo "helm upgrade applies-cr=${applies} legacy-in-record=${legacy}" \
            >> "$ORDER_LOG"
        printf '%s\n' "$rendered" > "$RELEASE_RECORD"
        exit 0
        ;;
esac
exit 0
"""


def _chart_render(track: str) -> str:
    """helm template the observability chart as the deploy would for `track`."""
    pins = _PINS.read_text()
    tag = re.search(r"^FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION=(\S+)$", pins, re.M)
    assert tag
    args = [
        "helm",
        "template",
        "fangorn-observability",
        str(_INFRA / "helm/observability"),
    ]
    for api in (
        "opentelemetry.io/v1beta1",
        "grafana.integreatly.org/v1beta1",
        "fluentbit.fluent.io/v1alpha2",
    ):
        args += ["--api-versions", api]
    args += ["--set", f"track={track}", "--set", f"fluentBit.image.tag={tag.group(1)}"]
    if track == "aws":
        args += ["--set", "aws.region=us-east-1", "--set", "aws.environment=review1"]
    result = subprocess.run(  # nosec B603 B607
        args, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert "\nkind: OpenTelemetryCollector\n" in result.stdout
    return result.stdout


class TestDeployNeverAppliesTheCrOverTheLegacyRecord:
    """Helm must not prune the chart's otel-collector after the operator's exists.

    Helm 3's upgrade (pkg/kube/client.go update) creates and patches the new
    manifest's objects, then deletes every object the previous release record
    lists and the new one does not — looked up by kind and name, skipped only for
    helm.sh/resource-policy: keep on the live object, with no ownership check. A
    deploy that applies the `otel` CR over a record still listing Service and
    Deployment otel-collector therefore deletes the ones the operator has just
    created for the CR (seen on k3s: both deleted by Helm, then recreated by the
    operator).
    """

    def _run(
        self,
        tmp_path: Path,
        record: str | None,
        helm_stub: str = _RECORDING_HELM_STUB,
    ) -> tuple[int, list[str], str]:
        bindir = tmp_path / "bin"
        bindir.mkdir(exist_ok=True)
        install_fake_kubectl(bindir, _KUBECTL_FALLTHROUGH)
        (bindir / "helm").write_text(helm_stub)
        (bindir / "helm").chmod(0o755)
        render = tmp_path / "render.yaml"
        render.write_text(_chart_render("local"))
        release = tmp_path / "record.yaml"
        if record is not None:
            release.write_text(record)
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
                "CHART_RENDER": str(render),
                "RELEASE_RECORD": str(release),
            },
            timeout=60,
        )
        lines = order.read_text().splitlines() if order.exists() else []
        return result.returncode, lines, result.stdout + result.stderr

    @staticmethod
    def _upgrades(lines: list[str]) -> list[str]:
        return [line for line in lines if line.startswith("helm upgrade")]

    def test_the_cr_waits_for_a_record_without_the_legacy_collector(self, tmp_path):
        rc, lines, out = self._run(tmp_path, _LEGACY_RECORD)
        assert rc == 0, out
        upgrades = self._upgrades(lines)
        assert "helm upgrade applies-cr=yes legacy-in-record=yes" not in upgrades
        assert upgrades[-1] == "helm upgrade applies-cr=yes legacy-in-record=no"

    def test_the_handover_is_one_upgrade_without_the_cr_then_one_with(self, tmp_path):
        rc, lines, out = self._run(tmp_path, _LEGACY_RECORD)
        assert rc == 0, out
        assert self._upgrades(lines) == [
            "helm upgrade applies-cr=no legacy-in-record=yes",
            "helm upgrade applies-cr=yes legacy-in-record=no",
        ]

    def test_the_cr_waits_for_the_old_objects_to_be_gone(self, tmp_path):
        rc, lines, out = self._run(tmp_path, _LEGACY_RECORD)
        assert rc == 0, out
        without = lines.index("helm upgrade applies-cr=no legacy-in-record=yes")
        gone = lines.index(
            "kubectl wait --for=delete deployment/otel-collector "
            "service/otel-collector -n fangorn-observability --timeout=120s"
        )
        applies = lines.index("helm upgrade applies-cr=yes legacy-in-record=no")
        assert without < gone < applies

    @pytest.mark.parametrize(
        "record",
        [
            pytest.param(lambda: _chart_render("local"), id="migrated"),
            pytest.param(lambda: None, id="fresh-install"),
        ],
    )
    def test_otherwise_it_is_one_upgrade_and_no_handover(self, tmp_path, record):
        rc, lines, out = self._run(tmp_path, record())
        assert rc == 0, out
        assert self._upgrades(lines) == [
            "helm upgrade applies-cr=yes legacy-in-record=no"
        ]
        assert not [line for line in lines if "--for=delete" in line]

    def test_a_failed_handover_stops_the_deploy_before_the_cr(self, tmp_path):
        """The handover upgrade fails (its render here): no CR goes on top."""
        stub = _RECORDING_HELM_STUB.replace('"$renderer" < "$CHART_RENDER"', "false")
        rc, lines, _out = self._run(tmp_path, _LEGACY_RECORD, helm_stub=stub)
        assert rc != 0
        assert not self._upgrades(lines)


@pytest.mark.parametrize("track", ["local", "aws"])
class TestTheHandoverPostRenderer:
    """_omit-otel-collector-cr.sh drops the CR and passes every other document."""

    def test_it_drops_exactly_the_collector_cr(self, track):
        rendered = _chart_render(track)
        result = subprocess.run(  # nosec B603 B607
            [str(_SCRIPTS / "_omit-otel-collector-cr.sh")],
            input=rendered,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        before = [d for d in yaml.safe_load_all(rendered) if d]
        after = [d for d in yaml.safe_load_all(result.stdout) if d]
        assert [d for d in before if d["kind"] == "OpenTelemetryCollector"]
        assert after == [d for d in before if d["kind"] != "OpenTelemetryCollector"]
