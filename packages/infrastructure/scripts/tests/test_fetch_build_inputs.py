"""fetch-build-inputs.sh keeps a recipient's build offline.

`bundle.sh images` runs it before every build. On a machine with no internet
access it must find the inputs from the source bundle and download nothing, and
it must never delete inputs it cannot fetch again.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._duckdb_extensions import (
    COMMUNITY_EXTENSIONS,
    EXTENSIONS,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = "packages/infrastructure/scripts/fetch-build-inputs.sh"
VERSION = "1.5.6"


def _curl_stub(tmp_path: Path, name: str, body: str) -> str:
    """A PATH whose curl runs ``body`` with ``$out`` its ``-o`` file, ``$url`` its URL."""
    stubs = tmp_path / name
    stubs.mkdir()
    curl = stubs / "curl"
    curl.write_text(
        "#!/bin/sh\n"
        "for arg; do\n"
        '    case "$arg" in https://*) url=$arg ;; esac\n'
        '    [ "$prev" = -o ] && out=$arg\n'
        "    prev=$arg\n"
        "done\n" + body
    )
    curl.chmod(0o755)
    return f"{stubs}:{os.environ['PATH']}"


@pytest.fixture
def offline_path(tmp_path: Path) -> str:
    """A PATH whose curl fails like a machine with no internet access."""
    return _curl_stub(
        tmp_path, "offline-bin", 'echo "curl: (6) Could not resolve host" >&2\nexit 6\n'
    )


@pytest.fixture
def dropped_path(tmp_path: Path) -> str:
    """A PATH whose curl writes part of the file, then loses the connection."""
    return _curl_stub(tmp_path, "dropped-bin", 'printf partial > "$out"\nexit 22\n')


@pytest.fixture
def online_path(tmp_path: Path) -> str:
    """A PATH whose curl serves each URL itself, gzipped, as the extension."""
    return _curl_stub(
        tmp_path,
        "online-bin",
        'echo "$url" | gzip > "$out"\n',
    )


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """The script and the duckdb pin it reads, in a scratch repo layout."""
    root = tmp_path / "repo"
    (root / SCRIPT).parent.mkdir(parents=True)
    shutil.copy(REPO_ROOT / SCRIPT, root / SCRIPT)
    (root / "src/heartwood").mkdir(parents=True)
    (root / "src/heartwood/pyproject.toml").write_text(
        f'dependencies = ["duckdb=={VERSION}"]\n'
    )
    return root


def _seed(extension_dir: Path, version: str = VERSION) -> Path:
    platform_dir = extension_dir / f"v{version}/linux_amd64"
    platform_dir.mkdir(parents=True)
    for ext in EXTENSIONS:
        (platform_dir / f"{ext}.duckdb_extension").write_bytes(b"binary")
    return platform_dir


def _fetch(checkout: Path, path: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603 B607
        ["sh", str(checkout / SCRIPT), "--platform", "linux/amd64", *args],
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": path},
    )


class TestOffline:
    def test_present_inputs_need_no_network(
        self, checkout: Path, offline_path: str, tmp_path: Path
    ):
        _seed(tmp_path / "cache")
        result = _fetch(checkout, offline_path, "--out", str(tmp_path / "cache"))
        assert result.returncode == 0, result.stderr

    def test_missing_inputs_fail_with_the_fix(
        self, checkout: Path, offline_path: str, tmp_path: Path
    ):
        result = _fetch(checkout, offline_path, "--out", str(tmp_path / "cache"))
        assert result.returncode != 0
        assert "copy packages/infrastructure/docker/build-inputs/" in result.stderr

    def test_an_interrupted_download_leaves_no_partial_file(
        self, checkout: Path, dropped_path: str, tmp_path: Path
    ):
        result = _fetch(checkout, dropped_path, "--out", str(tmp_path / "cache"))
        assert result.returncode != 0
        assert [p for p in (tmp_path / "cache").rglob("*") if p.is_file()] == []


class TestOnline:
    def test_each_extension_lands_where_the_dockerfiles_copy_it(
        self, checkout: Path, online_path: str
    ):
        result = _fetch(checkout, online_path)
        assert result.returncode == 0, result.stderr
        platform_dir = (
            checkout
            / "packages/infrastructure/docker/build-inputs/linux_amd64/duckdb-extensions"
            / f"v{VERSION}/linux_amd64"
        )
        assert sorted(p.name for p in platform_dir.iterdir()) == sorted(
            f"{ext}.duckdb_extension" for ext in EXTENSIONS
        )
        for ext in EXTENSIONS:
            host = (
                "community-extensions" if ext in COMMUNITY_EXTENSIONS else "extensions"
            )
            served = (platform_dir / f"{ext}.duckdb_extension").read_text().strip()
            assert served == (
                f"https://{host}.duckdb.org/v{VERSION}/linux_amd64/{ext}.duckdb_extension.gz"
            )


class TestPruning:
    def test_the_default_directory_drops_other_versions_only(
        self, checkout: Path, offline_path: str
    ):
        inputs = (
            checkout
            / "packages/infrastructure/docker/build-inputs/linux_amd64/duckdb-extensions"
        )
        current = _seed(inputs)
        _seed(inputs, version="0.0.1")
        result = _fetch(checkout, offline_path)
        assert result.returncode == 0, result.stderr
        assert sorted(p.name for p in inputs.iterdir()) == [f"v{VERSION}"]
        assert len(list(current.iterdir())) == len(EXTENSIONS)

    def test_a_directory_passed_with_out_is_never_pruned(
        self, checkout: Path, offline_path: str, tmp_path: Path
    ):
        _seed(tmp_path / "cache")
        _seed(tmp_path / "cache", version="0.0.1")
        result = _fetch(checkout, offline_path, "--out", str(tmp_path / "cache"))
        assert result.returncode == 0, result.stderr
        assert sorted(p.name for p in (tmp_path / "cache").iterdir()) == [
            "v0.0.1",
            f"v{VERSION}",
        ]
