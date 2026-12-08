"""version.sh emits a SemVer-valid version from every git state.

The tag-less fallback used to be ``0.0.0-<short sha>``. SemVer forbids a
leading zero in an all-digit pre-release identifier, and a short sha is
sometimes exactly that (``0860788``), so ``helm package`` rejected the chart
with "version segment starts with 0" and the charts stage of ``bundle.sh``
failed on a builder with no tags. The sha is now prefixed ``g``, git-describe's
own convention, which keeps the identifier alphanumeric for every sha.

These tests build a throwaway repository so the git state under test does not
depend on this checkout's tags.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent
_VERSION_SH = _SCRIPTS / "version.sh"

# SemVer 2.0.0 pre-release identifier: alphanumeric, or numeric with no
# leading zero. A bare sha like 0860788 fails the second alternative.
_PRERELEASE_IDENT = re.compile(
    r"^(?:[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*|0|[1-9][0-9]*)$"
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # nosec B603 B607
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _version(repo: Path, *args: str) -> str:
    return subprocess.run(  # nosec B603
        [str(_VERSION_SH), *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def untagged_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "first")
    return repo


class TestTaglessFallback:
    def test_prefixes_the_sha_so_the_prerelease_is_never_all_digits(
        self, untagged_repo: Path
    ):
        sha = _git(untagged_repo, "rev-parse", "--short", "HEAD")
        version = _version(untagged_repo)
        assert version == f"0.0.0-g{sha}"
        prerelease = version.split("-", 1)[1]
        assert _PRERELEASE_IDENT.match(prerelease), (
            f"{prerelease!r} is not a valid SemVer pre-release identifier"
        )

    def test_full_mode_keeps_the_bare_sha_as_build_metadata(self, untagged_repo: Path):
        sha = _git(untagged_repo, "rev-parse", "--short", "HEAD")
        assert _version(untagged_repo, "--full") == f"0.0.0-g{sha}+{sha}"
        assert _version(untagged_repo, "--sha") == sha

    def test_an_all_digit_sha_shape_is_accepted_by_helm(self, tmp_path: Path):
        """The literal shape that broke the pipeline packages cleanly now."""
        if subprocess.run(  # nosec B603 B607
            ["helm", "version"], capture_output=True
        ).returncode:
            pytest.skip("helm not installed")
        chart = tmp_path / "c"
        chart.mkdir()
        (chart / "Chart.yaml").write_text(
            "apiVersion: v2\nname: c\nversion: 0.0.0-g0860788\n"
        )
        result = subprocess.run(  # nosec B603 B607
            ["helm", "package", str(chart), "--destination", str(tmp_path)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr


class TestTaggedDerivation:
    def test_at_a_tag_and_commits_after_it(self, untagged_repo: Path):
        _git(untagged_repo, "tag", "v0.2.3")
        assert _version(untagged_repo) == "0.2.3"
        _git(untagged_repo, "commit", "-q", "--allow-empty", "-m", "second")
        _git(untagged_repo, "commit", "-q", "--allow-empty", "-m", "third")
        assert _version(untagged_repo) == "0.2.5"

    def test_override_wins(self, untagged_repo: Path):
        result = subprocess.run(  # nosec B603
            [str(_VERSION_SH)],
            cwd=untagged_repo,
            env={"PATH": "/usr/bin:/bin", "VERSION_OVERRIDE": "9.9.9"},
            check=True,
            capture_output=True,
            text=True,
        )
        assert result.stdout.strip() == "9.9.9"
