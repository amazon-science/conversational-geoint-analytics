"""install.sh removes extracted bundle dirs on every exit, not just success.

Each loader extracted its bundle to `mktemp -d` and removed it only at the end
of the happy path. The `exit 1` on missing ECR repos — and any `set -e`
failure in tar/skopeo/helm — skipped that, so every retry left another copy of
the operator images (GBs) in /tmp. Extract dirs are now registered with an
EXIT trap.

install.sh runs for real with `TMPDIR` pointed at a per-test directory, so a
leak is visible as anything left in it; `aws`/`docker`/`helm`/`skopeo` are
stubs.
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
import tarfile
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]

# describe-repositories fails: every operator image's ECR repo is "missing".
_AWS_STUB = """#!/usr/bin/env bash
case "$*" in
  *get-login-password*) echo "token" ;;
  *describe-repositories*) exit 254 ;;
esac
"""

_OK_STUB = """#!/usr/bin/env bash
cat >/dev/null 2>&1 || true
exit 0
"""


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "aws").write_text(_AWS_STUB)
    for name in ("docker", "helm", "skopeo"):
        (bin_dir / name).write_text(_OK_STUB)
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    (tmp_path / "bundles").mkdir()
    return tmp_path


def _operators_bundle(sandbox: Path) -> None:
    """A minimal operators bundle carrying one image."""
    src = sandbox / "src"
    image = src / "images" / "gateway"
    image.mkdir(parents=True)
    (image / "index.json").write_text(
        json.dumps({
            "manifests": [
                {"annotations": {"org.opencontainers.image.ref.name": "v1.0.0"}}
            ]
        })
    )
    (src / "manifest.json").write_text(
        json.dumps({"images": {"gateway": {"ecr_repo": "envoyproxy/gateway"}}})
    )
    with tarfile.open(
        sandbox / "bundles" / "fangorn-operators-1.0.0.tar.gz", "w:gz"
    ) as tar:
        for path in src.iterdir():
            tar.add(path, arcname=path.name)


def _install(sandbox: Path, stage: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603
        [
            "bash",
            str(_SCRIPTS / "install.sh"),
            "review7",
            stage,
            "--bundle-dir",
            str(sandbox / "bundles"),
        ],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{sandbox / 'bin'}:/usr/bin:/bin",
            "HOME": str(sandbox),
            "TMPDIR": str(sandbox / "tmp"),
            "AWS_ACCOUNT": "111122223333",
            "AWS_REGION": "us-east-1",
        },
        timeout=60,
    )


class TestExtractDirCleanup:
    def test_missing_ecr_repos_exit_leaves_no_extract_dir(self, sandbox: Path):
        _operators_bundle(sandbox)
        result = _install(sandbox, "operators")
        assert result.returncode != 0
        assert "fangorn-review7/envoyproxy/gateway" in result.stderr, result.stderr
        assert list((sandbox / "tmp").iterdir()) == []

    def test_a_set_e_failure_in_tar_leaves_no_extract_dir(self, sandbox: Path):
        (sandbox / "bundles" / "fangorn-charts-review7-1.0.0.tar.gz").write_text(
            "not a tarball"
        )
        result = _install(sandbox, "charts")
        assert result.returncode != 0
        assert list((sandbox / "tmp").iterdir()) == []

    def test_a_successful_load_leaves_no_extract_dir(self, sandbox: Path):
        """The happy path still loads and cleans up."""
        src = sandbox / "charts-src" / "charts"
        src.mkdir(parents=True)
        with tarfile.open(
            sandbox / "bundles" / "fangorn-charts-review7-1.0.0.tar.gz", "w:gz"
        ) as tar:
            tar.add(src, arcname="charts")
        result = _install(sandbox, "charts")
        assert result.returncode == 0, result.stdout + result.stderr
        assert list((sandbox / "tmp").iterdir()) == []
