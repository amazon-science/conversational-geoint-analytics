"""`make configure-llm-policy` runs the script with the repo's .env loaded.

`make dev` reaches this step from a shell that carries no AWS region; the
region a local cluster is configured with lives in `.env`, and the script reads
only its environment. The recipe is checked by running it with the script
swapped for one that reports the region it was given. The target runs the
local-k3s guard first, so a stub kubectl impersonates a local k3s.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl

REPO_ROOT = Path(__file__).resolve().parents[4]


def _repo_copy(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    script_dir = root / "packages/infrastructure/scripts"
    script_dir.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "Makefile", root / "Makefile")
    shutil.copytree(
        REPO_ROOT / "packages/infrastructure",
        root / "packages/infrastructure",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("scripts", "aws", "node_modules"),
    )
    shutil.copy(
        REPO_ROOT / "packages/infrastructure/scripts/require-local-k3s.sh",
        script_dir / "require-local-k3s.sh",
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    install_fake_kubectl(bindir)
    probe = script_dir / "configure-llm-policy.sh"
    probe.write_text('#!/bin/sh\necho "region=${AWS_DEFAULT_REGION:-unset}"\n')
    probe.chmod(0o755)
    return root


def _run(root: Path) -> subprocess.CompletedProcess:
    bindir = root.parent / "bin"
    return subprocess.run(  # nosec B603 B607
        ["make", "--no-print-directory", "configure-llm-policy"],
        cwd=root,
        capture_output=True,
        text=True,
        env={"PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin"},
        timeout=60,
    )


def test_the_region_comes_from_dotenv(tmp_path):
    root = _repo_copy(tmp_path)
    (root / ".env").write_text("S3_BUCKET=b\nAWS_DEFAULT_REGION=eu-west-2\n")

    proc = _run(root)

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "region=eu-west-2" in proc.stdout


def test_no_dotenv_leaves_the_environment_alone(tmp_path):
    proc = _run(_repo_copy(tmp_path))

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "region=unset" in proc.stdout
