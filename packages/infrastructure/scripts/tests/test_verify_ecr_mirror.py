"""verify-ecr-mirror.sh — the operator install refuses an incomplete ECR mirror.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

A hand `make deploy-aws` has no mirror step, so a chart or image pinned in
operator-versions.env may never have been mirrored. The check lists every missing
row up front, with the command that fixes it.

`aws`, `helm` and `kubectl` are stubbed on PATH. The `aws` stub answers
`ecr describe-images` the way ECR does: RepositoryNotFoundException for an absent
repository, ImageNotFoundException when any requested tag is absent, otherwise
the tags. Every call is appended to calls.txt so a test can see what was asked
and in what order.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_VERIFY = _SCRIPTS / "verify-ecr-mirror.sh"
_INSTALL = _SCRIPTS / "install-operators.sh"
_ENV = "integ"
_BASE_PATH = "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"

_AWS_STUB = r"""#!/usr/bin/env bash
printf 'aws %s\n' "$*" >> "{root}/calls.txt"
if [[ "$1 $2" == "ecr describe-images" ]]; then
    repo="" tags=()
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --repository-name) repo="$2"; shift 2 ;;
            imageTag=*) tags+=("${1#imageTag=}"); shift ;;
            *) shift ;;
        esac
    done
    if [[ -f "{root}/denied" ]]; then
        echo "An error occurred (AccessDeniedException) when calling the DescribeImages operation" >&2
        exit 254
    fi
    if grep -qxF "$repo" "{root}/missing-repos" 2>/dev/null; then
        echo "An error occurred (RepositoryNotFoundException) when calling the DescribeImages operation" >&2
        exit 254
    fi
    for t in "${tags[@]}"; do
        if grep -qxF "$repo:$t" "{root}/missing-tags" 2>/dev/null; then
            echo "An error occurred (ImageNotFoundException) when calling the DescribeImages operation" >&2
            exit 254
        fi
    done
    printf '%s\t' "${tags[@]}"; echo
    exit 0
