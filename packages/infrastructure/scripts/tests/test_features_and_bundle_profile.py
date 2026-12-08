"""The deployment profile: _features-lib.sh (shared by bundle.sh + operators).

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

`_features-lib.sh` is the single shell-side source of the "lite" profile:

1. `feature_enabled <name>` reads the top-level `features:` map of the files in
   FEATURES_FILES, merged as helm merges them: components.yaml, then a
   cluster's global.yaml and values.yaml (`cluster_values_files`). Its
   default-ON, explicit-false-only semantics MUST
   match the chart helper (fangorn.featureEnabled) exactly — a drift would
   deploy a subsystem the bundle omitted, or omit one the chart deploys.

2. `artifact_in_profile <name> <profile>` classifies each image/chart. bundle.sh
   calls it directly (no copied logic), so these tests exercise the real code. A
   lite bundle must omit exactly the MLOps (predictor/kserve) and streaming
   (spark/flink) artifacts and nothing else; a full bundle includes everything
   (byte-for-byte the pre-change behavior); with no flag, the features map of
   the files the deploy reads decides.
"""

from __future__ import annotations

import subprocess  # nosec B404
import tarfile
import textwrap
from pathlib import Path

import pytest

_INFRA_DIR = Path(__file__).resolve().parents[2]
_SCRIPTS = _INFRA_DIR / "scripts"
_FEATURES_LIB = _SCRIPTS / "_features-lib.sh"
_BUNDLE = _SCRIPTS / "bundle.sh"

_COMPONENTS = _INFRA_DIR / "config" / "components.yaml"

_CLEAN_ENV = {
    "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    "HOME": str(Path.home()),
}


def _run(script: str, env: dict[str, str] | None = None) -> str:
    full = dict(_CLEAN_ENV)
    if env:
        full.update(env)
    result = subprocess.run(  # nosec B603 B607
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env=full,
        timeout=30,
    )
    assert result.returncode == 0, f"script failed:\n{result.stderr}"
    return result.stdout.strip()


def _write_components(tmp_path: Path, features_block: str) -> Path:
    f = tmp_path / "components.yaml"
    f.write_text(
        textwrap.dedent(features_block)
        + "\ncomponents:\n  roots-geospatial-geoprocessing: {}\n"
    )
    return f


def _feature(name: str, *files: Path) -> bool:
    listed = " ".join(f'"{f}"' for f in files)
    out = _run(
        f'source "{_FEATURES_LIB}"\nFEATURES_FILES=({listed})\n'
        f"if feature_enabled {name}; then echo ON; else echo OFF; fi"
    )
    return out == "ON"


class TestFeaturesLib:
    def _feature(self, name: str, components: Path = _COMPONENTS) -> bool:
        return _feature(name, components)

    def test_real_components_defaults_heavy_subsystems_off(self):
        # The committed components.yaml is the GLOBAL default: a new environment
        # gets the core platform only. integ/review/local opt back in via their
        # overlay (see TestFeaturesOverlayPrecedence) — local for mlops only,
        # since the SEADS/predictor path is developed there.
        assert self._feature("mlops") is False
        assert self._feature("streaming") is False
        assert self._feature("observability") is True

    def test_absent_feature_defaults_on(self):
        assert self._feature("totally-made-up") is True

    def test_explicit_false_is_off(self, tmp_path):
        comp = _write_components(
            tmp_path,
            """
            features:
              mlops: {enabled: false}
              streaming: {enabled: true}
            """,
        )
        assert self._feature("mlops", comp) is False
        assert self._feature("streaming", comp) is True

    def test_present_without_enabled_is_on(self, tmp_path):
        # Matches fangorn.featureEnabled: a key with no `enabled` field is ON.
        comp = _write_components(
            tmp_path,
            """
            features:
              mlops: {}
            """,
        )
        assert self._feature("mlops", comp) is True

    def test_no_files_at_all_is_every_feature_on(self):
        assert _feature("mlops") is True

    def test_unset_files_are_an_error_not_a_default(self):
        result = subprocess.run(  # nosec B603 B607
            ["bash", "-c", f'source "{_FEATURES_LIB}"; feature_enabled mlops'],
            capture_output=True,
            text=True,
            env=_CLEAN_ENV,
            timeout=30,
        )
        assert result.returncode != 0
        assert "set FEATURES_FILES" in result.stderr


