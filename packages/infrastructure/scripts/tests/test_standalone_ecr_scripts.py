"""The standalone ECR scripts resolve credentials and the registry correctly.

`dev-push.sh`, `mirror-charts.sh` and `mirror-base-images.sh` run outside
`_deploy-common.sh` (as `bootstrap-env.sh` phases, or by hand), so each resolves
the AWS identity and the ECR registry itself.

- `dev-push.sh` exported `AWS_PROFILE=<env>` unconditionally. Under
  `bootstrap-env.sh` (which passes `AWS_ACCOUNT` and runs on vended credentials)
  there is no such profile, so `aws ecr get-login-password` failed with
  ProfileNotFound and the push phase died. The profile is now defaulted only
  when `AWS_ACCOUNT` is unset, as the mirror scripts already did.
- All three, and `install.sh`, built the registry host with
  `${ECR_DOMAIN:-amazonaws.com}`. Run standalone in an ISO partition (e.g.
  `install.sh` on an air-gapped host) nothing sets `ECR_DOMAIN`, so login and
  push went to a host that does not exist. They now derive it from the
  partition via `_ecr-lib.sh`, which `_deploy-common.sh` also sources, so the
  region -> partition -> domain table exists once; `install.sh` ships alone in
  a bundle and carries a copy, held identical here.

Each script runs for real against stub `aws`/`docker`/`helm`/`skopeo` binaries
that log their arguments (and the `AWS_PROFILE` they saw) and then fail the
first registry login, so nothing past authentication executes.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPTS = Path(__file__).resolve().parents[1]
_ACCOUNT = "111122223333"

_AWS_STUB = f"""#!/usr/bin/env bash
echo "aws PROFILE=${{AWS_PROFILE-unset}} $*" >> "$STUB_LOG"
case "$*" in
  *get-caller-identity*) echo "{_ACCOUNT}" ;;
  *get-login-password*) echo "token" ;;
esac
"""

# Logs, then fails: the first registry login stops the script.
_FAILING_STUB = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$STUB_LOG"
cat >/dev/null 2>&1 || true
exit 1
"""

# script, args. mirror-base-images is pointed at an unknown image so it exits
# right after authenticating instead of copying the whole manifest.
_SCRIPTS_UNDER_TEST = [
    ("dev-push.sh", ["review7", "all"]),
    ("mirror-charts.sh", ["review7", "all"]),
    ("mirror-base-images.sh", ["review7", "no-such-image"]),
]


# region, expected partition, expected ECR DNS suffix.
_PARTITIONS = [
    ("us-east-1", "aws", "amazonaws.com"),
    ("us-gov-west-1", "aws-us-gov", "amazonaws.com"),
    ("us-iso-east-1", "aws-iso", "c2s.ic.gov"),
    ("us-isob-east-1", "aws-iso-b", "sc2s.sgov.gov"),
]
_DOMAINS = [(region, domain) for region, _, domain in _PARTITIONS]

_LIB_FUNCTIONS = (
    "resolve_aws_partition",
    "resolve_ecr_domain",
    "fangorn_image_prefix",
    "fangorn_third_party_repo",
    "fangorn_first_party_image",
    "fangorn_chart_repo",
    "fangorn_chart_repository",
    "fangorn_chart_repository_for_prefix",
)


@pytest.fixture
def stub_bin(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "aws").write_text(_AWS_STUB)
    for name in ("docker", "helm", "skopeo"):
        (bin_dir / name).write_text(_FAILING_STUB)
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    return bin_dir


def _run(
    script: str, args: list[str], stub_bin: Path, env: dict[str, str]
) -> tuple[subprocess.CompletedProcess, str]:
    log = stub_bin.parent / "calls.log"
    log.touch()
    result = subprocess.run(  # nosec B603
        ["bash", str(_SCRIPTS / script), *args],
        capture_output=True,
        text=True,
        cwd=stub_bin.parent,
        env={
            "PATH": f"{stub_bin}:/usr/bin:/bin",
            "HOME": str(stub_bin.parent),
            "STUB_LOG": str(log),
            **env,
        },
        timeout=60,
    )
    return result, log.read_text()


