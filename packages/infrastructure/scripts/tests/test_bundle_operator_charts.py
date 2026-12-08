"""`bundle.sh operators` fails when an operator chart cannot be pulled.

A failed operator *image* already failed the bundle, but a failed chart pull
only printed "Warning: Failed" and the stage went on to write a tarball that
looked complete. The gap surfaced later, on the disconnected host, where it
can no longer be fixed by re-pulling. Charts now fail the bundle the same way.

The stage runs for real against stub `helm`/`skopeo`/`curl`/`docker` binaries;
the one named in `FAIL_PULL` (matched against the pull arguments) fails.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._install_operators_harness import SHIP

_SCRIPTS = Path(__file__).resolve().parents[1]

# `helm pull ... -d <dir>` writes a chart into <dir>; every other verb succeeds.
_HELM_STUB = """#!/usr/bin/env bash
echo "helm $*" >> "$STUB_LOG"
if [[ "$1" == "pull" ]]; then
  [[ -n "${FAIL_PULL:-}" && "$*" == *"$FAIL_PULL"* ]] && exit 1
  while [[ $# -gt 0 ]]; do
    [[ "$1" == "-d" ]] && touch "$2/$(basename "$2")-$RANDOM.tgz"
    shift
  done
fi
exit 0
"""

_SKOPEO_STUB = """#!/usr/bin/env bash
echo "skopeo $*" >> "$STUB_LOG"
exit 0
"""

_DOCKER_STUB = """#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
exit 0
"""

# `curl -fsSL -o <file> <url>` writes <file>.
_CURL_STUB = """#!/usr/bin/env bash
echo "curl $*" >> "$STUB_LOG"
[[ -n "${FAIL_PULL:-}" && "$*" == *"$FAIL_PULL"* ]] && exit 22
while [[ $# -gt 0 ]]; do
  [[ "$1" == "-o" ]] && echo chart > "$2"
  shift
done
"""


@pytest.fixture
def stub_bin(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("helm", _HELM_STUB),
        ("skopeo", _SKOPEO_STUB),
        ("curl", _CURL_STUB),
        ("docker", _DOCKER_STUB),
    ):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    return bin_dir


def _bundle(stub_bin: Path, fail_pull: str = "") -> subprocess.CompletedProcess:
    out = stub_bin.parent / "out"
    out.mkdir(exist_ok=True)
    return subprocess.run(  # nosec B603
        [
            "bash",
            str(_SCRIPTS / "bundle.sh"),
            "operators",
            "--profile",
            "full",
            "--output-dir",
            str(out),
        ],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{stub_bin}:/usr/bin:/bin",
            "HOME": str(stub_bin.parent),
            "STUB_LOG": str(stub_bin.parent / "calls.log"),
            "FAIL_PULL": fail_pull,
            "VERSION_OVERRIDE": "1.2.3",
        },
        timeout=120,
    )


def _tarballs(stub_bin: Path) -> list[Path]:
    return list((stub_bin.parent / "out").glob("*.tar.gz"))


class TestOperatorChartPulls:
    def test_every_chart_pulled_writes_the_bundle(self, stub_bin: Path):
        """Non-vacuous: the same run succeeds when nothing fails."""
        result = _bundle(stub_bin)
        assert result.returncode == 0, result.stdout + result.stderr
        assert len(_tarballs(stub_bin)) == 1

    @pytest.mark.parametrize(
        ("fail_pull", "chart"),
        [
            ("oci://quay.io/jetstack/charts/cert-manager", "cert-manager"),
            ("bundle-external-dns/external-dns", "external-dns"),
            ("downloads.apache.org/flink", "flink-kubernetes-operator"),
        ],
        ids=["oci", "https", "url"],
    )
    def test_a_failed_chart_pull_fails_the_bundle(
        self, stub_bin: Path, fail_pull: str, chart: str
    ):
        result = _bundle(stub_bin, fail_pull)
        assert result.returncode != 0, result.stdout
        assert f"operator chart(s): {chart}" in result.stderr
        assert not _tarballs(stub_bin), "a tarball was written despite the failure"

    def test_the_https_repo_alias_is_removed_after_a_failed_pull(self, stub_bin: Path):
        _bundle(stub_bin, "bundle-external-dns/external-dns")
        calls = (stub_bin.parent / "calls.log").read_text()
        assert "helm repo remove bundle-external-dns" in calls


class TestPatchedOperatorImages:
    def test_an_image_with_a_third_party_dockerfile_is_built_then_bundled(
        self, stub_bin: Path
    ):
        """It is built on a fresh pull of the upstream image, never copied."""
        result = _bundle(stub_bin)
        assert result.returncode == 0, result.stdout + result.stderr
        calls = (stub_bin.parent / "calls.log").read_text().splitlines()
        tag = next(
            line.split("=", 1)[1]
            for line in (_SCRIPTS.parent / "operator-versions.env")
            .read_text()
            .splitlines()
            if line.startswith("POSTGRES_VERSION=")
        )
        dockerfile = f"{_SCRIPTS.parent}/docker/third-party/postgres/Dockerfile"
        (build,) = [
            c
            for c in calls
            if c.startswith("docker build") and f" -f {dockerfile} " in c
        ]
        # Built on the upstream tag, shipped under the ship tag that names it.
        ship = SHIP["postgres"]
        assert ship.startswith(f"{tag}-fangorn.")
        assert "--pull --no-cache" in build
        assert f"--build-arg BASE_IMAGE=docker.io/library/postgres:{tag}" in build
        assert build.endswith(
            f"-t fangorn-third-party/postgres:{ship} {_SCRIPTS.parents[2]}"
        )
        assert any(
            c.startswith(
                f"skopeo copy docker-daemon:fangorn-third-party/postgres:{ship} oci:"
            )
            and c.endswith(f"/images/postgres:{ship}")
            for c in calls
        )
        assert not [
            c for c in calls if f"docker://docker.io/library/postgres:{tag}" in c
        ]
