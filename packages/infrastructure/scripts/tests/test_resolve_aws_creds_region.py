"""resolve-aws-creds.sh finds the region for a profile source where it is set.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

``make refresh-creds SOURCE=<profile>`` used to fail with "no AWS region
resolved" although ``.env`` set ``AWS_DEFAULT_REGION``: for a profile source the
resolver looked at the profile's ``region`` and then the shell, never ``.env``.
It now looks, in order, at the shell (``AWS_REGION``, then
``AWS_DEFAULT_REGION``), ``.env``, and the profile's own ``region``. There is
no default; when nothing is set the error names all three places.

The script is copied into a throwaway repo layout so its ``.env`` is a temp
file, and ``aws`` is a stub on ``PATH`` — no real AWS call is made.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_RESOLVER = _SCRIPTS / "resolve-aws-creds.sh"
_PROFILE = "dev-profile"

# Answers the two calls resolve_profile makes. FAKE_AWS_PROFILE_REGION unset
# means the profile has no region, which `aws configure get` reports as exit 1.
_FAKE_AWS = """#!/usr/bin/env bash
if [[ "$1 $2" == "configure export-credentials" ]]; then
    echo '{"Version":1,"AccessKeyId":"AKIAPROFILE","SecretAccessKey":"profile-secret","SessionToken":"profile-token"}'
    exit 0
fi
if [[ "$1 $2 $3" == "configure get region" ]]; then
    [[ -n "${FAKE_AWS_PROFILE_REGION:-}" ]] || exit 1
    echo "$FAKE_AWS_PROFILE_REGION"
    exit 0
fi
echo "unexpected aws call: $*" >&2
exit 2
"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    scripts = tmp_path / "repo" / "packages" / "infrastructure" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(_RESOLVER, scripts / _RESOLVER.name)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_aws = bin_dir / "aws"
    fake_aws.write_text(_FAKE_AWS)
    fake_aws.chmod(0o755)
    return tmp_path / "repo"


def _write_env(repo: Path, *lines: str) -> None:
    (repo / ".env").write_text("\n".join(lines) + "\n")


def _resolve(
    repo: Path,
    *,
    shell: dict[str, str] | None = None,
    profile_region: str | None = None,
) -> subprocess.CompletedProcess[str]:
    bin_dir = repo.parent / "bin"
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(repo.parent),
    }
    if profile_region is not None:
        env["FAKE_AWS_PROFILE_REGION"] = profile_region
    env.update(shell or {})
    return subprocess.run(  # nosec B603
        [
            str(repo / "packages/infrastructure/scripts/resolve-aws-creds.sh"),
            "--source",
            _PROFILE,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _exported_region(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 0, result.stderr
    lines = [
        line
        for line in result.stdout.splitlines()
        if line.startswith("export AWS_DEFAULT_REGION=")
    ]
    assert len(lines) == 1, result.stdout
    return lines[0].split("=", 1)[1].strip("'")


class TestProfileRegionResolution:
    def test_region_comes_from_env_file_when_shell_and_profile_have_none(
        self, repo: Path
    ):
        _write_env(repo, "AWS_DEFAULT_REGION=eu-west-2")
        assert _exported_region(_resolve(repo)) == "eu-west-2"

    def test_env_file_region_beats_the_profile_region(self, repo: Path):
        _write_env(repo, "AWS_DEFAULT_REGION=eu-west-2")
        result = _resolve(repo, profile_region="ap-southeast-2")
        assert _exported_region(result) == "eu-west-2"

    def test_shell_default_region_beats_env_file_and_profile(self, repo: Path):
        _write_env(repo, "AWS_DEFAULT_REGION=eu-west-2")
        result = _resolve(
            repo,
            shell={"AWS_DEFAULT_REGION": "us-west-2"},
            profile_region="ap-southeast-2",
        )
        assert _exported_region(result) == "us-west-2"

    def test_shell_aws_region_beats_shell_default_region(self, repo: Path):
        _write_env(repo, "AWS_DEFAULT_REGION=eu-west-2")
        result = _resolve(
            repo, shell={"AWS_REGION": "ca-central-1", "AWS_DEFAULT_REGION": "x"}
        )
        assert _exported_region(result) == "ca-central-1"

    def test_profile_region_is_the_last_resort(self, repo: Path):
        _write_env(repo, "S3_BUCKET=b")
        result = _resolve(repo, profile_region="ap-southeast-2")
        assert _exported_region(result) == "ap-southeast-2"

    def test_profile_region_used_when_there_is_no_env_file(self, repo: Path):
        result = _resolve(repo, profile_region="ap-southeast-2")
        assert _exported_region(result) == "ap-southeast-2"

    def test_env_file_credentials_never_replace_the_profile_credentials(
        self, repo: Path
    ):
        _write_env(
            repo,
            "AWS_ACCESS_KEY_ID=AKIASTALE",
            "AWS_SECRET_ACCESS_KEY=stale-secret",
            "AWS_DEFAULT_REGION=eu-west-2",
        )
        result = _resolve(repo)
        assert result.returncode == 0, result.stderr
        assert "export AWS_ACCESS_KEY_ID='AKIAPROFILE'" in result.stdout
        assert "AKIASTALE" not in result.stdout

    def test_no_region_anywhere_fails_naming_all_three_places(self, repo: Path):
        _write_env(repo, "S3_BUCKET=b")
        result = _resolve(repo)
        assert result.returncode != 0
        assert "export AWS_DEFAULT_REGION" not in result.stdout
        assert "shell" in result.stderr
        assert "AWS_REGION" in result.stderr
        assert ".env" in result.stderr
        assert f"region' on profile '{_PROFILE}'" in result.stderr
