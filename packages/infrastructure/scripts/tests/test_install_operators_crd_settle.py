"""Operator installs never race a terminating CRD, and keep the ESO CRDs.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

``helm uninstall`` deletes every CRD a chart templates without a keep policy.
A deleted CRD stays present, and even Established, while its custom resources
are finalized. An install that runs in that window recreates nothing, and the
CRD then disappears under the new release. That is how deploy:platform kept
failing with "externalsecrets.external-secrets.io not Established" after an
External Secrets chart bump.

So the ESO CRDs carry ``helm.sh/resource-policy: keep``, every uninstall waits
for the release's CRDs to finish deleting, and the ESO install waits for any
CRD an earlier run left terminating. Each wait fails the install rather than
proceed. The functions run out of the shipped script with ``helm`` and
``kubectl`` stubbed on PATH.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "install-operators.sh"
_CRD = "externalsecrets.external-secrets.io"

_MANIFEST = f"""---
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: {_CRD}
"""


# A chart with no CRDs of its own, as kserve and kserve-runtime-configs are.
_NO_CRD_MANIFEST = """---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: kserve-controller-manager
"""

# Two documents, one a CRD whose metadata comes before its kind.
_MIXED_MANIFEST = f"""---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: external-secrets
---
metadata:
  name: {_CRD}
  labels:
    name: not-this
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
spec:
  names:
    kind: ExternalSecret
