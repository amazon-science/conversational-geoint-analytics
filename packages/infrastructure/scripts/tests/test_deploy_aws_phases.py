"""Tests for phase selection in the two deploy runners.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

Both runners let you run a subset of phases, and both build a resume sublist with
real branching that regresses silently (off-by-one at the boundary, wrong order,
an empty selection if the match is missed):

  - deploy-aws.sh   : --only <phase> / --from <phase> → the ONLY filter.
  - bootstrap-env.sh: --only <phase> / --from <phase> → the SKIP_* guards.

Every other deploy-script surface in this MR has a sibling test; this is that
guard for the phase-selection logic in both. deploy-aws.sh's `--plan` prints the
resolved phase list and exits with no AWS calls, so the test is hermetic
(FANGORN_SKIP_CONFIG=true + explicit account/region → no network).
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_INFRA = Path(__file__).resolve().parents[2]
_DEPLOY_AWS = _INFRA / "scripts" / "deploy-aws.sh"
_BOOTSTRAP = _INFRA / "scripts" / "bootstrap-env.sh"

# Every phase deploy-aws.sh runs, in order (mirrors the PHASES table).
ALL_PHASES = [
    "cdk",
    "kubeconfig",
    "infra",
    # The operators pin their images to ECR; an image added since the last
    # mirror would otherwise stop them.
    "mirror",
    "operators",
    "platform-config",
    # Before fangorn: a keycloak environment's issuer must exist before the
    # services that validate tokens against it start. A no-op under cognito.
    "auth",
    "fangorn",
    "observability",
    "gateway",
    "endpoint",
    # After endpoint (which resolves FANGORN_GATEWAY_URL): store the platform
    # LLM policy and verify its primary is routable, so a redeploy re-asserts it.
    "llm-policy",
]

_HERMETIC_ENV = {
    "TARGET": "integ",
    "FANGORN_SKIP_CONFIG": "true",  # skip the generator (no node/tsx, no config)
    "AWS_ACCOUNT": "123456789012",  # set explicitly → no `aws sts` discovery
    "AWS_DEFAULT_REGION": "us-east-1",
    "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    "HOME": str(Path.home()),
}


def _plan(*args: str) -> subprocess.CompletedProcess[str]:
    """Run `deploy-aws.sh <args> --plan` — prints the phase list and exits."""
    return subprocess.run(  # nosec B607
        ["bash", str(_DEPLOY_AWS), *args, "--plan"],
        capture_output=True,
        text=True,
        env=_HERMETIC_ENV,
        timeout=30,
    )


def _planned_phases(*args: str) -> list[str]:
    """The phase names `deploy-aws.sh` would run for the given flags."""
    result = _plan(*args)
    assert result.returncode == 0, result.stderr
    line = next(
        (ln for ln in result.stdout.splitlines() if "Phases that would run" in ln),
        "",
    )
    return line.split(":", 1)[1].split() if ":" in line else []


class TestOnlyPhaseListsMatchTheCode:
    """The `ONLY` phase list is written out by hand in two operator-facing places.

    Both drifted when the `auth` phase was added — a reader copying either list
    gets a phase set that silently omits a real phase. Pin them to ALL_PHASES,
    which the tests above verify against the script's actual behaviour.
    """

    def _documented(self, text: str) -> list[str]:
        """Every ALL_PHASES name the blob mentions, in the order it mentions them."""
        found = [(text.index(p), p) for p in ALL_PHASES if p in text]
        return [p for _, p in sorted(found)]

    def test_deploy_aws_header_lists_every_phase(self):
        # The `ONLY` block in the usage docstring, up to the blank comment line.
        header = _DEPLOY_AWS.read_text().split("# Phase selection flags")[0]
        only_block = header.split("#   ONLY")[1]
        assert self._documented(only_block) == ALL_PHASES

    def test_scripts_readme_lists_every_phase(self):
        readme = (_INFRA / "scripts" / "README.md").read_text()
        row = next(ln for ln in readme.splitlines() if ln.startswith("| `ONLY`"))
        assert self._documented(row) == ALL_PHASES


class TestDeployAwsPhaseSelection:
    def test_no_flags_runs_every_phase_in_order(self):
        assert _planned_phases() == ALL_PHASES

    def test_from_includes_the_phase_and_everything_after(self):
        # The branchiest bit: the _seen toggle + accumulator. Boundary-sensitive.
        assert _planned_phases("--from", "fangorn") == [
            "fangorn",
            "observability",
            "gateway",
            "endpoint",
            "llm-policy",
        ]

    def test_from_first_phase_is_the_whole_list(self):
        assert _planned_phases("--from", "cdk") == ALL_PHASES

    def test_from_last_phase_is_just_that_phase(self):
        assert _planned_phases("--from", "llm-policy") == ["llm-policy"]

    def test_only_runs_exactly_one_phase(self):
        assert _planned_phases("--only", "gateway") == ["gateway"]

    def test_unknown_phase_is_rejected_and_names_the_valid_set(self):
        result = _plan("--only", "bogus")
        assert result.returncode != 0
        assert "unknown phase 'bogus'" in result.stderr
        # The error must list what IS valid, so the operator can self-correct.
        for phase in ("cdk", "gateway", "endpoint"):
            assert phase in result.stderr

    def test_flag_wins_over_ONLY_env_var(self):
        # --only is the ergonomic front-end for ONLY=; when both are given the
        # flag must win (parsed after the env is read).
        result = subprocess.run(  # nosec B607
            ["bash", str(_DEPLOY_AWS), "--only", "gateway", "--plan"],
            capture_output=True,
            text=True,
            env={**_HERMETIC_ENV, "ONLY": "cdk,infra"},
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        line = next(
            ln for ln in result.stdout.splitlines() if "Phases that would run" in ln
        )
        assert line.split(":", 1)[1].split() == ["gateway"]

    def test_ONLY_env_var_still_works_without_a_flag(self):
        # CI sets ONLY=; the flags are additive, they don't replace it.
        result = subprocess.run(  # nosec B607
            ["bash", str(_DEPLOY_AWS), "--plan"],
            capture_output=True,
            text=True,
            env={**_HERMETIC_ENV, "ONLY": "fangorn,gateway"},
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        line = next(
            ln for ln in result.stdout.splitlines() if "Phases that would run" in ln
        )
        assert line.split(":", 1)[1].split() == ["fangorn", "gateway"]


class TestBootstrapEnvPhaseSelection:
    """The other runner's --only/--from, via its --dry-run banner (which prints a
    SKIP marker per phase). Confirms the shared surface behaves the same way."""

    def _skip_map(self, *args: str) -> dict[str, bool]:
        result = subprocess.run(  # nosec B607
            ["bash", str(_BOOTSTRAP), *args, "--dry-run"],
            capture_output=True,
            text=True,
            env=_HERMETIC_ENV,
            timeout=60,
        )
        # The banner lists "  N. <phase>   SKIP" (SKIP only when skipped).
        skipped: dict[str, bool] = {}
        for line in result.stdout.splitlines():
            for phase in ("scaffold", "cdk", "mirror", "push", "deploy", "register"):
                if f". {phase}" in line:
                    skipped[phase] = "SKIP" in line
        return skipped

    def test_only_skips_every_other_phase(self):
        skip = self._skip_map("--only", "cdk")
        assert skip.get("cdk") is False
        assert all(v for p, v in skip.items() if p != "cdk")

    @pytest.mark.parametrize(
        ("skip_mirror", "forwarded"), [(None, "false"), ("true", "true")]
    )
    def test_skip_mirror_reaches_deploy_aws(
        self, tmp_path: Path, skip_mirror: str | None, forwarded: str
    ):
        """Without it, a SKIP_MIRROR=true bring-up in a region with no egress
        would run deploy-aws.sh's mirror phase and fail there."""
        tree = tmp_path / "infrastructure"
        shutil.copytree(
            _INFRA,
            tree,
            ignore=shutil.ignore_patterns("aws", "docker", "tests", "__pycache__"),
        )
        scripts = tree / "scripts"
        (scripts / "deploy-aws.sh").write_text(
            '#!/usr/bin/env bash\nenv > "$ENV_OUT"\n'
        )
        for mirror in ("mirror-charts.sh", "mirror-base-images.sh"):
            (scripts / mirror).write_text("#!/usr/bin/env bash\nexit 0\n")
        with (scripts / "_preflight.sh").open("a") as preflight:
            preflight.write("\npreflight_check() { :; }\n")
        env = {
            **_HERMETIC_ENV,
            "ENV_OUT": str(tmp_path / "deploy-aws.env"),
            **{f"SKIP_{p}": "true" for p in ("SCAFFOLD", "CDK", "PUSH", "REGISTER")},
        }
        if skip_mirror is not None:
            env["SKIP_MIRROR"] = skip_mirror
        result = subprocess.run(  # nosec B607
            ["bash", str(scripts / "bootstrap-env.sh")],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )
        assert result.returncode == 0, result.stdout[-2000:] + result.stderr
        received = (tmp_path / "deploy-aws.env").read_text().splitlines()
        assert f"SKIP_MIRROR={forwarded}" in received

    def test_from_skips_only_the_earlier_phases(self):
        skip = self._skip_map("--from", "deploy")
        # scaffold/cdk/mirror/push skipped; deploy/register run.
        assert skip.get("scaffold") is True
        assert skip.get("push") is True
        assert skip.get("deploy") is False
        assert skip.get("register") is False


