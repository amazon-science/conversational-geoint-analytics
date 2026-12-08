"""Guards the deployment PROFILE contract — the ``features`` map.

``config/components.yaml`` defaults the heavy subsystems (mlops, streaming) OFF
and every layer AND-gates on that default: the Helm charts, install-operators.sh,
bundle.sh, and this suite's own skip gates. An environment opts in with a
``features`` block in ``clusters/<spec>/values.yaml``, which the deploy scripts
pass to Helm second.

Two failure modes are invisible at runtime and are what these tests exist for:

*   An overlay configures a subsystem (``mlops.enabled: true``) but never opts
    the profile in. Nothing errors — the pods and the operator simply never
    render. This is what happened to ``clusters/local``: local dev lost MLflow,
    roots-mlops-training/kserve/capabilities and the KServe operator while still carrying
    a full ``mlops:`` config block.
*   A consumer reads the global default instead of the effective map. The suite
    then skips every MLOps test against a cluster that runs them and reports
    green — a false pass, not a failure.

Static (no cluster): these run in the always-stage ``unit-tests:integration-static``
CI job, so they gate a merge.
"""

import subprocess
from pathlib import Path

import pytest
import yaml
from fixtures import components
from fixtures.components import (
    CLUSTERS_DIR,
    COMPONENTS_PATH,
    REPO_ROOT,
    _load_features,
    feature_enabled,
)

pytestmark = pytest.mark.static

FEATURES_LIB = REPO_ROOT / "packages/infrastructure/scripts/_features-lib.sh"

# Every subsystem the profile can gate. Kept explicit rather than derived from
# the file so that adding a feature without teaching the shell lib and the
# charts about it shows up here.
FEATURES = ("mlops", "streaming", "observability")

# clusters/template is a scaffold for `make new-env`, not a deployed
# environment; it is allowed to describe a config it does not opt into.
_NOT_AN_ENVIRONMENT = {"template"}


def _overlay_specs() -> list[str]:
    return sorted(
        path.name
        for path in CLUSTERS_DIR.iterdir()
        if (path / "values.yaml").is_file() and path.name not in _NOT_AN_ENVIRONMENT
    )


def _overlay_values(spec: str) -> dict:
    return yaml.safe_load((CLUSTERS_DIR / spec / "values.yaml").read_text()) or {}


def _shell_feature_enabled(spec: str, name: str) -> bool:
    """Ask ``_features-lib.sh`` — the reader the deploy scripts use — on the
    files the deploy scripts pass for ``clusters/<spec>``."""
    infra = CLUSTERS_DIR.parent
    result = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{FEATURES_LIB}"; FEATURES_FILES=(); '
            'while IFS= read -r f; do FEATURES_FILES+=("$f"); done '
            f'< <(cluster_values_files "{infra}" "{spec}"); '
            f'feature_enabled "{name}"',
        ],
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


class TestSubsystemConfigImpliesProfileOptIn:
    """A configured subsystem that the profile leaves off is dead config."""

    @pytest.mark.parametrize("spec", _overlay_specs())
    @pytest.mark.parametrize(("feature", "values_key"), [("mlops", "mlops")])
    def test_enabled_subsystem_has_its_feature_enabled(
        self, spec: str, feature: str, values_key: str
    ) -> None:
        values = _overlay_values(spec)
        entry = values.get(values_key) or {}
        if entry.get("enabled") is not True:
            pytest.skip(f"clusters/{spec} does not enable {values_key}")
        assert _shell_feature_enabled(spec, feature), (
            f"clusters/{spec}/values.yaml sets {values_key}.enabled=true but the "
            f"effective features profile leaves '{feature}' off, so none of it "
            f"renders and install-operators.sh skips its operator. Add "
            f"`features:\n  {feature}: {{enabled: true}}` to that overlay."
        )


class TestEffectiveProfileMatchesTheDeployScripts:
    """The Python gate and the shell reader must answer identically.

    They gate different things off the same file — the suite's skips and the
    operator install — so a disagreement means tests skip on a cluster that has
    the subsystem, or run against one that does not.
    """

    @pytest.mark.parametrize("spec", _overlay_specs())
    @pytest.mark.parametrize("feature", FEATURES)
    def test_python_and_shell_agree(
        self, spec: str, feature: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CLUSTER_SPEC", spec)
        assert feature_enabled(_load_features(), feature) == _shell_feature_enabled(
            spec, feature
        ), (
            f"fixtures/components.py and scripts/_features-lib.sh disagree on "
            f"'{feature}' for clusters/{spec}. Both read components.yaml then the "
            f"overlay; keep the precedence identical."
        )


class TestProfileResolution:
    def test_local_runs_the_mlops_profile(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`make dev` is where SEADS and the predictor image are developed."""
        monkeypatch.setenv("CLUSTER_SPEC", "local")
        assert feature_enabled(_load_features(), "mlops")

    def test_overlay_only_overrides_what_it_names(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Merge, not replace — an unmentioned feature keeps the global default."""
        base = yaml.safe_load(COMPONENTS_PATH.read_text())["features"]
        assert "observability" in base, "expected observability in the base profile"
        assert "observability" not in (_overlay_values("local").get("features") or {})

        monkeypatch.setenv("CLUSTER_SPEC", "local")
        effective = _load_features()
        assert effective["observability"] == base["observability"]

    def test_a_clusters_global_yaml_carries_features_too(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """components.yaml, then global.yaml, then values.yaml, as helm gets them."""
        cluster = tmp_path / "acme"
        cluster.mkdir()
        (cluster / "global.yaml").write_text("features:\n  mlops: {enabled: true}\n")
        (cluster / "values.yaml").write_text(
            "features:\n  streaming: {enabled: true}\n"
        )
        monkeypatch.setattr(components, "CLUSTERS_DIR", tmp_path)
        monkeypatch.setenv("CLUSTER_SPEC", "acme")
        effective = _load_features()
        assert feature_enabled(effective, "mlops")
        assert feature_enabled(effective, "streaming")

    def test_no_target_resolves_to_local(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A bare `make integ` run must gate on the local cluster's profile."""
        monkeypatch.delenv("CLUSTER_SPEC", raising=False)
        monkeypatch.delenv("TARGET", raising=False)
        monkeypatch.setenv("CLUSTER_SPEC", "local")
        expected = _load_features()
        monkeypatch.delenv("CLUSTER_SPEC")
        assert _load_features() == expected

    def test_a_missing_overlay_raises_instead_of_falling_back(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """The false-pass route the other cases cannot reach: a cluster with a
        global.yaml but no values.yaml. A silent fallback to the global default
        would skip every gated test while the pipeline went green."""
        (tmp_path / "acme").mkdir()
        (tmp_path / "acme" / "global.yaml").write_text("{}\n")
        monkeypatch.setattr(components, "CLUSTERS_DIR", tmp_path)
        monkeypatch.setenv("CLUSTER_SPEC", "acme")
        with pytest.raises(FileNotFoundError, match="features overlay"):
            _load_features()

    def test_a_misspelled_cluster_spec_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("TARGET", raising=False)
        monkeypatch.setenv("CLUSTER_SPEC", "locl")
        with pytest.raises(FileNotFoundError, match="features overlay"):
            _load_features()

    def test_review_slots_share_the_review_spec(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """review1..reviewN are interchangeable slots with one config."""
        monkeypatch.delenv("CLUSTER_SPEC", raising=False)
        monkeypatch.setenv("TARGET", "review7")
        via_slot = _load_features()
        monkeypatch.setenv("CLUSTER_SPEC", "review")
        assert via_slot == _load_features()
