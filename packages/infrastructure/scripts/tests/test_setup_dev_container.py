"""setup.sh must hand AWS credentials to the user the dev image runs as.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The fangorn-dev image runs as a non-root user, so credentials mounted under
/root are invisible to the AWS CLI inside the container and every AWS call
fails as if no credentials were given. The mount target has to follow the HOME
the image declares, and when that user cannot read the mounted file (a 0600
file owned by another uid) setup.sh has to stop and say so rather than start a
container whose every AWS call fails.
"""

from __future__ import annotations

import stat
import subprocess  # nosec B404
from pathlib import Path

import pytest

_SETUP = Path(__file__).resolve().parents[1] / "setup.sh"
_DOCKERFILE = Path(__file__).resolve().parents[2] / "docker" / "dev" / "Dockerfile"


def _image_home() -> str:
    """The HOME the dev image declares, read from its Dockerfile."""
    homes = [
        line.split("=", 1)[1].strip().strip('"')
        for line in _DOCKERFILE.read_text().splitlines()
        if line.startswith("ENV HOME=")
    ]
    assert homes, "docker/dev/Dockerfile no longer sets ENV HOME"
    return homes[-1]


@pytest.fixture
def stub_docker(tmp_path: Path) -> Path:
    """A `docker` that reports the image's HOME, answers the credentials
    readability probe, and records the container `docker run`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    record = tmp_path / "docker-run"
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        'case "$1 $2" in\n'
        '  "image inspect")\n'
        '    if [[ "$3" == "-f" ]]; then\n'
        '      printf "PATH=/usr/bin\\n"\n'
        '      [[ -n "${STUB_NO_HOME:-}" ]] ||\n'
        f'        printf "HOME=%s\\n" "{_image_home()}"\n'
        "    fi\n"
        "    exit 0 ;;\n"
        '  "container inspect") exit 1 ;;\n'
        "esac\n"
        'if [[ "$1" == "run" && " $* " == *" --entrypoint sh "* ]]; then\n'
        '  if [[ -n "${STUB_UNREADABLE:-}" ]]; then echo 1000; exit 1; fi\n'
        "  exit 0\n"
        "fi\n"
        f'if [[ "$1" == "run" ]]; then printf "%s\\n" "$@" > "{record}"; fi\n'
    )
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    return bin_dir


@pytest.fixture
def aws_files(tmp_path: Path) -> tuple[Path, Path]:
    aws_dir = tmp_path / "host-aws"
    aws_dir.mkdir()
    credentials = aws_dir / "credentials"
    config = aws_dir / "config"
    credentials.write_text("[default]\n")
    config.write_text("[default]\n")
    return credentials, config


def _setup(
    stub_docker: Path,
    tmp_path: Path,
    aws_files: tuple[Path, Path],
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    credentials, config = aws_files
    return subprocess.run(  # nosec B603 B607
        ["bash", str(_SETUP), "--detach", "--region", "us-east-1"],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{stub_docker}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "AWS_SHARED_CREDENTIALS_FILE": str(credentials),
            "AWS_CONFIG_FILE": str(config),
            **(env or {}),
        },
        cwd=str(tmp_path),
        check=False,
    )


def _run_setup(
    stub_docker: Path, tmp_path: Path, aws_files: tuple[Path, Path]
) -> list[str]:
    result = _setup(stub_docker, tmp_path, aws_files)
    assert result.returncode == 0, result.stderr
    return (tmp_path / "docker-run").read_text().splitlines()


class TestSetupCredentialMounts:
    def test_credentials_mount_into_the_image_users_home(
        self, stub_docker: Path, tmp_path: Path, aws_files: tuple[Path, Path]
    ) -> None:
        run_args = _run_setup(stub_docker, tmp_path, aws_files)
        credentials, config = aws_files
        home = _image_home()

        assert f"{credentials}:{home}/.aws/credentials:ro" in run_args
        assert f"{config}:{home}/.aws/config:ro" in run_args

    def test_nothing_mounts_under_root(
        self, stub_docker: Path, tmp_path: Path, aws_files: tuple[Path, Path]
    ) -> None:
        run_args = _run_setup(stub_docker, tmp_path, aws_files)

        assert not [arg for arg in run_args if ":/root/" in arg]

    def test_an_image_without_home_stops_before_running(
        self, stub_docker: Path, tmp_path: Path, aws_files: tuple[Path, Path]
    ) -> None:
        result = _setup(stub_docker, tmp_path, aws_files, {"STUB_NO_HOME": "1"})

        assert result.returncode != 0
        assert "declares no HOME" in result.stderr
        assert not (tmp_path / "docker-run").exists()

    def test_credentials_the_container_user_cannot_read_stop_before_running(
        self, stub_docker: Path, tmp_path: Path, aws_files: tuple[Path, Path]
    ) -> None:
        result = _setup(stub_docker, tmp_path, aws_files, {"STUB_UNREADABLE": "1"})

        assert result.returncode != 0
        assert f"uid 1000 and cannot read {aws_files[0]}" in result.stderr
        assert "AWS_ACCESS_KEY_ID" in result.stderr
        assert not (tmp_path / "docker-run").exists()
