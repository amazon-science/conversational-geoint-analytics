"""deploy-aws.sh's mirror phase copies what the deploy needs and ECR lacks.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The deploy pulls its third-party images from the environment's ECR. Before the
operators install, `deploy-aws.sh --only mirror` asks ECR once for each image in
operator-images.manifest that the environment's switches call for, and runs
mirror-base-images.sh for each missing one by name. The run uses stub aws and
skopeo binaries, so nothing reaches an account.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._install_operators_harness import (
    AWS_ENV,
    ECR,
    INFRA,
    SCRIPTS,
    SHIP,
    V,
    run_install_operators,
)

_DEPLOY_AWS = SCRIPTS / "deploy-aws.sh"
# cert-manager is not among them in the fork: the OpenTelemetry Operator takes
# its webhook certificate from it in every profile, so its images always ship.
_MLOPS = re.compile(r"^(kserve|kube-rbac-proxy)")


def _manifest() -> dict[str, tuple[str, str]]:
    """operator-images.manifest: name → (repository, ship tag)."""
    rows = {}
    for line in (INFRA / "operator-images.manifest").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name, _source, _tag, repo = line.split("|")
            rows[name] = (repo, SHIP[name])
    return rows


def _mirror(tmp_path: Path, **env: str) -> tuple[int, str, list[str]]:
    result, calls = run_install_operators(
        tmp_path, "--only", "mirror", env={**AWS_ENV, **env}, script=_DEPLOY_AWS
    )
    return result.returncode, result.stderr, calls


def _described(calls: list[str]) -> list[str]:
    return [
        c.split("--repository-name ")[1].split()[0].removeprefix("fangorn-integ/")
        for c in calls
        if c.startswith("aws ecr describe-images")
    ]


def _copied(calls: list[str]) -> list[str]:
    return [c.split()[-1] for c in calls if c.startswith("skopeo copy")]


def _environment(tmp_path: Path, values: str) -> dict[str, str]:
    """An EKS environment `acme` whose clusters/acme/values.yaml is `values`."""
    infra = tmp_path / "infra"
    (infra / "helm" / "fangorn").mkdir(parents=True)
    for name in ("values.yaml", "values.yaml.tpl"):
        shutil.copy(INFRA / "helm" / "fangorn" / name, infra / "helm" / "fangorn")
    (infra / "config").mkdir()
    shutil.copy(INFRA / "config" / "components.yaml", infra / "config")
    shutil.copy(INFRA / "operator-versions.env", infra)
    (infra / "clusters" / "acme").mkdir(parents=True)
    (infra / "clusters" / "acme" / "values.yaml").write_text(values)
    return {"FANGORN_INFRA_DIR": str(infra), "CLUSTER_SPEC": "acme"}


class TestOnlyWhatIsMissingIsMirrored:
    def test_each_missing_image_is_mirrored_by_name(self, tmp_path: Path):
        missing = ["envoyproxy/envoy", "valkey/valkey"]
        code, stderr, calls = _mirror(tmp_path, ECR_MISSING=" ".join(missing))
        assert code == 0, stderr
        tags = {repo: tag for repo, tag in _manifest().values()}
        assert sorted(_copied(calls)) == [
            f"docker://{ECR}/fangorn-integ/{repo}:{tags[repo]}" for repo in missing
        ]

    def test_an_image_whose_repository_is_new_is_mirrored_too(self, tmp_path: Path):
        """A row added to the manifest has no ECR repository yet."""
        code, stderr, calls = _mirror(tmp_path, ECR_NO_REPO="valkey/valkey")
        assert code == 0, stderr
        tag = dict(_manifest().values())["valkey/valkey"]
        assert _copied(calls) == [f"docker://{ECR}/fangorn-integ/valkey/valkey:{tag}"]

    def test_with_every_image_present_nothing_is_mirrored(self, tmp_path: Path):
        code, stderr, calls = _mirror(tmp_path)
        assert code == 0, stderr
        assert _copied(calls) == []
        described = _described(calls)
        assert described and len(described) == len(set(described))

    def test_skip_mirror_asks_ecr_nothing_and_copies_nothing(self, tmp_path: Path):
        code, stderr, calls = _mirror(
            tmp_path, SKIP_MIRROR="true", ECR_MISSING="envoyproxy/envoy"
        )
        assert code == 0, stderr
        assert not [c for c in calls if c.startswith(("aws ", "skopeo "))], calls


class TestTheCheckFollowsTheSwitches:
    @pytest.mark.parametrize(
        ("values", "skipped"),
        [
            (
                "features:\n  mlops: {enabled: false}\n  streaming: {enabled: false}\n",
                ("mlops", "flink", "spark"),
            ),
            (
                "features:\n  mlops: {enabled: true}\n  streaming: {enabled: true}\n"
                "flinkStreaming:\n  enabled: false\n",
                ("flink",),
            ),
            (
                "features:\n  mlops: {enabled: true}\n  streaming: {enabled: true}\n"
                "sparkCompaction:\n  enabled: false\n",
                ("spark",),
            ),
            (
                "features:\n  mlops: {enabled: true}\n  streaming: {enabled: true}\n",
                (),
            ),
        ],
    )
    def test_an_image_is_checked_only_when_the_deploy_runs_it(
        self, tmp_path: Path, values: str, skipped: tuple[str, ...]
    ):
        code, stderr, calls = _mirror(tmp_path, **_environment(tmp_path, values))
        assert code == 0, stderr

        def subsystem(name: str) -> str:
            if _MLOPS.match(name):
                return "mlops"
            return next((s for s in ("flink", "spark") if name.startswith(s)), "")

        expected = sorted(
            repo
            for name, (repo, _tag) in _manifest().items()
            if subsystem(name) not in skipped
        )
        assert sorted(_described(calls)) == expected


class TestPatchedImagesAreBuiltNotCopied:
    """An image with a docker/third-party/<name>/ Dockerfile reaches ECR as
    Fangorn's build of it, never as the upstream image."""

    def test_ci_copies_the_build_its_pipeline_pushed(self, tmp_path: Path):
        repo, tag = _manifest()["postgres"]
        code, stderr, calls = _mirror(
            tmp_path,
            ECR_MISSING=repo,
            BUILT_IMAGES_FROM="registry.example.com/fangorn/third-party",
            BUILT_IMAGES_TAG_SUFFIX="-42",
        )
        assert code == 0, stderr
        (copy,) = [c for c in calls if c.startswith("skopeo copy")]
        assert copy.split()[-2:] == [
            f"docker://registry.example.com/fangorn/third-party/postgres:{tag}-42",
            f"docker://{ECR}/fangorn-integ/{repo}:{tag}",
        ]
        assert not [c for c in calls if c.startswith("docker ")]

    def test_elsewhere_it_is_built_on_the_upstream_image_and_pushed(
        self, tmp_path: Path
    ):
        repo, tag = _manifest()["postgres"]
        code, stderr, calls = _mirror(tmp_path, ECR_MISSING=repo)
        assert code == 0, stderr
        dst = f"{ECR}/fangorn-integ/{repo}:{tag}"
        (build,) = [c for c in calls if c.startswith("docker build")]
        base = f"docker.io/library/postgres:{V['POSTGRES_VERSION']}"
        assert f"--build-arg BASE_IMAGE={base}" in build
        assert f"--build-arg SECURITY_PATCH_EPOCH={V['SECURITY_PATCH_EPOCH']}" in build
        assert build.split()[-5:] == [
            "-f",
            f"{INFRA}/docker/third-party/postgres/Dockerfile",
            "-t",
            dst,
            str(INFRA.parents[1]),
        ]
        assert f"docker push {dst}" in calls
        assert _copied(calls) == []