fi
[[ "$1 $2" == "ecr get-login-password" ]] && { echo token; exit 0; }
exit 0
"""


def _manifest_rows() -> list[tuple[str, str, str, str]]:
    """(kind, name, repo, tag) for every manifest row, per the mirror scripts' names.

    Resolved through the shipped loader and its ecr_* naming helpers, so the
    expectation is the same inventory and names mirror-charts.sh /
    mirror-base-images.sh push. An image Fangorn rebuilds is pushed under its
    ship tag (image_ship_tag), never its upstream tag.
    """
    script = (
        "set -euo pipefail\n"
        f'source "{_SCRIPTS.parent}/operator-versions.env"\n'
        f'source "{_SCRIPTS}/_manifest-lib.sh"\n'
        f"env={_ENV}\n"
        'for e in "${CHARTS[@]}"; do n="${e%%|*}";'
        ' echo "chart|$n|$(ecr_chart_repo "$env" "$n")'
        '|$(ecr_chart_tag "$(chart_version "$n")")"; done\n'
        'for e in "${IMAGES[@]}"; do n="${e%%|*}";'
        ' echo "image|$n|$(ecr_image_repo "$env" "$(image_ecr_repo "$n")")'
        '|$(image_ship_tag "$n")"; done\n'
    )
    out = subprocess.run(  # nosec B603 B607
        ["bash", "-c", script], capture_output=True, text=True, check=True
    ).stdout
    return [tuple(line.split("|")) for line in out.splitlines()]  # type: ignore[misc]


_ROWS = _manifest_rows()


def _row(kind: str, name: str) -> tuple[str, str, str, str]:
    return next(r for r in _ROWS if r[0] == kind and r[1] == name)


def _bindir(root: Path, helm_fails: bool = False) -> Path:
    bindir = root / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "aws").write_text(_AWS_STUB.replace("{root}", str(root)))
    for tool in ("helm", "kubectl"):
        code = 1 if helm_fails else 0
        (bindir / tool).write_text(
            "#!/usr/bin/env bash\n"
            f'printf \'{tool} %s\\n\' "$*" >> "{root}/calls.txt"\n'
            f"exit {code}\n"
        )
    for tool in ("aws", "helm", "kubectl"):
        (bindir / tool).chmod(0o755)
    return bindir


def _env(root: Path, helm_fails: bool = False, **extra: str) -> dict[str, str]:
    return {
        "PATH": f"{_bindir(root, helm_fails)}:{_BASE_PATH}",
        "HOME": str(Path.home()),
        "AWS_REGION": "us-east-1",
        **extra,
    }


def _verify(root: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 B607
        ["bash", str(_VERIFY), _ENV],
        capture_output=True,
        text=True,
        env=_env(root, **extra),
        timeout=120,
    )


def _calls(root: Path) -> list[str]:
    path = root / "calls.txt"
    return path.read_text().splitlines() if path.exists() else []


def _queried(root: Path) -> set[tuple[str, str]]:
    """Every (repo, tag) the check asked ECR for."""
    asked: set[tuple[str, str]] = set()
    for call in _calls(root):
        if not call.startswith("aws ecr describe-images"):
            continue
        words = call.split()
        repo = words[words.index("--repository-name") + 1]
        asked |= {(repo, w[len("imageTag=") :]) for w in words if "imageTag=" in w}
    return asked


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path


class TestAllPresent:
    def test_a_complete_mirror_passes(self, root):
        result = _verify(root)
        assert result.returncode == 0, result.stderr
        assert "is complete" in result.stdout

    def test_every_manifest_row_is_checked_under_the_mirrored_name(self, root):
        _verify(root)
        assert _queried(root) == {(repo, tag) for _, _, repo, tag in _ROWS}

    def test_charts_are_checked_in_the_helm_repo_at_their_version(self, root):
        _verify(root)
        _, _, repo, tag = _row("chart", "cert-manager")
        assert repo == f"fangorn-{_ENV}-helm/cert-manager"
        assert (repo, tag) in _queried(root)

    def test_local_only_rows_are_checked_because_they_are_mirrored(self, root):
        """valkey-operator is installed only locally but mirror-*.sh push it."""
        _verify(root)
        asked = {repo for repo, _ in _queried(root)}
        assert _row("chart", "valkey-operator")[2] in asked
        assert _row("image", "valkey-operator")[2] in asked

    def test_one_call_per_repository(self, root):
        _verify(root)
        calls = [c for c in _calls(root) if c.startswith("aws ecr describe-images")]
        assert len(calls) == len({repo for _, _, repo, _ in _ROWS})

    def test_the_registry_install_pulls_from_is_the_one_checked(self, root):
        _verify(root, ECR_REGISTRY="210987654321.dkr.ecr.us-east-1.amazonaws.com")
        calls = [c for c in _calls(root) if c.startswith("aws ecr describe-images")]
        assert calls
        assert all("--registry-id 210987654321" in c for c in calls)


class TestMissing:
    def test_a_missing_image_fails_naming_it_and_the_image_mirror(self, root):
        _, name, repo, tag = _row("image", "keycloak-operator")
        (root / "missing-tags").write_text(f"{repo}:{tag}\n")
        result = _verify(root)
        assert result.returncode == 1
        assert f"{repo}:{tag}" in result.stderr
        assert name in result.stderr
        assert f"mirror-base-images.sh {_ENV} all" in result.stderr
        assert "mirror-charts.sh" not in result.stderr
        assert "mirror:operators" in result.stderr

    def test_a_missing_chart_fails_naming_it_and_the_chart_mirror(self, root):
        _, name, repo, tag = _row("chart", "kserve-crd")
        (root / "missing-tags").write_text(f"{repo}:{tag}\n")
        result = _verify(root)
        assert result.returncode == 1
        assert f"{repo}:{tag}" in result.stderr
        assert f"mirror-charts.sh {_ENV} all" in result.stderr
        assert "mirror-base-images.sh" not in result.stderr

    def test_every_missing_item_is_listed_not_just_the_first(self, root):
        chart = _row("chart", "cert-manager")
        image = _row("image", "grafana")
        (root / "missing-tags").write_text(
            f"{chart[2]}:{chart[3]}\n{image[2]}:{image[3]}\n"
        )
        (root / "missing-repos").write_text(_row("image", "dbmate")[2] + "\n")
        result = _verify(root)
        assert result.returncode == 1
        assert "Missing (3)" in result.stderr
        assert "repository missing" in result.stderr
        assert "mirror-charts.sh" in result.stderr
        assert "mirror-base-images.sh" in result.stderr

    def test_an_unreadable_mirror_is_not_assumed_present(self, root):
        (root / "denied").write_text("")
        result = _verify(root)
        assert result.returncode == 1
        assert "Could not check" in result.stderr
        assert "AccessDeniedException" in result.stderr


def _feature_rows(*features: str) -> list[tuple[str, str, str, str]]:
    """Rows whose subsystem is one of ``features`` (kserve → mlops, …)."""
    script = (
        f'source "{_SCRIPTS}/_features-lib.sh"\n'
        'while read -r n; do printf "%s|%s\\n" "$n" "$(artifact_feature "$n")"; '
        "done\n"
    )
    out = subprocess.run(  # nosec B603 B607
        ["bash", "-c", script],
        input="\n".join(sorted({r[1] for r in _ROWS})) + "\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    names = {
        line.split("|")[0]
        for line in out.splitlines()
        if line.split("|")[1] in features
    }
    return [r for r in _ROWS if r[1] in names]


def _overlay(root: Path, mlops: bool, streaming: bool) -> Path:
    path = root / "values.yaml"
    path.write_text(
        "features:\n"
        f"  mlops: {{enabled: {str(mlops).lower()}}}\n"
        f"  streaming: {{enabled: {str(streaming).lower()}}}\n"
    )
    return path


class TestDeploymentProfile:
    """Only what install-operators.sh installs is required: a bundle (bundle.sh)
    omits the charts and images of a subsystem the profile turns off, and
    install-operators.sh skips installing them, so they are never pushed."""

    def test_rows_of_a_disabled_subsystem_are_not_required(self, root):
        off = _feature_rows("mlops", "streaming")
        assert {r[1] for r in off} >= {"kserve-crd", "spark-operator"}
        (root / "missing-repos").write_text("".join(f"{r[2]}\n" for r in off))
        overlay = _overlay(root, mlops=False, streaming=False)
        result = _verify(root, FEATURES_OVERLAY=str(overlay))
        assert result.returncode == 0, result.stderr
        assert not _queried(root) & {(r[2], r[3]) for r in off}

    def test_rows_of_an_enabled_subsystem_are_still_required(self, root):
        _, _, repo, tag = _row("chart", "kserve-crd")
        (root / "missing-tags").write_text(f"{repo}:{tag}\n")
        overlay = _overlay(root, mlops=True, streaming=False)
        result = _verify(root, FEATURES_OVERLAY=str(overlay))
        assert result.returncode == 1
        assert f"{repo}:{tag}" in result.stderr

    def test_without_an_overlay_the_environment_config_decides(self, root):
        """integ turns mlops and streaming on, so their rows are checked."""
        _verify(root)
        on = {(r[2], r[3]) for r in _feature_rows("mlops", "streaming")}
        assert on and on <= _queried(root)

    def test_with_no_overlay_to_read_every_row_is_required(self, root):
        """Standalone only: install-operators.sh always exports FEATURES_OVERLAY.

        An unknown profile skips nothing, so the kserve/spark rows absent from
        the mirror fail the check rather than being assumed off.
        """
        missing = [_row("chart", "kserve-crd"), _row("chart", "spark-operator")]
        (root / "missing-repos").write_text("".join(f"{r[2]}\n" for r in missing))
        result = _verify(root, CLUSTER_SPEC="does-not-exist")
        assert result.returncode == 1
        assert all(f"{r[2]}:{r[3]}" in result.stderr for r in missing)
        assert _queried(root) == {(repo, tag) for _, _, repo, tag in _ROWS}


class TestLocalMode:
    def test_mode_local_skips_without_calling_aws(self, root):
        result = _verify(root, MODE="local")
        assert result.returncode == 0, result.stderr
        assert "skipped" in result.stdout
        assert _calls(root) == []


class TestInstallOperatorsRunsTheCheckFirst:
    """Both deploy-aws.sh and the CI operator jobs run install-operators.sh."""

    def _install(
        self, root: Path, helm_fails: bool = False, **extra: str
    ) -> subprocess.CompletedProcess[str]:
        env = _env(
            root,
            helm_fails,
            **extra,
            MODE="aws",
            TARGET=_ENV,
            FANGORN_SKIP_CONFIG="true",
            AWS_ACCOUNT="123456789012",
            AWS_DEFAULT_REGION="us-east-1",
        )
        env.pop("AWS_REGION")
        return subprocess.run(  # nosec B603 B607
            ["bash", str(_INSTALL)],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )

    def test_a_missing_image_stops_the_install_before_any_helm_or_kubectl(self, root):
        _, _, repo, tag = _row("image", "cert-manager-controller")
        (root / "missing-tags").write_text(f"{repo}:{tag}\n")
        result = self._install(root)
        assert result.returncode != 0
        assert f"{repo}:{tag}" in result.stderr
        assert not [c for c in _calls(root) if c.startswith(("helm", "kubectl"))]

    def test_the_install_checks_its_own_profile(self, root):
        """review turns streaming off, so Spark/Flink need not be mirrored."""
        off = _feature_rows("streaming")
        (root / "missing-repos").write_text("".join(f"{r[2]}\n" for r in off))
        result = self._install(root, helm_fails=True, CLUSTER_SPEC="review")
        assert "is complete" in result.stdout, result.stderr
        assert [c for c in _calls(root) if c.startswith(("helm", "kubectl"))]

    def test_the_whole_check_precedes_the_first_helm_call(self, root):
        # helm fails on its first call, so the install stops right after the check.
        self._install(root, helm_fails=True)
        calls = _calls(root)
        checks = [i for i, c in enumerate(calls) if "describe-images" in c]
        tools = [i for i, c in enumerate(calls) if c.startswith(("helm", "kubectl"))]
        assert len(checks) == len({repo for _, _, repo, _ in _ROWS})
        assert tools, "the install never reached helm"
        assert max(checks) < min(tools)
        assert _queried(root) == {(repo, tag) for _, _, repo, tag in _ROWS}
        # It checks the registry install-operators.sh logs in to.
        assert all("--registry-id 123456789012" in calls[i] for i in checks)
