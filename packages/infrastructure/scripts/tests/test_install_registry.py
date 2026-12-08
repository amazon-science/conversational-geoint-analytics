"""install.sh pushes a bundle to ECR by default, or to any registry it is given.

An air-gapped site that pulls from Artifactory needs the bundle loaded there.
With `--registry <host>` naming a registry that is not ECR, install.sh must make
no aws calls at all (no ECR login, no repository checks) and push every image
and chart to that registry using the logins the operator already made. With no
registry given, the ECR path must behave exactly as before.

The script runs for real against a small synthetic bundle, with aws, docker,
helm and skopeo replaced by stubs on PATH that record each call.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404
import tarfile
from pathlib import Path

import pytest

_INSTALL_SH = Path(__file__).resolve().parents[1] / "install.sh"
_ENV = "prod"
_ACCOUNT = "123456789012"
_ECR = f"{_ACCOUNT}.dkr.ecr.us-east-1.amazonaws.com"
_ARTIFACTORY = "artifactory.example.com/fangorn"
_ECR_HOSTS = (
    _ECR,
    f"{_ACCOUNT}.dkr.ecr-fips.us-gov-west-1.amazonaws.com",
    f"{_ACCOUNT}.dkr-ecr.us-east-1.on.aws",
    f"{_ACCOUNT}.dkr-ecr-fips.us-east-1.on.aws",
)

_STUB = """#!/bin/sh
echo "$(basename "$0") $*" >> "$STUB_LOG"
case "$(basename "$0") $1 $2" in
  "aws sts get-caller-identity"*) echo {account} ;;
  "aws ecr get-login-password"*) echo ecr-token ;;
  "helm show chart"*) echo "name: fangorn" ;;
esac
cat > /dev/null
exit 0
""".replace("{account}", _ACCOUNT)


def _tar(path: Path, files: dict[str, bytes]) -> None:
    src = path.parent / f"{path.name}.src"
    for rel, content in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(content)
    with tarfile.open(path, "w:gz") as tar:
        for child in src.iterdir():
            tar.add(child, arcname=child.name)
    shutil.rmtree(src)


@pytest.fixture
def bundle_dir(tmp_path: Path) -> Path:
    bundles = tmp_path / "bundles"
    bundles.mkdir()
    manifest = {"images": {"cert-manager": {"ecr_repo": "jetstack/cert-manager"}}}
    index = {
        "manifests": [{"annotations": {"org.opencontainers.image.ref.name": "v1"}}]
    }
    _tar(
        bundles / "fangorn-operators-1.0.tar.gz",
        {
            "manifest.json": json.dumps(manifest).encode(),
            "images/cert-manager/index.json": json.dumps(index).encode(),
            "charts/cert-manager-1.0.tgz": b"chart",
        },
    )
    _tar(bundles / "fangorn-charts-prod-1.0.tar.gz", {"charts/fangorn-0.1.0.tgz": b"c"})
    return bundles


@pytest.fixture
def stub_bin(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("aws", "docker", "helm", "skopeo"):
        stub = bin_dir / tool
        stub.write_text(_STUB)
        stub.chmod(0o755)
    return bin_dir


_EXTRACT_DIR = re.compile(r"([\s:])/\S+?/(?=images/|charts/)")


def _run_install(
    bundle_dir: Path, stub_bin: Path, *args: str, env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run install.sh; the process and its tool calls, bundle paths normalised."""
    log = bundle_dir.parent / "calls.log"
    log.touch()
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(_INSTALL_SH), _ENV, *args, "--bundle-dir", str(bundle_dir)],
        input="",
        capture_output=True,
        text=True,
        env={
            "PATH": f"{stub_bin}:{os.environ['PATH']}",
            "HOME": str(bundle_dir.parent),
            "STUB_LOG": str(log),
            "AWS_REGION": "us-east-1",
            **(env or {}),
        },
        timeout=120,
    )
    calls = log.read_text().splitlines()
    return result, [_EXTRACT_DIR.sub(r"\1<bundle>/", c) for c in calls]