# artifact_in_profile lives in _features-lib.sh and bundle.sh calls it directly,
# so this drives the REAL classification — no copied logic to drift.
_PROBE_TEMPLATE = """
set -euo pipefail
source "{scripts}/_features-lib.sh"
FEATURES_FILES=("{components}")
for n in "$@"; do
  if artifact_in_profile "$n" "{profile}"; then echo "$n=IN"; else echo "$n=OUT"; fi
done
"""


def _cluster_files(infra: Path, spec: str) -> list[Path]:
    out = _run(f'source "{_FEATURES_LIB}"\ncluster_values_files "{infra}" "{spec}"')
    return [Path(line) for line in out.splitlines()]


class TestFeaturesOverlayPrecedence:
    """A cluster's files must beat components.yaml, matching helm's -f ordering.

    The failure this guards is silent and expensive: if the shell reader saw only
    the global default while the charts saw the overlay, install-operators.sh
    would skip the KServe controller for an env whose chart still renders ISVCs.
    """

    def _feature(self, name: str, overlay: Path | None) -> bool:
        return _feature(name, _COMPONENTS, *([overlay] if overlay else []))

    def test_overlay_reenables_a_globally_disabled_feature(self, tmp_path):
        overlay = tmp_path / "values.yaml"
        overlay.write_text("features:\n  mlops: {enabled: true}\n")
        # components.yaml (global) says mlops off; the overlay turns it back on.
        assert self._feature("mlops", None) is False
        assert self._feature("mlops", overlay) is True

    def test_overlay_silence_falls_through_to_the_global_default(self, tmp_path):
        overlay = tmp_path / "values.yaml"
        overlay.write_text("features:\n  mlops: {enabled: true}\n")
        # streaming is absent from the overlay → global default (off) still applies.
        assert self._feature("streaming", overlay) is False

    def test_overlay_can_also_disable(self, tmp_path):
        overlay = tmp_path / "values.yaml"
        overlay.write_text("features:\n  observability: {enabled: false}\n")
        assert self._feature("observability", None) is True
        assert self._feature("observability", overlay) is False

    def test_a_cluster_lists_only_the_files_it_has(self, tmp_path):
        """components.yaml, then global.yaml and values.yaml where they exist."""
        cluster = tmp_path / "clusters" / "acme"
        cluster.mkdir(parents=True)
        assert _cluster_files(tmp_path, "acme") == [
            tmp_path / "config" / "components.yaml"
        ]
        (cluster / "values.yaml").write_text("{}\n")
        (cluster / "global.yaml").write_text("{}\n")
        assert _cluster_files(tmp_path, "acme") == [
            tmp_path / "config" / "components.yaml",
            cluster / "global.yaml",
            cluster / "values.yaml",
        ]

    def test_global_yaml_features_reach_the_reader(self, tmp_path):
        cluster = tmp_path / "clusters" / "acme"
        cluster.mkdir(parents=True)
        (tmp_path / "config").mkdir()
        (tmp_path / "config" / "components.yaml").write_text(
            "features:\n  mlops: {enabled: false}\n"
        )
        (cluster / "global.yaml").write_text("features:\n  mlops: {enabled: true}\n")
        assert _feature("mlops", *_cluster_files(tmp_path, "acme")) is True

    @pytest.mark.parametrize(
        ("env", "mlops", "streaming"),
        [("integ", True, True), ("review", True, False)],
    )
    def test_shipping_envs_keep_their_subsystems(self, env, mlops, streaming):
        """The committed overlays must pin back what the global default drops —
        otherwise integ/review silently lose the suites they exist to run."""
        files = _cluster_files(_INFRA_DIR, env)
        assert _feature("mlops", *files) is mlops
        assert _feature("streaming", *files) is streaming


