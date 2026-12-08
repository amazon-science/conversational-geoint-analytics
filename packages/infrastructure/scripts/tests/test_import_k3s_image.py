"""The k3s image import that `make build` runs after every dev/prod image build.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

``import-k3s-image.sh`` copies a freshly built Docker image into the local k3s
node's image store. What it must do depends on the node's container runtime:

- ``docker://`` (k3s ``--docker``): the node runs containers from Docker's own
  image store, so the build already made the image visible. There is no
  containerd socket to import into; the script says so and skips.
- ``containerd://``: the image must be piped into ``k3s ctr images import``. If
  that (or ``docker save``) fails, the node keeps running the stale image, so
  the build must fail rather than report the image imported.
- anything else (no nodes, unreachable cluster, unknown runtime): it cannot
  tell, so it fails closed and names the IMPORT_TO_K3S override.

docker, kubectl, sudo and k3s are stubs on PATH; nothing touches a real
cluster. The stub ``sudo`` resolves its command by basename from the stub
directory, so even an absolute ``/usr/local/bin/k3s`` never reaches the host's
real k3s. The last class drives ``make build-flink-dev`` itself, proving the
Makefile's exit status follows the import's.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl

_SCRIPTS = Path(__file__).resolve().parents[1]
_REPO = _SCRIPTS.parents[2]
_SCRIPT = _SCRIPTS / "import-k3s-image.sh"
_MAKEFILE = _REPO / "Makefile"
_SYSTEM_PATH = "/usr/bin:/bin"
_IMAGE = "fangorn-flink:dev"
_CONTAINERD = "containerd://2.1.4-k3s1"
_DOCKER = "docker://28.3.2"

_DOCKER_STUB = r"""#!/usr/bin/env bash
printf 'docker %s\n' "$*" >> "$STUB_LOG"
if [[ "$1" == "save" ]]; then
    [[ "${FAKE_DOCKER_SAVE_FAIL:-false}" == "true" ]] && { echo "no such image" >&2; exit 1; }
    printf 'IMAGE-TARBALL'
fi
exit 0
"""

# Runs its command from the stub directory by basename, never the host binary.
_SUDO_STUB = r"""#!/usr/bin/env bash
printf 'sudo %s\n' "$*" >> "$STUB_LOG"
cmd="$(basename "$1")"
shift
exec "$STUB_BIN/$cmd" "$@"
"""

_K3S_STUB = r"""#!/usr/bin/env bash
printf 'k3s %s\n' "$*" >> "$STUB_LOG"
stdin="$(cat)"
printf 'k3s stdin %s\n' "$stdin" >> "$STUB_LOG"
if [[ "${FAKE_K3S_IMPORT_FAIL:-false}" == "true" ]]; then
    echo 'ctr: failed to dial "/run/k3s/containerd/containerd.sock": no such file' >&2
    exit 1
fi
echo "unpacking docker.io/library/fangorn-flink:dev...done"
"""


@pytest.fixture
def stub_bin(tmp_path: Path) -> Path:
    """A directory of docker/kubectl/sudo/k3s stubs."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    install_fake_kubectl(bindir)
    for name, body in (
        ("docker", _DOCKER_STUB),
        ("sudo", _SUDO_STUB),
        ("k3s", _K3S_STUB),
    ):
        path = bindir / name
        path.write_text(body)
        path.chmod(0o755)
    return bindir


def _env(stub_bin: Path, **overrides: str) -> dict[str, str]:
    env = {
        "PATH": f"{stub_bin}:{_SYSTEM_PATH}",
        "HOME": str(stub_bin.parent),
        "STUB_BIN": str(stub_bin),
        "STUB_LOG": str(stub_bin.parent / "calls.log"),
    }
    env.update(overrides)
    return env


def _calls(stub_bin: Path) -> str:
    log = stub_bin.parent / "calls.log"
    return log.read_text() if log.exists() else ""


def _run(stub_bin: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        ["bash", str(_SCRIPT), _IMAGE],
        env=_env(stub_bin, **env),
        capture_output=True,
        text=True,
        check=False,
    )


class TestDockerRuntime:
    def test_skips_import_with_message(self, stub_bin: Path) -> None:
        result = _run(
            stub_bin, IMPORT_TO_K3S="true", FAKE_KUBE_CONTAINER_RUNTIME=_DOCKER
        )

        assert result.returncode == 0, result.stderr
        assert "Docker runtime" in result.stdout
        assert "imported" not in result.stdout
        calls = _calls(stub_bin)
        assert "docker save" not in calls
        assert "sudo" not in calls
        assert "k3s" not in calls