"""


def _bash(
    tmp_path: Path,
    body: str,
    *,
    terminating: bool,
    deletes: bool,
    manifest: str | None = _MANIFEST,
):
    """Run ``body`` against a cluster where ``_CRD`` may be terminating.

    ``deletes`` says whether ``kubectl wait --for=delete`` sees it go in time.
    ``manifest`` is what ``helm get manifest`` prints; ``None`` makes it fail.
    Every helm and kubectl call is appended to calls.txt.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "calls.txt"
    (tmp_path / "manifest.yaml").write_text(manifest or "")
    get_manifest = (
        f'cat "{tmp_path}/manifest.yaml"'
        if manifest is not None
        else "{ echo 'Error: release: not found' >&2; exit 1; }"
    )
    stamp = "2026-10-28T00:00:00Z" if terminating else ""
    (bindir / "helm").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "helm $*" >> "{calls}"\n'
        f'[[ "$1 $2" == "get manifest" ]] && {get_manifest}\n'
        "exit 0\n"
    )
    (bindir / "kubectl").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "kubectl $*" >> "{calls}"\n'
        'case "$1" in\n'
        f'  get) [[ "$*" == *deletionTimestamp* ]] && printf %s "{stamp}" ;;\n'
        f"  wait) exit {0 if deletes else 1} ;;\n"
        "esac\n"
        "exit 0\n"
    )
    for name in ("helm", "kubectl"):
        (bindir / name).chmod(0o755)
    functions = "".join(
        extract_function(_SCRIPT, name) + "\n"
        for name in ("release_crds", "wait_crds_settled", "uninstall_release")
    )
    result = subprocess.run(  # nosec B603
        ["bash", "-c", "set -euo pipefail\nCRD_SETTLE_TIMEOUT=7m\n" + functions + body],
        capture_output=True,
        text=True,
        env={"PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
        timeout=60,
    )
    return result, calls.read_text() if calls.exists() else ""


class TestReleaseCrds:
    def test_a_release_with_no_crds_prints_nothing_and_succeeds(self, tmp_path):
        result, _ = _bash(
            tmp_path,
            "release_crds kserve ns\necho ok\n",
            terminating=False,
            deletes=True,
            manifest=_NO_CRD_MANIFEST,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == "ok\n"

    def test_only_crd_names_are_printed(self, tmp_path):
        result, _ = _bash(
            tmp_path,
            "release_crds external-secrets ns\n",
            terminating=False,
            deletes=True,
            manifest=_MIXED_MANIFEST,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"{_CRD}\n"

    def test_an_unreadable_manifest_fails_loudly(self, tmp_path):
        result, _ = _bash(
            tmp_path,
            "release_crds kserve ns\necho proceeded\n",
            terminating=False,
            deletes=True,
            manifest=None,
        )
        assert result.returncode != 0
        assert "proceeded" not in result.stdout
        assert "cannot read the manifest of release kserve" in result.stderr


class TestWaitCrdsSettled:
    def test_a_live_crd_is_not_waited_on(self, tmp_path):
        result, calls = _bash(
            tmp_path,
            f"wait_crds_settled {_CRD}\n",
            terminating=False,
            deletes=True,
        )
        assert result.returncode == 0, result.stderr
        assert "kubectl wait" not in calls

    def test_a_terminating_crd_is_waited_on_until_gone(self, tmp_path):
        result, calls = _bash(
            tmp_path,
            f"wait_crds_settled {_CRD}\n",
            terminating=True,
            deletes=True,
        )
        assert result.returncode == 0, result.stderr
        assert f"kubectl wait --for=delete crd/{_CRD} --timeout=7m" in calls

    def test_a_crd_that_never_goes_fails_loudly(self, tmp_path):
        result, _ = _bash(
            tmp_path,
            f"wait_crds_settled {_CRD}\necho proceeded\n",
            terminating=True,
            deletes=False,
        )
        assert result.returncode != 0
        assert "proceeded" not in result.stdout
        assert f"CRD {_CRD} is still terminating after 7m" in result.stderr


class TestUninstallRelease:
    def test_a_release_with_no_crds_uninstalls_under_set_e(self, tmp_path):
        result, calls = _bash(
            tmp_path,
            "uninstall_release kserve ns\necho reinstalled\n",
            terminating=False,
            deletes=True,
            manifest=_NO_CRD_MANIFEST,
        )
        assert result.returncode == 0, result.stderr
        assert "helm uninstall kserve -n ns --no-hooks" in calls
        assert "reinstalled" in result.stdout

    def test_an_unreadable_manifest_stops_before_the_uninstall(self, tmp_path):
        result, calls = _bash(
            tmp_path,
            "uninstall_release kserve ns || echo refused\n",
            terminating=False,
            deletes=True,
            manifest=None,
        )
        assert "refused" in result.stdout
        assert "helm uninstall" not in calls

    def test_waits_for_the_release_crds_it_deleted(self, tmp_path):
        result, calls = _bash(
            tmp_path,
            "uninstall_release external-secrets ns\n",
            terminating=True,
            deletes=True,
        )
        assert result.returncode == 0, result.stderr
        lines = calls.splitlines()
        uninstall = lines.index("helm uninstall external-secrets -n ns --no-hooks")
        wait = lines.index(f"kubectl wait --for=delete crd/{_CRD} --timeout=7m")
        assert uninstall < wait

    def test_fails_when_a_deleted_crd_never_goes(self, tmp_path):
        result, _ = _bash(
            tmp_path,
            "uninstall_release external-secrets ns\necho reinstalled\n",
            terminating=True,
            deletes=False,
        )
        assert result.returncode != 0
        assert "reinstalled" not in result.stdout


class TestTheScriptUsesThem:
    def test_every_uninstall_goes_through_uninstall_release(self):
        uninstalls = re.findall(r"helm uninstall", _SCRIPT.read_text())
        assert len(uninstalls) == 1, "call uninstall_release, not helm uninstall"

    def test_eso_crds_are_kept_by_the_install_and_the_repair(self):
        text = _SCRIPT.read_text()
        crd_args = re.search(r"ESO_CRD_ARGS=\((.*?)\)", text, re.S)
        assert crd_args, "ESO_CRD_ARGS is not defined"
        assert "crds.annotations.helm\\.sh/resource-policy=keep" in crd_args[1]
        assert text.count('"${ESO_CRD_ARGS[@]}"') == 2

    def test_the_eso_install_first_waits_for_terminating_crds(self):
        text = _SCRIPT.read_text()
        wait = text.index("wait_crds_settled $(kubectl get crd")
        install = text.index("install_operator external-secrets")
        assert wait < install