class TestBundleArtifactFiltering:
    """Drives artifact_in_profile from _features-lib.sh — the same function
    bundle.sh calls, so there is no test-only copy to keep in sync."""

    def _decide(self, names, profile="", components=None) -> dict[str, bool]:
        script = _PROBE_TEMPLATE.format(
            scripts=_SCRIPTS,
            profile=profile,
            components=components or _COMPONENTS,
        )
        # bash -c SCRIPT NAME ARGS... → $0=NAME, $@=ARGS (the `for n in "$@"`).
        result = subprocess.run(  # nosec B603 B607
            ["bash", "-c", script, "bundle", *names],
            capture_output=True,
            text=True,
            env=_CLEAN_ENV,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        return {
            line.split("=")[0]: line.split("=")[1] == "IN"
            for line in result.stdout.strip().splitlines()
        }

    _ALL = [
        "python",
        "ui",  # core first-party
        "predictor",  # mlops first-party
        "spark",
        "flink",  # streaming first-party
        "envoy-gateway",
        "metrics-server",  # core operators
        "cert-manager",
        "cert-manager-controller",
        "kube-rbac-proxy",
        "kserve-controller",
        "kserve-crd",
        "kserve-resources",  # mlops operators: KServe and what it needs
        "spark-operator",
        "flink-operator",
        "flink-kubernetes-operator",  # streaming
    ]

    def test_full_profile_includes_everything(self):
        d = self._decide(self._ALL, profile="full")
        assert all(d.values()), (
            f"full profile dropped: {[k for k, v in d.items() if not v]}"
        )

    def test_lite_profile_drops_mlops_and_streaming_only(self):
        """cert-manager stays core in the fork: the OpenTelemetry Operator takes
        its webhook certificate from it in every profile."""
        d = self._decide(self._ALL, profile="lite")
        mlops_streaming = {
            "predictor",
            "spark",
            "flink",
            "kube-rbac-proxy",
            "kserve-controller",
            "kserve-crd",
            "kserve-resources",
            "spark-operator",
            "flink-operator",
            "flink-kubernetes-operator",
        }
        for name, included in d.items():
            if name in mlops_streaming:
                assert not included, f"lite kept {name} (mlops/streaming artifact)"
            else:
                assert included, f"lite dropped core artifact {name}"

    def test_default_reads_components_file(self, tmp_path):
        # No --profile: mlops off in the file → mlops artifacts out, streaming in.
        comp = tmp_path / "components.yaml"
        comp.write_text(
            "features:\n  mlops: {enabled: false}\n  streaming: {enabled: true}\n"
        )
        d = self._decide(
            ["python", "predictor", "kserve-controller", "spark", "flink-operator"],
            profile="",
            components=comp,
        )
        assert d["python"] is True
        assert d["predictor"] is False
        assert d["kserve-controller"] is False
        assert d["spark"] is True
        assert d["flink-operator"] is True


class TestChartsStageRequiresTheEnvConfig:
    """`--env X` must produce a bundle that can actually deploy X.

    Both copies used to be `if [[ -d/-f … ]]` with no else, so an absent overlay
    or deployment config was indistinguishable from success: the stage exited 0
    and shipped a tarball carrying no config for the env it named, which then
    failed on the air-gapped side. Observed for real when a concurrent rsync had
    not yet landed clusters/<env>/.
    """

    def _run_charts(self, env: str, tmp_path: Path):
        return subprocess.run(  # nosec B603 B607
            [
                str(_SCRIPTS / "bundle.sh"),
                "charts",
                "--env",
                env,
                "--profile",
                "lite",
                "--output-dir",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )

    def test_unknown_env_fails_and_writes_nothing(self, tmp_path):
        result = self._run_charts("definitely-not-a-real-env", tmp_path)
        assert result.returncode != 0, (
            "charts stage succeeded for an env with no overlay — it would ship a "
            "bundle that cannot deploy the env it claims to target"
        )
        assert "no cluster overlay" in (result.stdout + result.stderr)
        assert not list(tmp_path.glob("*.tar.gz")), (
            "a tarball was written despite the failure"
        )

    def test_known_env_still_bundles(self, tmp_path):
        """Non-vacuous: the same invocation succeeds for a real env."""
        result = self._run_charts("integ", tmp_path)
        assert result.returncode == 0, (
            f"charts stage failed for a real env:\n{result.stdout}\n{result.stderr}"
        )
        assert list(tmp_path.glob("fangorn-charts-integ-*.tar.gz"))


class TestTheChartsBundleWithAndWithoutAnEnvironment:
    """No --env: a release for any cluster. --env X: X's config as well."""

    def _bundle(self, tmp_path: Path, *args: str) -> dict[str, set[str]]:
        result = subprocess.run(  # nosec B603 B607
            [str(_BUNDLE), "charts", *args, "--output-dir", str(tmp_path)],
            capture_output=True,
            text=True,
            env={**_CLEAN_ENV, "VERSION_OVERRIDE": "1.2.3"},
            timeout=300,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        bundles = {}
        for tgz in tmp_path.glob("fangorn-charts-*.tar.gz"):
            with tarfile.open(tgz) as tar:
                bundles[tgz.name] = {
                    n.removeprefix("./") for n in tar.getnames() if n != "."
                }
        return bundles

    def test_without_an_environment(self, tmp_path):
        (name, files), *_ = self._bundle(tmp_path).items()
        assert name == "fangorn-charts-1.2.3.tar.gz"
        assert {
            "charts/fangorn-1.2.3.tgz",
            "charts/fangorn-gateway-1.2.3.tgz",
            "charts/fangorn-auth-1.2.3.tgz",
            # Upstream's fangorn-dev chart is the fork's fangorn-data.
            "charts/fangorn-data-1.2.3.tgz",
            "config/components.yaml",
            "clusters/local/values.yaml",
        } <= files
        assert not [
            f for f in files if f.startswith(("config/deployments", "clusters/integ"))
        ]

    def test_with_an_environment(self, tmp_path):
        (name, files), *_ = self._bundle(tmp_path, "--env", "integ").items()
        assert name == "fangorn-charts-integ-1.2.3.tar.gz"
        assert {
            "charts/fangorn-1.2.3.tgz",
            "config/components.yaml",
            "config/deployments/integ.yaml",
            "clusters/integ/values.yaml",
            "clusters/local/values.yaml",
        } <= files


class TestTheBundleProfileReadsTheEnvironmentsFiles:
    """`bundle.sh --env X` decides what ships from X's files, as the deploy does."""

    def _shipped(self, tmp_path: Path, *args: str) -> set[str]:
        bindir = tmp_path / "bin"
        bindir.mkdir(parents=True, exist_ok=True)
        for tool in ("helm", "skopeo", "curl", "docker"):
            (bindir / tool).write_text(
                '#!/usr/bin/env bash\necho "$(basename "$0") $*" >> "$CALLS"\n'
            )
            (bindir / tool).chmod(0o755)
        calls = tmp_path / "calls.txt"
        calls.write_text("")
        result = subprocess.run(  # nosec B603 B607
            [str(_BUNDLE), "operators", *args, "--output-dir", str(tmp_path)],
            capture_output=True,
            text=True,
            env={
                **_CLEAN_ENV,
                "PATH": f"{bindir}:{_CLEAN_ENV['PATH']}",
                "VERSION_OVERRIDE": "1.2.3",
                "CALLS": str(calls),
            },
            timeout=300,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return {
            line.split("/images/")[1].split(":")[0]
            for line in calls.read_text().splitlines()
            if line.startswith("skopeo copy")
        }

    def test_integ_ships_its_mlops_images_and_no_env_does_not(self, tmp_path):
        """components.yaml turns mlops off; clusters/integ turns it back on."""
        assert "kserve-controller" in self._shipped(tmp_path, "--env", "integ")
        assert "kserve-controller" not in self._shipped(tmp_path / "x")

    def test_an_unknown_environment_is_refused(self, tmp_path):
        result = subprocess.run(  # nosec B603 B607
            [str(_BUNDLE), "operators", "--env", "nope", "--output-dir", str(tmp_path)],
            capture_output=True,
            text=True,
            env={**_CLEAN_ENV, "VERSION_OVERRIDE": "1.2.3"},
            timeout=60,
        )
        assert result.returncode != 0
        assert "no cluster overlay at clusters/nope" in result.stderr


class TestBundleWiring:
    """Guard: bundle.sh delegates to the shared _features-lib.sh function these
    tests drive (rather than carrying its own copy), and exposes --profile."""

    def test_bundle_uses_shared_artifact_classifier(self):
        text = _BUNDLE.read_text()
        assert "_features-lib.sh" in text, (
            "bundle.sh no longer sources _features-lib.sh"
        )
        assert "artifact_in_profile" in text, (
            "bundle.sh no longer calls artifact_in_profile — the tests would "
            "then exercise dead code"
        )

    def test_bundle_accepts_profile_flag(self):
        text = _BUNDLE.read_text()
        assert "--profile)" in text
        assert 'PROFILE" != "lite" && "$PROFILE" != "full"' in text

    def test_bundle_builds_the_deps_base_before_the_image(self):
        """stage_images must bootstrap `<dockerfile>.base` itself.

        python/ui layer on `FROM ${BASE_IMAGE:-fangorn-<name>-base:local}`. The
        Makefile encodes that as a target dependency; bundle.sh has no such graph,
        so on a machine that has never run `make dev` docker resolves the missing
        local image as a REGISTRY ref and dies with "pull access denied" — which
        reads as an auth problem, not a missing build. That is a fresh-operator
        air-gap failure that never reproduces on CI or a dev box.
        """
        text = _BUNDLE.read_text()
        assert "${dockerfile}.base" in text, (
            "stage_images no longer derives the base Dockerfile, so a fresh "
            "machine will fail on FROM fangorn-<name>-base:local"
        )
        assert '-t "fangorn-${name}-base:local"' in text, (
            "the base image is not tagged with the name the Dockerfiles default to"
        )
        # Built once per image name, not once per (name, target) — python and ui
        # each have dev+prod targets, and rebuilding the deps layer twice would
        # double the slowest part of the bundle.
        assert "built_bases" in text, "no guard against rebuilding the same base"

    def test_every_base_dockerfile_matches_its_image_name(self):
        """The derivation only works if `<dockerfile>.base` exists next to the
        Dockerfile of every image whose Dockerfile declares ARG BASE_IMAGE."""
        env = (_INFRA_DIR / "first-party-images.env").read_text()
        for line in env.splitlines():
            if not line.startswith("IMAGE_") or "_DOCKERFILE=" not in line:
                continue
            name = line.split("_DOCKERFILE=")[0].removeprefix("IMAGE_").lower()
            dockerfile = _INFRA_DIR.parent.parent / line.split("=", 1)[1].strip()
            if "ARG BASE_IMAGE" not in dockerfile.read_text():
                continue
            base = dockerfile.with_suffix(dockerfile.suffix + ".base")
            assert base.is_file(), (
                f"{name} declares ARG BASE_IMAGE but has no {base.name} sibling — "
                "bundle.sh cannot bootstrap it and the build will fail on a "
                "machine without the base image cached"
            )