class TestContainerdRuntime:
    def test_pipes_docker_save_into_ctr_import(self, stub_bin: Path) -> None:
        result = _run(
            stub_bin, IMPORT_TO_K3S="true", FAKE_KUBE_CONTAINER_RUNTIME=_CONTAINERD
        )

        assert result.returncode == 0, result.stderr
        assert f"✓ {_IMAGE} imported to k3s" in result.stdout
        calls = _calls(stub_bin)
        assert f"docker save {_IMAGE}" in calls
        assert "k3s ctr images import -" in calls
        assert "k3s stdin IMAGE-TARBALL" in calls

    def test_failed_import_fails(self, stub_bin: Path) -> None:
        result = _run(
            stub_bin,
            IMPORT_TO_K3S="true",
            FAKE_KUBE_CONTAINER_RUNTIME=_CONTAINERD,
            FAKE_K3S_IMPORT_FAIL="true",
        )

        assert result.returncode != 0
        assert "imported to k3s" not in result.stdout
        assert f"failed to import {_IMAGE}" in result.stderr

    def test_failed_docker_save_fails(self, stub_bin: Path) -> None:
        result = _run(
            stub_bin,
            IMPORT_TO_K3S="true",
            FAKE_KUBE_CONTAINER_RUNTIME=_CONTAINERD,
            FAKE_DOCKER_SAVE_FAIL="true",
        )

        assert result.returncode != 0
        assert "imported to k3s" not in result.stdout


class TestUndeterminedRuntime:
    @pytest.mark.parametrize(
        "env",
        [
            {"FAKE_KUBE_CONTAINER_RUNTIME": ""},
            {"FAKE_KUBE_CONTAINER_RUNTIME": "cri-o://1.30.0"},
            {"FAKE_KUBE_CONTAINER_RUNTIME": f"{_CONTAINERD} {_DOCKER}"},
            {"FAKE_KUBE_UNREACHABLE": "true"},
        ],
        ids=["no-nodes", "unknown-runtime", "mixed-runtimes", "unreachable"],
    )
    def test_fails_closed(self, stub_bin: Path, env: dict[str, str]) -> None:
        result = _run(stub_bin, IMPORT_TO_K3S="true", **env)

        assert result.returncode != 0
        assert "IMPORT_TO_K3S=false" in result.stderr
        assert "imported to k3s" not in result.stdout
        assert "docker save" not in _calls(stub_bin)


class TestImportDisabled:
    @pytest.mark.parametrize("value", ["false", ""])
    def test_skips_without_touching_cluster(self, stub_bin: Path, value: str) -> None:
        result = _run(stub_bin, IMPORT_TO_K3S=value)

        assert result.returncode == 0, result.stderr
        assert f"Skipping k3s import for {_IMAGE}" in result.stdout
        assert _calls(stub_bin) == ""


class TestMakeBuild:
    """`make build-flink-dev` (a build target with no prerequisites) end to end."""

    def _make(self, stub_bin: Path, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # nosec B603 B607
            ["make", "-f", str(_MAKEFILE), "build-flink-dev", "IMPORT_TO_K3S=true"],
            cwd=_REPO,
            env={**_env(stub_bin, **env), "MAKEFLAGS": ""},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_failed_containerd_import_fails_make(self, stub_bin: Path) -> None:
        result = self._make(
            stub_bin,
            FAKE_KUBE_CONTAINER_RUNTIME=_CONTAINERD,
            FAKE_K3S_IMPORT_FAIL="true",
        )

        assert result.returncode != 0, result.stdout
        assert "imported to k3s" not in result.stdout

    def test_docker_runtime_build_succeeds_without_import(self, stub_bin: Path) -> None:
        result = self._make(stub_bin, FAKE_KUBE_CONTAINER_RUNTIME=_DOCKER)

        assert result.returncode == 0, result.stdout + result.stderr
        assert "Docker runtime" in result.stdout
        assert "k3s ctr" not in _calls(stub_bin)

    def test_successful_containerd_import(self, stub_bin: Path) -> None:
        result = self._make(stub_bin, FAKE_KUBE_CONTAINER_RUNTIME=_CONTAINERD)

        assert result.returncode == 0, result.stdout + result.stderr
        assert f"✓ {_IMAGE} imported to k3s" in result.stdout


def test_script_is_executable() -> None:
    assert os.access(_SCRIPT, os.X_OK)