class TestAwsProfile:
    @pytest.mark.parametrize(("script", "args"), _SCRIPTS_UNDER_TEST)
    def test_supplied_account_uses_ambient_credentials(
        self, script: str, args: list[str], stub_bin: Path
    ):
        """bootstrap-env.sh passes AWS_ACCOUNT on vended credentials."""
        result, calls = _run(
            script,
            args,
            stub_bin,
            {"AWS_ACCOUNT": _ACCOUNT, "AWS_REGION": "us-east-1"},
        )
        aws_calls = [c for c in calls.splitlines() if c.startswith("aws ")]
        assert aws_calls, result.stdout + result.stderr
        assert all("PROFILE=unset" in c for c in aws_calls), calls

    @pytest.mark.parametrize(("script", "args"), _SCRIPTS_UNDER_TEST)
    def test_unset_account_defaults_the_profile_to_the_env(
        self, script: str, args: list[str], stub_bin: Path
    ):
        result, calls = _run(script, args, stub_bin, {"AWS_REGION": "us-east-1"})
        assert "aws PROFILE=review7 sts get-caller-identity" in calls, (
            result.stdout + result.stderr
        )


def _resolve(
    env: dict[str, str], region: str, function: str = "resolve_ecr_domain"
) -> str:
    result = subprocess.run(  # nosec B603
        [
            "bash",
            "-c",
            f'source "{_SCRIPTS / "_ecr-lib.sh"}"\n{function} "$1"',
            "_",
            region,
        ],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **env},
        timeout=30,
        check=True,
    )
    return result.stdout.strip()


def _deploy_common(region: str) -> dict[str, str]:
    """What _deploy-common.sh exports for `region`, deployment config skipped."""
    probe = 'echo "$AWS_PARTITION $ECR_DOMAIN $ECR_REGISTRY"'
    result = subprocess.run(  # nosec B603
        ["bash", "-c", f'source "{_SCRIPTS / "_deploy-common.sh"}"\n{probe}'],
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(Path.home()),
            "TARGET": "pytest-ecr",
            "CLUSTER_SPEC": "template",
            "FANGORN_SKIP_CONFIG": "true",
            "AWS_DEFAULT_REGION": region,
            "AWS_ACCOUNT": _ACCOUNT,
        },
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    partition, domain, registry = result.stdout.split()
    return {"partition": partition, "domain": domain, "registry": registry}


class TestResolveAwsPartition:
    @pytest.mark.parametrize(("region", "partition", "_domain"), _PARTITIONS)
    def test_derives_the_partition_from_the_region(
        self, region: str, partition: str, _domain: str
    ):
        assert _resolve({}, region, "resolve_aws_partition") == partition

    def test_an_explicit_partition_wins_over_the_region(self):
        env = {"AWS_PARTITION": "aws-iso-f"}
        assert _resolve(env, "us-east-1", "resolve_aws_partition") == "aws-iso-f"


