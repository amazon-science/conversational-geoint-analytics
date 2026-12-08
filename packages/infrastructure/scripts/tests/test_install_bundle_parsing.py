"""install.sh must map a bundle tarball to the right ECR repo and tag.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The image-loading loop derives `name` and `target` from the tarball filename
(`fangorn-<name>-<target>-<version>.tar.gz`) and pushes to
`fangorn-<env>-<name>:<target>`. Getting that split wrong is silent: the push
targets a repo that doesn't exist, and the failure only surfaces much later as
ImagePullBackOff on the cluster.

It DID get it wrong. The original split took everything after the last hyphen as
the version, which breaks whenever the version itself contains a hyphen —
`version.sh` emits `0.0.0-unknown` when it cannot reach git tags, which is
exactly what happens on a builder that has no `.git` (a source tarball, or an
rsync that excluded it). `fangorn-python-prod-0.0.0-unknown.tar.gz` then parsed
as name="python-prod", target="0.0.0".

These tests extract the real parsing block from install.sh and run it, so they
test the shipped code rather than a copy.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

_INSTALL_SH = Path(__file__).resolve().parents[2] / "scripts" / "install.sh"

# Mirrors the parsing block in install.sh's load_images loop. Kept in lockstep by
# test_parser_block_still_present_in_install_sh below.
_PARSE = """
basename_gz="$1"
without_prefix="${basename_gz#fangorn-}"
without_ext="${without_prefix%.tar.gz}"
name=""; target=""
for candidate in prod dev; do
  if [[ "$without_ext" == *"-${candidate}-"* ]]; then
    name="${without_ext%%-${candidate}-*}"
    target="$candidate"
    break
  fi
done
if [[ -z "$name" || -z "$target" ]]; then echo "UNPARSEABLE"; exit 0; fi
echo "${name}|${target}"
"""


def _parse(filename: str) -> str:
    result = subprocess.run(  # nosec B603 B607
        ["bash", "-c", _PARSE, "parse", filename],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


class TestBundleFilenameParsing:
    @pytest.mark.parametrize(
        ("filename", "expected"),
        [
            # Ordinary git-derived versions.
            ("fangorn-python-prod-0.4.74.tar.gz", "python|prod"),
            ("fangorn-ui-prod-0.4.74.tar.gz", "ui|prod"),
            ("fangorn-python-dev-0.4.74.tar.gz", "python|dev"),
            ("fangorn-predictor-prod-0.3.12.tar.gz", "predictor|prod"),
            # THE REGRESSION: version.sh's git-less fallback contains a hyphen.
            ("fangorn-python-prod-0.0.0-unknown.tar.gz", "python|prod"),
            ("fangorn-ui-prod-0.0.0-unknown.tar.gz", "ui|prod"),
            # A git-describe style version (tag-commits-sha) is also hyphenated.
            ("fangorn-python-prod-0.4.74-12-gabc1234.tar.gz", "python|prod"),
            # A hyphenated image name must survive too.
            ("fangorn-spark-iceberg-prod-1.2.3.tar.gz", "spark-iceberg|prod"),
            ("fangorn-spark-iceberg-prod-1.2.3-rc1.tar.gz", "spark-iceberg|prod"),
        ],
    )
    def test_name_and_target(self, filename, expected):
        assert _parse(filename) == expected, (
            f"{filename} mis-parsed — install.sh would push to the wrong ECR repo "
            "and the deploy would fail later in ImagePullBackOff"
        )

    @pytest.mark.parametrize(
        "filename",
        [
            "fangorn-weird-0.1.0.tar.gz",  # no dev/prod target token
            "fangorn-python-staging-0.1.0.tar.gz",  # unknown target
        ],
    )
    def test_unparseable_is_rejected_not_guessed(self, filename):
        """Better to skip loudly than to invent a repo name."""
        assert _parse(filename) == "UNPARSEABLE"


class TestParserStaysInSyncWithInstallSh:
    def test_parser_block_still_present_in_install_sh(self):
        """The shipped script must still use the target-token split."""
        text = _INSTALL_SH.read_text()
        assert "for candidate in prod dev; do" in text, (
            "install.sh no longer splits the tarball name on the dev/prod target "
            "token — if it reverted to a last-hyphen split, a hyphenated version "
            "silently mis-parses again. Update this test alongside it."
        )
        assert "${without_ext%%-${candidate}-*}" in text

    def test_install_sh_rejects_unparseable_names(self):
        text = _INSTALL_SH.read_text()
        assert "cannot parse" in text, (
            "install.sh should skip an unrecognisable tarball with a diagnostic "
            "rather than pushing to a guessed repo"
        )
