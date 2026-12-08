"""helm-deploy-fangorn.sh tells the chart which commit it deploys.

The chart's `global.release` becomes FANGORN_RELEASE on the platform's pods. A
FANGORN_RELEASE in the environment wins (CI passes CI_COMMIT_SHA). Otherwise
the deploy reads the checkout's HEAD, marked -dirty when tracked files have
changed. A repo root that is not itself a git checkout, such as a copy synced
without `.git`, sets nothing, even inside another repository. The script runs
in MODE=aws with aws, kubectl and helm stubbed on PATH.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_INFRA = Path(__file__).resolve().parents[2]
_SCRIPT = _INFRA / "scripts" / "helm-deploy-fangorn.sh"
_SPEC = "releasetest"

_STUB = """#!/usr/bin/env bash
if [[ "$(basename "$0") $1" == "helm upgrade" ]]; then
    printf '%s\\n' "$@" > "$HELM_ARGS"
fi
if [[ "$(basename "$0") $1" == "aws ssm" ]]; then
    case "$*" in */auth/provider*) echo cognito ;; *) echo stub-value ;; esac
fi
exit 0
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # nosec B603 B607
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _checkout(path: Path) -> Path:
    """A git checkout at `path` with one commit of one tracked file."""
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    (path / "tracked.txt").write_text("one\n")
    _git(path, "add", "tracked.txt")
    _git(path, "commit", "-q", "-m", "first")
    return path


@pytest.fixture
def deploy(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("aws", "kubectl", "helm"):
        (bindir / name).write_text(_STUB)
        (bindir / name).chmod(0o755)
    infra = tmp_path / "infra"
    (infra / "clusters" / _SPEC).mkdir(parents=True)
    (infra / "helm" / "fangorn").mkdir(parents=True)
    shutil.copy(
        _INFRA / "helm/fangorn/values.yaml.tpl", infra / "helm/fangorn/values.yaml.tpl"
    )
    (infra / "config").mkdir()
    shutil.copy(_INFRA / "config/components.yaml", infra / "config/components.yaml")
    shutil.copy(_INFRA / "operator-versions.env", infra / "operator-versions.env")
    args = tmp_path / "helm-args"

    def run(repo_root: Path, **env: str) -> str | None:
        """The `global.release` the deploy handed helm, or None."""
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(_SCRIPT)],
            capture_output=True,
            text=True,
            env={
                "PATH": f"{bindir}:{os.environ['PATH']}",
                "HOME": str(tmp_path),
                "MODE": "aws",
                "TARGET": _SPEC,
                "CLUSTER_SPEC": _SPEC,
                "AWS_ACCOUNT": "123456789012",
                "AWS_DEFAULT_REGION": "us-east-1",
                "ECR_REGISTRY": "123456789012.dkr.ecr.us-east-1.amazonaws.com",
                "GATEWAY_URL": "https://fangorn.example.com",
                "CONTENT_HASH_PYTHON": "py123",
                "CONTENT_HASH_UI": "ui456",
                "FANGORN_INFRA_DIR": str(infra),
                "FANGORN_REPO_ROOT": str(repo_root),
                "FANGORN_CERTS_MANIFEST": str(tmp_path / "no-certs.yaml"),
                "HELM_ARGS": str(args),
                **env,
            },
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        values = args.read_text().splitlines()
        given = [
            (flag, value)
            for flag, value in zip(values, values[1:], strict=False)
            if value.startswith("global.release=")
        ]
        assert len(given) <= 1, given
        if not given:
            return None
        flag, value = given[0]
        # A SHA of digits alone would reach the chart as a number otherwise.
        assert flag == "--set-string"
        return value.removeprefix("global.release=")

    return run


class TestTheDeployedRelease:
    def test_a_clean_checkout_deploys_its_head(self, deploy, tmp_path: Path):
        repo = _checkout(tmp_path / "repo")
        assert deploy(repo) == _git(repo, "rev-parse", "HEAD")

    def test_a_changed_tracked_file_marks_it_dirty(self, deploy, tmp_path: Path):
        repo = _checkout(tmp_path / "repo")
        (repo / "tracked.txt").write_text("two\n")
        assert deploy(repo) == f"{_git(repo, 'rev-parse', 'HEAD')}-dirty"

    def test_the_environment_wins(self, deploy, tmp_path: Path):
        repo = _checkout(tmp_path / "repo")
        assert deploy(repo, FANGORN_RELEASE="0123456789") == "0123456789"

    def test_a_copy_inside_another_repository_sets_nothing(
        self, deploy, tmp_path: Path
    ):
        copy = _checkout(tmp_path / "outer") / "synced-copy"
        copy.mkdir()
        assert deploy(copy) is None