class TestOneTable:
    """The region -> partition -> domain table lives in _ecr-lib.sh alone.

    _deploy-common.sh used to carry its own copy, held in step with the lib by
    nothing but a comment.
    """

    @pytest.mark.parametrize(("region", "partition", "domain"), _PARTITIONS)
    def test_deploy_common_resolves_through_the_lib(
        self, region: str, partition: str, domain: str
    ):
        assert _deploy_common(region) == {
            "partition": partition,
            "domain": domain,
            "registry": f"{_ACCOUNT}.dkr.ecr.{region}.{domain}",
        }

    @pytest.mark.parametrize(
        "script", sorted(_SCRIPTS.glob("*.sh")), ids=lambda p: p.name
    )
    def test_no_other_script_carries_the_table(self, script: Path):
        if script.name in {"_ecr-lib.sh", "install.sh"}:
            return
        text = script.read_text()
        for literal in ("c2s.ic.gov", "sc2s.sgov.gov", "us-isob-*)"):
            assert literal not in text, (
                f"{script.name} carries its own copy of the partition table "
                f"({literal!r}); source _ecr-lib.sh instead"
            )

    def test_the_chart_repository_follows_from_the_image_prefix(self):
        """install-operators.sh has only global.imageRegistry, the prefix."""
        script = (
            f'source "{_SCRIPTS / "_ecr-lib.sh"}"\n'
            "fangorn_chart_repository r.example.com/path acme\n"
            "fangorn_chart_repository_for_prefix "
            '"$(fangorn_image_prefix r.example.com/path acme)"'
        )
        out = subprocess.run(  # nosec B603 B607
            ["bash", "-c", script], capture_output=True, text=True, check=True
        ).stdout.split()
        assert out == ["oci://r.example.com/path/fangorn-acme-helm"] * 2

    @pytest.mark.parametrize("function", _LIB_FUNCTIONS)
    def test_install_sh_carries_an_identical_copy(self, function: str):
        """install.sh ships alone in a bundle, so it cannot source the lib."""
        assert extract_function(_SCRIPTS / "install.sh", function) == (
            extract_function(_SCRIPTS / "_ecr-lib.sh", function)
        )


class TestResolveEcrDomain:
    @pytest.mark.parametrize(("region", "domain"), _DOMAINS)
    def test_derives_the_suffix_from_the_region(self, region: str, domain: str):
        assert _resolve({}, region) == domain

    def test_an_explicit_partition_wins_over_the_region(self):
        assert _resolve({"AWS_PARTITION": "aws-iso"}, "eu-west-1") == "c2s.ic.gov"

    def test_an_explicit_domain_wins_over_everything(self):
        env = {"ECR_DOMAIN": "example.internal", "AWS_PARTITION": "aws-iso"}
        assert _resolve(env, "us-isob-east-1") == "example.internal"


class TestRegistryHost:
    @pytest.mark.parametrize(("region", "domain"), _DOMAINS)
    @pytest.mark.parametrize(("script", "args"), _SCRIPTS_UNDER_TEST)
    def test_registry_uses_the_partition_domain(
        self, script: str, args: list[str], region: str, domain: str, stub_bin: Path
    ):
        result, _ = _run(
            script, args, stub_bin, {"AWS_ACCOUNT": _ACCOUNT, "AWS_REGION": region}
        )
        assert f"{_ACCOUNT}.dkr.ecr.{region}.{domain}" in result.stdout, (
            result.stdout + result.stderr
        )

    @pytest.mark.parametrize(("region", "domain"), _DOMAINS)
    def test_install_sh_registry_uses_the_partition_domain(
        self, region: str, domain: str, stub_bin: Path
    ):
        result, _ = _run(
            "install.sh",
            ["review7", "images", "--dry-run"],
            stub_bin,
            {"AWS_ACCOUNT": _ACCOUNT, "AWS_REGION": region},
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"ECR push ({_ACCOUNT}.dkr.ecr.{region}.{domain})" in result.stdout


class TestInstallRequiresRegion:
    """install.sh built `<acct>.dkr.ecr..amazonaws.com` with AWS_REGION unset."""

    def test_ecr_mode_without_a_region_fails_up_front(self, stub_bin: Path):
        result, calls = _run(
            "install.sh",
            ["review7", "images", "--dry-run"],
            stub_bin,
            {"AWS_ACCOUNT": _ACCOUNT},
        )
        assert result.returncode != 0
        assert "AWS_REGION is required" in result.stderr
        assert "dkr.ecr.." not in result.stdout

    def test_k3s_mode_needs_no_region(self, stub_bin: Path):
        result, _ = _run(
            "install.sh", ["local", "images", "--k3s", "--dry-run"], stub_bin, {}
        )
        assert result.returncode == 0, result.stdout + result.stderr
