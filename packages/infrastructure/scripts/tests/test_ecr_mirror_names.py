"""The mirror scripts push to the ECR names verify-ecr-mirror.sh checks.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

mirror-charts.sh and mirror-base-images.sh push every manifest row to ECR;
verify-ecr-mirror.sh asks ECR for the same rows before the operator install. The
names (``fangorn-<env>-helm/<chart>``, ``fangorn-<env>/<ecr_repo>``) and the OCI
chart tag (a chart version's ``+`` stored as ``_``) come from one set of helpers
in _manifest-lib.sh. These tests pin the helpers, run the mirror scripts against
stubbed ``aws``/``helm``/``skopeo``/``curl`` and check that what they push is
what the verify asks for, including for a chart version carrying ``+``. helm
push names a chart's repo after its Chart.yaml ``name``, which the stub cannot
see: for charts the tests pin the push namespace and the refs the mirror reports,
so a manifest name that differs from the upstream chart's name is not caught.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_INFRA = Path(__file__).resolve().parents[2]
_SCRIPTS = _INFRA / "scripts"
_ENV = "integ"
_REGISTRY = "123456789012.dkr.ecr.us-east-1.amazonaws.com"
_BASE_PATH = "/usr/bin:/bin"

# helm: `show chart` fails (nothing mirrored yet), `pull` writes <name>-<ver>.tgz
# into -d. skopeo: upstream answers a digest, ECR none, so every image is copied.
# aws: describe-images echoes the asked tags (a complete mirror). `registry login`
# reads the piped password, as helm does, so the pipe never SIGPIPEs under
# pipefail.
_STUB = r"""#!/usr/bin/env bash
printf '%s %s\n' "$(basename "$0")" "$*" >> "{root}/calls.txt"
args=("$@")
case "$(basename "$0") $1 $2" in
    "aws ecr get-login-password") echo token ;;
    "aws ecr describe-images")
        for a in "${args[@]}"; do
            [[ "$a" == imageTag=* ]] && printf '%s\t' "${a#imageTag=}"
        done
        echo ;;
    "helm registry login") cat > /dev/null ;;  # drain the piped password
    "helm show chart") exit 1 ;;
    "helm pull "*)
        dir="" version=""
        for ((i = 0; i < ${#args[@]}; i++)); do
            [[ "${args[i]}" == -d ]] && dir="${args[i + 1]}"
            [[ "${args[i]}" == --version ]] && version="${args[i + 1]}"
        done
        touch "$dir/${2##*/}-$version.tgz" ;;
    "skopeo inspect "*) [[ "$*" == *--creds* ]] || echo sha256:upstream ;;
    "curl "*)
        for ((i = 0; i < ${#args[@]}; i++)); do
            [[ "${args[i]}" == -o ]] && touch "${args[i + 1]}"
        done ;;
esac
exit 0
"""


def _helper(*args: str) -> str:
    """Run one _manifest-lib.sh naming helper and return its output."""
    script = (
        "set -euo pipefail\n"
        f'source "{_INFRA}/operator-versions.env"\n'
        f'source "{_SCRIPTS}/_manifest-lib.sh"\n'
        '"$@"\n'
    )
    return subprocess.run(  # nosec B603 B607
        ["bash", "-c", script, "helper", *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _infra_copy(dest: Path, cert_manager_version: str | None = None) -> Path:
    """A copy of the scripts and manifests, optionally re-pinning cert-manager."""
    (dest / "scripts").mkdir(parents=True)
    (dest / "config").mkdir()
    for script in _SCRIPTS.glob("*.sh"):
        shutil.copy2(script, dest / "scripts" / script.name)
    for pin in _INFRA.glob("operator-*"):
        shutil.copy2(pin, dest / pin.name)
    shutil.copy2(_INFRA / "config/components.yaml", dest / "config/components.yaml")
    if cert_manager_version is not None:
        versions = dest / "operator-versions.env"
        lines = [
            f"CERT_MANAGER_VERSION={cert_manager_version}"
            if line.startswith("CERT_MANAGER_VERSION=")
            else line
            for line in versions.read_text().splitlines()
        ]
        versions.write_text("\n".join(lines) + "\n")
    return dest


def _run(root: Path, infra: Path, script: str) -> subprocess.CompletedProcess[str]:
    bindir = root / "bin"
    bindir.mkdir(exist_ok=True)
    for tool in ("aws", "helm", "skopeo", "curl"):
        (bindir / tool).write_text(_STUB.replace("{root}", str(root)))
        (bindir / tool).chmod(0o755)
    return subprocess.run(  # nosec B603 B607
        ["bash", str(infra / "scripts" / script), _ENV, "all"],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:{_BASE_PATH}",
            "HOME": str(Path.home()),
            "AWS_REGION": "us-east-1",
            "AWS_ACCOUNT": "123456789012",
        },
        timeout=120,
    )


def _calls(root: Path, prefix: str) -> list[str]:
    path = root / "calls.txt"
    lines = path.read_text().splitlines() if path.exists() else []
    return [line for line in lines if line.startswith(prefix)]


def _verify_queried(root: Path, infra: Path) -> set[str]:
    """Every ``repo:tag`` verify-ecr-mirror.sh asks ECR for."""
    result = _run(root, infra, "verify-ecr-mirror.sh")
    assert result.returncode == 0, result.stderr
    asked: set[str] = set()
    for call in _calls(root, "aws ecr describe-images"):
        words = call.split()
        repo = words[words.index("--repository-name") + 1]
        asked |= {f"{repo}:{w[len('imageTag=') :]}" for w in words if "imageTag=" in w}
    return asked


@pytest.fixture
def infra(tmp_path: Path) -> Path:
    return _infra_copy(tmp_path / "infra")


@pytest.fixture
def plus_infra(tmp_path: Path) -> Path:
    return _infra_copy(tmp_path / "infra", cert_manager_version="1.2.3+abc")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "run"
    path.mkdir()
    return path


class TestNamingHelpers:
    def test_chart_namespace(self):
        assert _helper("ecr_chart_namespace", _ENV) == f"fangorn-{_ENV}-helm"

    def test_chart_repo(self):
        assert (
            _helper("ecr_chart_repo", _ENV, "cert-manager")
            == f"fangorn-{_ENV}-helm/cert-manager"
        )

    def test_chart_tag_stores_plus_as_underscore(self):
        assert _helper("ecr_chart_tag", "1.2.3+abc") == "1.2.3_abc"

    def test_chart_tag_keeps_a_plain_version(self):
        assert _helper("ecr_chart_tag", "v1.21.3") == "v1.21.3"

    def test_image_repo(self):
        assert (
            _helper("ecr_image_repo", _ENV, "jetstack/cert-manager-controller")
            == f"fangorn-{_ENV}/jetstack/cert-manager-controller"
        )


class TestMirrorPushesWhatVerifyChecks:
    def test_every_mirrored_image_is_a_ref_verify_checks(self, root, infra):
        result = _run(root, infra, "mirror-base-images.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        pushed = {
            c.split()[-1].removeprefix(f"docker://{_REGISTRY}/")
            for c in _calls(root, "skopeo copy")
        }
        assert pushed
        assert pushed == {
            ref for ref in _verify_queried(root, infra) if "-helm/" not in ref
        }

    def test_charts_push_into_the_helm_namespace(self, root, infra):
        result = _run(root, infra, "mirror-charts.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        pushes = _calls(root, "helm push")
        assert pushes
        assert {p.split()[-1] for p in pushes} == {
            f"oci://{_REGISTRY}/fangorn-{_ENV}-helm"
        }

    def test_every_mirrored_chart_is_a_ref_verify_checks(self, root, infra):
        result = _run(root, infra, "mirror-charts.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        reported = {
            line.split()[-1].removeprefix(f"oci://{_REGISTRY}/")
            for line in result.stdout.splitlines()
            if "│ ✓" in line
        }
        assert reported == {
            ref for ref in _verify_queried(root, infra) if "-helm/" in ref
        }


class TestPlusInAChartVersion:
    """OCI tags cannot carry ``+``: helm push stores 1.2.3+abc as 1.2.3_abc."""

    def test_verify_queries_the_underscore_tag(self, root, plus_infra):
        asked = _verify_queried(root, plus_infra)
        assert f"fangorn-{_ENV}-helm/cert-manager:1.2.3_abc" in asked
        assert not [ref for ref in asked if "-helm/" in ref and "+" in ref]

    def test_mirror_asks_helm_for_the_chart_version(self, root, plus_infra):
        """helm's --version takes the semver; helm maps it to the OCI tag."""
        _run(root, plus_infra, "mirror-charts.sh")
        pulls = [c for c in _calls(root, "helm pull") if "cert-manager" in c]
        assert pulls
        assert all("--version 1.2.3+abc" in c for c in pulls)

    def test_mirror_reports_the_tag_verify_queries(self, root, plus_infra):
        result = _run(root, plus_infra, "mirror-charts.sh")
        assert result.returncode == 0, result.stdout + result.stderr
        line = next(
            ln for ln in result.stdout.splitlines() if ln.startswith("cert-manager ")
        )
        assert line.endswith(f"/fangorn-{_ENV}-helm/cert-manager:1.2.3_abc")


class TestInstallShUsesTheSameNames:
    """install.sh ships alone in the air-gap bundle (bundle.sh copies only it),
    so it cannot source _manifest-lib.sh; its names are pinned to the helpers."""

    def test_image_repo_matches_the_helper(self):
        expected = _helper("ecr_image_repo", "${ENV_NAME}", "${ecr_repo}")
        assert expected in (_SCRIPTS / "install.sh").read_text()

    def test_chart_namespace_matches_the_helper(self):
        expected = _helper("ecr_chart_namespace", "${ENV_NAME}")
        text = (_SCRIPTS / "install.sh").read_text()
        assert f'HELM_REPO="oci://${{REGISTRY}}/{expected}"' in text
        # Each chart's repo goes through install.sh's copy of _ecr-lib.sh's
        # fangorn_chart_repo (held identical by test_standalone_ecr_scripts.py),
        # which names the same namespace.
        assert 'chart_repo="$(fangorn_chart_repo "$ENV_NAME")/' in text
        ecr_lib = subprocess.run(  # nosec B603 B607
            [
                "bash",
                "-c",
                f'source "{_SCRIPTS}/_ecr-lib.sh"; fangorn_chart_repo "$1"',
                "helper",
                "${ENV_NAME}",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert ecr_lib == expected