class TestAShipTagAlreadyInEcrIsLeftAlone:
    """A ship tag names one set of build inputs, so the build ECR already holds
    under it is that build: never rebuilt, recopied or overwritten."""

    def test_it_is_looked_up_by_its_ship_tag_and_skipped(self, tmp_path: Path):
        repo, tag = _manifest()["postgres"]
        result, calls = run_install_operators(
            tmp_path,
            "integ",
            "postgres",
            env={**AWS_ENV, "AWS_REGION": AWS_ENV["AWS_DEFAULT_REGION"]},
            script=SCRIPTS / "mirror-base-images.sh",
        )
        assert result.returncode == 0, result.stdout[-2000:] + result.stderr
        (lookup,) = [c for c in calls if c.startswith("aws ecr describe-images")]
        assert f"--repository-name fangorn-integ/{repo} " in f"{lookup} "
        assert f"imageTag={tag}" in lookup
        assert not [
            c
            for c in calls
            if c.startswith(("docker build", "docker push", "skopeo copy"))
        ]


class TestFailures:
    def test_an_image_that_cannot_be_mirrored_names_the_air_gapped_fix(
        self, tmp_path: Path
    ):
        code, stderr, _ = _mirror(
            tmp_path,
            ECR_MISSING="envoyproxy/envoy",
            SKOPEO_COPY_FAIL="dial tcp: lookup registry-1.docker.io: no such host",
        )
        assert code != 0
        assert "fangorn-integ/envoyproxy/envoy" in stderr
        assert "install.sh integ operators --bundle-dir" in stderr

    def test_an_ecr_error_is_shown_not_reported_as_unmirrored(self, tmp_path: Path):
        denied = (
            "An error occurred (AccessDeniedException): not authorized to"
            " ecr:DescribeImages"
        )
        code, stderr, calls = _mirror(tmp_path, ECR_ERROR=denied)
        assert code != 0
        assert denied in stderr
        assert _copied(calls) == []