def _install(
    bundle_dir: Path, stub_bin: Path, *args: str, env: dict[str, str] | None = None
) -> list[str]:
    result, calls = _run_install(bundle_dir, stub_bin, *args, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    return calls


_STAGES = ("operators", "charts")


def _grouped(calls: list[str], steps: list[list[str]]) -> list[list[str]]:
    """Split calls into the steps' sizes, ignoring order within a step.

    The two sides of a shell pipe start together, so their log order is not
    defined; only the order between steps is.
    """
    groups, start = [], 0
    for step in steps:
        groups.append(sorted(calls[start : start + len(step)]))
        start += len(step)
    return groups + ([calls[start:]] if calls[start:] else [])


class TestAnotherRegistry:
    def test_makes_no_aws_calls(self, bundle_dir: Path, stub_bin: Path) -> None:
        calls = _install(bundle_dir, stub_bin, *_STAGES, "--registry", _ARTIFACTORY)
        assert not [c for c in calls if c.startswith("aws ")], calls

    def test_does_not_log_in(self, bundle_dir: Path, stub_bin: Path) -> None:
        calls = _install(bundle_dir, stub_bin, *_STAGES, "--registry", _ARTIFACTORY)
        assert not [c for c in calls if " login" in c], calls

    def test_pushes_everything_to_that_registry(
        self, bundle_dir: Path, stub_bin: Path
    ) -> None:
        calls = _install(bundle_dir, stub_bin, *_STAGES, "--registry", _ARTIFACTORY)
        image = f"docker://{_ARTIFACTORY}/fangorn-{_ENV}/jetstack/cert-manager:v1"
        helm_repo = f"oci://{_ARTIFACTORY}/fangorn-{_ENV}-helm"
        skopeo = [c for c in calls if c.startswith("skopeo copy")]
        assert len(skopeo) == 1 and skopeo[0].endswith(image), calls
        assert "--dest-creds" not in skopeo[0]
        pushes = [c for c in calls if c.startswith("helm push")]
        assert len(pushes) == 2, calls
        assert all(c.endswith(helm_repo) for c in pushes), pushes

    def test_ecr_registry_variable_naming_another_registry_counts_too(
        self, bundle_dir: Path, stub_bin: Path
    ) -> None:
        calls = _install(
            bundle_dir, stub_bin, *_STAGES, env={"ECR_REGISTRY": _ARTIFACTORY}
        )
        assert not [c for c in calls if c.startswith("aws ")], calls

    def test_needs_no_region(self, bundle_dir: Path, stub_bin: Path) -> None:
        calls = _install(
            bundle_dir,
            stub_bin,
            *_STAGES,
            "--registry",
            _ARTIFACTORY,
            env={"AWS_REGION": ""},
        )
        assert not [c for c in calls if c.startswith("aws ")], calls

    def test_next_steps_install_the_operators_from_the_same_registry(
        self, bundle_dir: Path, stub_bin: Path
    ) -> None:
        result, _ = _run_install(
            bundle_dir, stub_bin, *_STAGES, "--registry", _ARTIFACTORY
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "scripts/deploy-aws.sh" not in result.stdout
        assert f"global.imageRegistry: {_ARTIFACTORY}/fangorn-{_ENV}\n" in result.stdout
        assert (
            "\n    MODE=local bash packages/infrastructure/scripts/install-operators.sh"
            in (result.stdout)
        )
        assert "docs/deployment/own-cluster.md" in result.stdout


class TestEcrDefault:
    def test_logs_in_checks_repos_and_pushes_with_a_token(
        self, bundle_dir: Path, stub_bin: Path
    ) -> None:
        calls = _install(bundle_dir, stub_bin, *_STAGES)
        token = "aws ecr get-login-password --region us-east-1"
        steps = [
            ["aws sts get-caller-identity --query Account --output text"],
            [token, f"docker login --username AWS --password-stdin {_ECR}"],
            [token, f"helm registry login --username AWS --password-stdin {_ECR}"],
            [token],
            [
                "aws ecr describe-repositories --region us-east-1 "
                f"--repository-names fangorn-{_ENV}/jetstack/cert-manager"
            ],
            [
                "skopeo copy --all --dest-creds AWS:ecr-token "
                "oci:<bundle>/images/cert-manager/:v1 "
                f"docker://{_ECR}/fangorn-{_ENV}/jetstack/cert-manager:v1"
            ],
            [
                "helm push <bundle>/charts/cert-manager-1.0.tgz "
                f"oci://{_ECR}/fangorn-{_ENV}-helm"
            ],
            ["helm show chart <bundle>/charts/fangorn-0.1.0.tgz"],
            [
                "aws ecr describe-repositories --region us-east-1 "
                f"--repository-names fangorn-{_ENV}-helm/fangorn"
            ],
            [
                "helm push <bundle>/charts/fangorn-0.1.0.tgz "
                f"oci://{_ECR}/fangorn-{_ENV}-helm"
            ],
        ]
        assert _grouped(calls, steps) == [sorted(step) for step in steps], calls

    @pytest.mark.parametrize("host", _ECR_HOSTS)
    @pytest.mark.parametrize("source", ["--registry", "ECR_REGISTRY"])
    def test_every_ecr_endpoint_is_still_ecr(
        self, bundle_dir: Path, stub_bin: Path, host: str, source: str
    ) -> None:
        if source == "--registry":
            calls = _install(bundle_dir, stub_bin, *_STAGES, "--registry", host)
        else:
            calls = _install(bundle_dir, stub_bin, *_STAGES, env={source: host})
        assert f"docker login --username AWS --password-stdin {host}" in calls
        assert any("--dest-creds AWS:ecr-token" in c for c in calls), calls

    def test_an_ecr_registry_still_needs_a_region(
        self, bundle_dir: Path, stub_bin: Path
    ) -> None:
        result, calls = _run_install(
            bundle_dir,
            stub_bin,
            *_STAGES,
            "--registry",
            _ECR_HOSTS[1],
            env={"AWS_REGION": ""},
        )
        assert result.returncode != 0
        assert "AWS_REGION is required" in result.stderr
        assert not calls


def _bash_major() -> int:
    out = subprocess.run(  # nosec B603 B607
        ["bash", "-c", "echo ${BASH_VERSINFO[0]}"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return int(out.stdout.strip() or 0)


@pytest.mark.skipif(_bash_major() < 4, reason="the images stage uses mapfile (bash 4)")
class TestImagesStage:
    def test_an_env_named_prod_loads_only_image_bundles(
        self, bundle_dir: Path, stub_bin: Path
    ) -> None:
        with tarfile.open(bundle_dir / "fangorn-python-prod-1.0.tar.gz", "w:gz"):
            pass
        calls = _install(bundle_dir, stub_bin, "images")
        assert [c for c in calls if c.startswith("docker load")] == ["docker load"]
        assert [c for c in calls if c.startswith("docker push")] == [
            f"docker push {_ECR}/fangorn-{_ENV}-python:prod",
            f"docker push {_ECR}/fangorn-{_ENV}-python:latest",
            f"docker push {_ECR}/fangorn-{_ENV}-python:1.0",
        ], calls

    def test_first_party_images_go_to_another_registry(
        self, bundle_dir: Path, stub_bin: Path
    ) -> None:
        with tarfile.open(bundle_dir / "fangorn-python-prod-1.0.tar.gz", "w:gz"):
            pass
        calls = _install(bundle_dir, stub_bin, "images", "--registry", _ARTIFACTORY)
        assert [c for c in calls if c.startswith("docker push")] == [
            f"docker push {_ARTIFACTORY}/fangorn-{_ENV}-python:prod",
            f"docker push {_ARTIFACTORY}/fangorn-{_ENV}-python:latest",
            f"docker push {_ARTIFACTORY}/fangorn-{_ENV}-python:1.0",
        ], calls

    def test_the_release_version_keeps_its_own_hyphens(
        self, bundle_dir: Path, stub_bin: Path
    ) -> None:
        """The version is everything after `<name>-<target>-`, so a version with
        hyphens of its own is pushed whole: it is the chart's appVersion."""
        with tarfile.open(bundle_dir / "fangorn-python-prod-1.2.3-rc1.tar.gz", "w:gz"):
            pass
        calls = _install(bundle_dir, stub_bin, "images", "--registry", _ARTIFACTORY)
        assert f"docker push {_ARTIFACTORY}/fangorn-{_ENV}-python:1.2.3-rc1" in calls
        assert not [c for c in calls if c.startswith("aws ")], calls


class TestAChartsBundleNotNamedForThisEnvironment:
    """A charts bundle carries the same charts whatever --env built it, if any,
    so install.sh loads one named for another environment, or for none."""

    @pytest.fixture(
        params=["fangorn-charts-staging-1.0.tar.gz", "fangorn-charts-1.0.tar.gz"]
    )
    def renamed(self, request: pytest.FixtureRequest, bundle_dir: Path) -> Path:
        (bundle_dir / "fangorn-charts-prod-1.0.tar.gz").rename(
            bundle_dir / request.param
        )
        return bundle_dir

    def test_is_loaded_when_asked_for(self, renamed: Path, stub_bin: Path):
        calls = _install(renamed, stub_bin, "charts", "--registry", _ARTIFACTORY)
        assert (
            f"helm push <bundle>/charts/fangorn-0.1.0.tgz"
            f" oci://{_ARTIFACTORY}/fangorn-{_ENV}-helm"
        ) in calls

    def test_is_found_without_naming_the_stage(self, renamed: Path, stub_bin: Path):
        result, _ = _run_install(
            renamed, stub_bin, "--registry", _ARTIFACTORY, "--dry-run"
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Stages:      operators charts" in result.stdout

    def test_this_environments_bundle_wins(self, bundle_dir: Path, stub_bin: Path):
        _tar(bundle_dir / "fangorn-charts-9.9.tar.gz", {"charts/other-0.1.0.tgz": b"c"})
        calls = _install(bundle_dir, stub_bin, "charts", "--registry", _ARTIFACTORY)
        pushed = [c for c in calls if c.startswith("helm push")]
        assert pushed == [
            f"helm push <bundle>/charts/fangorn-0.1.0.tgz"
            f" oci://{_ARTIFACTORY}/fangorn-{_ENV}-helm"
        ]
