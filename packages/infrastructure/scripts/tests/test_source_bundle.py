"""The source bundle delivers what docs/deployment/build-from-source.md promises.

A recipient unpacks it, clones the git bundle, keeps their own changes on a
branch, and merges each later release into them. These tests run that flow for
real against a throwaway repository built from this one, with the build inputs
stubbed so nothing is downloaded.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess  # nosec B404
import tarfile
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._duckdb_extensions import EXTENSIONS

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = "packages/infrastructure/scripts"
INPUTS = "packages/infrastructure/docker/build-inputs"
_IDENTITY = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # nosec B603 B607
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **_IDENTITY},
    ).stdout.strip()


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)


def _stub_build_inputs(repo: Path) -> None:
    pyproject = (repo / "src/heartwood/pyproject.toml").read_text()
    version = pyproject.split('"duckdb==', 1)[1].split('"', 1)[0]
    ext_dir = repo / INPUTS / f"linux_amd64/duckdb-extensions/v{version}/linux_amd64"
    ext_dir.mkdir(parents=True)
    for ext in EXTENSIONS:
        (ext_dir / f"{ext}.duckdb_extension").write_bytes(b"stub")


def _bundle_source(repo: Path, version: str, out: Path) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603 B607
        [str(repo / SCRIPTS / "bundle.sh"), "source", "--output-dir", str(out)],
        capture_output=True,
        text=True,
        env={**os.environ, **_IDENTITY, "VERSION_OVERRIDE": version},
        timeout=300,
    )


def _unpack(tarball: Path, dest: Path) -> Path:
    dest.mkdir()
    with tarfile.open(tarball) as tar:
        tar.extractall(dest, filter="data")
    return dest


@pytest.fixture(scope="module")
def _maintainer_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A full-history repository built once per module from this repo.

    HEAD plus the working-tree scripts, so it tests the code as it is now and does
    not depend on how deep CI cloned this repo.
    """
    repo = tmp_path_factory.mktemp("template") / "maintainer"
    repo.mkdir()
    archive = subprocess.run(  # nosec B603 B607
        ["git", "-C", str(REPO_ROOT), "archive", "HEAD"],
        capture_output=True,
        check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(repo, filter="data")
    _git(repo, "init", "-q")
    _commit_all(repo, "base")
    shutil.rmtree(repo / SCRIPTS)
    shutil.copytree(
        REPO_ROOT / SCRIPTS,
        repo / SCRIPTS,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "scripts", "--allow-empty")
    _stub_build_inputs(repo)
    return repo


@pytest.fixture
def maintainer(_maintainer_template: Path, tmp_path: Path) -> Path:
    """A private copy of the template, so each test can commit and tag freely."""
    return Path(
        shutil.copytree(_maintainer_template, tmp_path / "maintainer", symlinks=True)
    )


class TestSourceBundle:
    def test_recipient_clones_it_and_merges_updates_into_their_changes(
        self, maintainer: Path, tmp_path: Path
    ):
        other_platform = maintainer / INPUTS / "linux_arm64/duckdb-extensions"
        other_platform.mkdir(parents=True)
        (other_platform / "spatial.duckdb_extension").write_bytes(b"stub")
        result = _bundle_source(maintainer, "9.9.1", tmp_path / "d1")
        assert result.returncode == 0, result.stdout + result.stderr
        first = _unpack(tmp_path / "d1/fangorn-source-9.9.1.tar.gz", tmp_path / "u1")
        heads = _git(maintainer, "bundle", "list-heads", str(first / "fangorn.bundle"))
        assert heads == f"{_git(maintainer, 'rev-parse', 'HEAD')} refs/tags/v9.9.1"
        shipped = {p.parent.name for p in (first / INPUTS).rglob("*") if p.is_file()}
        assert shipped == {"linux_amd64"}, "only the bundle's platform ships"
        assert sorted(p.stem for p in (first / INPUTS).rglob("*.duckdb_extension")) == (
            sorted(EXTENSIONS)
        )

        recipient = tmp_path / "recipient"
        _git(tmp_path, "clone", "-q", str(first / "fangorn.bundle"), str(recipient))
        _git(recipient, "switch", "-qc", "local", "v9.9.1")
        (recipient / "THEIRS.md").write_text("their change\n")
        _commit_all(recipient, "their change")

        (maintainer / "OURS.md").write_text("our change\n")
        _git(maintainer, "add", "OURS.md")
        _git(maintainer, "commit", "-qm", "our release")
        assert _bundle_source(maintainer, "9.9.2", tmp_path / "d2").returncode == 0
        second = _unpack(tmp_path / "d2/fangorn-source-9.9.2.tar.gz", tmp_path / "u2")

        bundle = str(second / "fangorn.bundle")
        _git(recipient, "fetch", "-q", bundle, "refs/tags/*:refs/tags/*")
        _git(recipient, "merge", "-q", "--no-edit", "v9.9.2")

        assert (recipient / "THEIRS.md").read_text() == "their change\n"
        assert (recipient / "OURS.md").read_text() == "our change\n"

    def test_placeholder_version_fails_and_writes_nothing(
        self, maintainer: Path, tmp_path: Path
    ):
        result = _bundle_source(maintainer, "0.0.0-gdeadbee", tmp_path / "dist")
        assert result.returncode != 0
        assert "no real version" in result.stderr
        assert not list((tmp_path / "dist").glob("*.tar.gz"))

    def test_shallow_clone_fails_and_writes_nothing(
        self, maintainer: Path, tmp_path: Path
    ):
        """A bundle of a shallow clone lacks history and cannot be cloned."""
        shallow = tmp_path / "shallow"
        _git(
            tmp_path,
            "clone",
            "-q",
            "--depth",
            "1",
            f"file://{maintainer}",
            str(shallow),
        )
        _stub_build_inputs(shallow)
        result = _bundle_source(shallow, "9.9.1", tmp_path / "dist")
        assert result.returncode != 0
        assert "shallow clone" in result.stderr
        assert not list((tmp_path / "dist").glob("*.tar.gz"))

    def test_a_tag_on_another_commit_fails_and_writes_nothing(
        self, maintainer: Path, tmp_path: Path
    ):
        _git(maintainer, "tag", "v9.9.1")
        (maintainer / "OURS.md").write_text("later\n")
        _git(maintainer, "add", "OURS.md")
        _git(maintainer, "commit", "-qm", "later")
        result = _bundle_source(maintainer, "9.9.1", tmp_path / "dist")
        assert result.returncode != 0
        assert "exists on another commit" in result.stderr
        assert not list((tmp_path / "dist").glob("*.tar.gz"))

    def test_uncommitted_changes_fail_and_write_nothing(
        self, maintainer: Path, tmp_path: Path
    ):
        (maintainer / "README.md").write_text("edited, not committed\n")
        result = _bundle_source(maintainer, "9.9.1", tmp_path / "dist")
        assert result.returncode != 0
        assert "uncommitted changes" in result.stderr
        assert not list((tmp_path / "dist").glob("*.tar.gz"))