class TestBootstrapEnvAirGappedMode:
    """BUNDLE_DIR swaps the two phases that need public internet.

    A connected bring-up mirrors upstream charts and builds images locally. In an
    air-gapped environment both are impossible, so one load of a pre-built bundle
    replaces them. If this silently fell back to the connected path, the deploy
    would try to reach the internet and fail deep inside a mirror step.
    """

    def _banner(self, bundle_dir: str | None) -> str:
        env = {**_HERMETIC_ENV, "TARGET": "review"}
        if bundle_dir is not None:
            env["BUNDLE_DIR"] = bundle_dir
        return subprocess.run(  # nosec B607
            ["bash", str(_BOOTSTRAP), "--dry-run"],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        ).stdout

    def test_a_bundle_dir_switches_phase_3_to_the_bundle_load(self, tmp_path):
        (tmp_path / "fangorn-python-prod-0.0.1.tar.gz").touch()
        out = self._banner(str(tmp_path))
        assert "AIR-GAPPED" in out
        assert "load bundle" in out
        # The egress-dependent phases must NOT be what runs.
        assert "3. mirror" not in out

    def test_no_bundle_dir_keeps_the_connected_path(self):
        out = self._banner(None)
        assert "AIR-GAPPED" not in out
        assert "3. mirror" in out

    def test_a_missing_bundle_dir_is_rejected_before_anything_runs(self):
        result = subprocess.run(  # nosec B607
            ["bash", str(_BOOTSTRAP), "--dry-run"],
            capture_output=True,
            text=True,
            env={**_HERMETIC_ENV, "TARGET": "review", "BUNDLE_DIR": "/nope/missing"},
            timeout=120,
        )
        assert result.returncode != 0
        assert "not a directory" in result.stderr

    def test_a_bundle_dir_with_no_tarballs_names_the_build_command(self, tmp_path):
        # An empty transfer directory is the likely operator mistake, so the error
        # has to say how to produce the bundles rather than just refusing.
        result = subprocess.run(  # nosec B607
            ["bash", str(_BOOTSTRAP), "--dry-run"],
            capture_output=True,
            text=True,
            env={**_HERMETIC_ENV, "TARGET": "review", "BUNDLE_DIR": str(tmp_path)},
            timeout=120,
        )
        assert result.returncode != 0
        assert "no fangorn-*.tar.gz bundles found" in result.stderr
        assert "make bundle" in result.stderr
