"""Deployment profile: the `features` map gates whole heavy subsystems.

`config/components.yaml` carries a top-level `features:` map (mlops, streaming,
observability). Turning a feature off — the "lite" profile — must drop the
entire subsystem from BOTH charts while leaving the core platform untouched,
and turning it on (the default) must render exactly as before.

These pin the two feature helpers (fangorn.featureEnabled / gateway.featureEnabled
and the mlops/spark/flink derivations) so a future edit can't silently:
  - ship MLflow / roots-mlops-training / roots-mlops-kserve / roots-mlops-capabilities / their
    routes into a lite (no-MLOps) deploy, or
  - target a PDB/HPA at a server the mcp-servers gate dropped (an orphan
    referencing a Deployment that isn't there), or
  - drop a core connector when only a heavy subsystem was disabled.

Renders are real `helm template` runs (via helm_test_helpers), not substring
checks, so a helper drift shows up as a missing/surviving manifest.

These pass a features map directly, so they measure the HELPERS. Whether a
shipping environment's own files reach them is the deploy-time composition, owned
by test_gateway_features_overlay.py.
"""

from __future__ import annotations

import subprocess  # nosec B404
import tempfile
from pathlib import Path

import yaml
from helm_test_helpers import CHART_PATH, COMPONENTS_FILE, helm_template_with_values

GATEWAY_CHART = CHART_PATH.parent / "gateway"

_RES = {
    "requests": {"cpu": "100m", "memory": "128Mi"},
    "limits": {"cpu": "100m", "memory": "128Mi"},
}

# Globals + the roots wiring the MLOps family needs to render. roots.mlops /
# roots.kserve / roots.capabilities each need a servers[] entry AND a component
# key in components.yaml (already present) to appear.
_GLOBALS = {
    "global": {
        "imageRegistry": "r",
        "pythonRepository": "p",
        "pythonImageTag": "t",
        "predictorRepository": "x",
        "predictorImageTag": "t",
        "uiRepository": "u",
        "uiImageTag": "t",
    }
}

# replicaCount 2 so a PDB renders for every server (PDB gate: replicas > 1).
_ROOTS = {
    "mlops": {
        "servers": [
            {
                "name": "roots-mlops-training",
                "routePath": "mlops",
                "resources": _RES,
                "replicaCount": 2,
            }
        ]
    },
    "kserve": {
        "servers": [
            {
                "name": "roots-mlops-kserve",
                "routePath": "kserve",
                "resources": _RES,
                "replicaCount": 2,
            }
        ]
    },
    "capabilities": {
        "servers": [
            {
                "name": "roots-mlops-capabilities",
                "routePath": "capabilities",
                "resources": _RES,
                "replicaCount": 2,
            }
        ]
    },
    "analytics": {
        "servers": [
            {
                "name": "roots-platform-analytics",
                "routePath": "an",
                "resources": _RES,
                "replicaCount": 2,
            }
        ]
    },
}


def _components() -> dict:
    return yaml.safe_load(COMPONENTS_FILE.read_text())


def _with_features(mlops: bool | None = None, streaming: bool | None = None) -> dict:
    """components.yaml with the features map optionally overridden."""
    comp = _components()
    features = comp.setdefault("features", {})
    if mlops is not None:
        features["mlops"] = {"enabled": mlops}
    if streaming is not None:
        features["streaming"] = {"enabled": streaming}
    return comp


def _render_fangorn(
    mlops: bool | None = None, streaming: bool | None = None
) -> list[dict]:
    values = {
        **_GLOBALS,
        **_with_features(mlops=mlops, streaming=streaming),
        "roots": _ROOTS,
        # Streaming subsystems are off by default in the chart; turn them on so
        # the streaming feature-gate (not the per-subsystem switch) is what we
        # measure.
        "sparkCompaction": {"enabled": True, "tables": "db.t"},
        "flinkStreaming": {"enabled": True},
        "mlops": {"enabled": True},
    }
    return helm_template_with_values(values)


def _names(docs: list[dict], kind: str) -> set[str]:
    return {
        d.get("metadata", {}).get("name", "") for d in docs if d.get("kind") == kind
    }


def _all_names(docs: list[dict]) -> set[str]:
    return {d.get("metadata", {}).get("name", "") for d in docs if d}


class TestMlopsFeatureGate:
    def test_full_renders_the_mlops_stack(self):
        docs = _render_fangorn(mlops=True)
        deploys = _names(docs, "Deployment")
        assert any("mlflow" in n for n in deploys)
        assert any("roots-mlops-training" in n for n in deploys)
        assert any("roots-mlops-kserve" in n for n in deploys)
        assert any("roots-mlops-capabilities" in n for n in deploys)

    def test_lite_drops_the_entire_mlops_stack(self):
        docs = _render_fangorn(mlops=False)
        names = _all_names(docs)
        for gone in (
            "mlflow",
            "roots-mlops-training",
            "roots-mlops-kserve",
            "roots-mlops-capabilities",
            "mlops-reaper",
        ):
            assert not any(gone in n for n in names), (
                f"{gone} rendered with features.mlops=false — a lite deploy would "
                "carry a subsystem nothing can reach"
            )

    def test_lite_keeps_the_core_platform(self):
        docs = _render_fangorn(mlops=False)
        deploys = _names(docs, "Deployment")
        # Core services and a non-mlops connector must survive.
        for core in ("warden", "xylem", "entmoot", "roots-platform-analytics"):
            assert any(core in n for n in deploys), f"{core} dropped in lite mode"

    def test_lite_leaves_no_orphan_pdb_or_hpa(self):
        # PDBs/HPAs iterate a hardcoded group list incl. mlops/kserve/capabilities;
        # they must honour the same feature gate as the Deployments or they'd
        # target a server that isn't there.
        docs = _render_fangorn(mlops=False)
        for kind in ("PodDisruptionBudget", "HorizontalPodAutoscaler"):
            for n in _names(docs, kind):
                assert (
                    "mlops" not in n and "kserve" not in n and "capabilities" not in n
                ), f"{kind} {n} references an MLOps server dropped in lite mode"

    def test_capabilities_gated_by_feature_not_component_key(self):
        # roots-mlops-capabilities must follow features.mlops even though its component
        # key is present in components.yaml (the pre-fix bug: it rendered anyway).
        docs = _render_fangorn(mlops=False)
        assert not any("roots-mlops-capabilities" in n for n in _all_names(docs)), (
            "roots-mlops-capabilities survived features.mlops=false"
        )


class TestStreamingFeatureGate:
    def test_full_renders_spark_compaction(self):
        docs = _render_fangorn(streaming=True)
        kinds = {d.get("kind") for d in docs}
        assert "ScheduledSparkApplication" in kinds

    def test_lite_drops_spark_compaction(self):
        docs = _render_fangorn(streaming=False)
        kinds = {d.get("kind") for d in docs}
        assert "ScheduledSparkApplication" not in kinds, (
            "Spark compaction rendered with features.streaming=false"
        )

    def test_mlops_and_streaming_are_independent(self):
        # streaming off must NOT touch the mlops stack.
        docs = _render_fangorn(mlops=True, streaming=False)
        assert any("roots-mlops-training" in n for n in _all_names(docs))
        assert "ScheduledSparkApplication" not in {d.get("kind") for d in docs}


def _render_gateway(mlops: bool | None = None) -> list[dict]:
    values = {
        **_with_features(mlops=mlops),
        "mlops": {
            "enabled": True,
            "namespace": "fangorn-mlops",
            "mlflow": {"port": 5000},
        },
        "roots": {
            "exposeDirectRoutes": True,
            "mlops": {
                "servers": [{"name": "roots-mlops-training", "routePath": "mlops"}]
            },
            "kserve": {
                "servers": [{"name": "roots-mlops-kserve", "routePath": "kserve"}]
            },
            "capabilities": {
                "servers": [
                    {"name": "roots-mlops-capabilities", "routePath": "capabilities"}
                ]
            },
            "analytics": {
                "servers": [{"name": "roots-platform-analytics", "routePath": "an"}]
            },
        },
    }
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.dump(values, f)
        vals_path = f.name
    try:
        out = subprocess.run(  # nosec B607
            ["helm", "template", "g", str(GATEWAY_CHART), "-f", vals_path],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
    finally:
        Path(vals_path).unlink(missing_ok=True)
    return [d for d in yaml.safe_load_all(out) if d]


class TestGatewayMlopsFeatureGate:
    def test_full_renders_mlops_routes_and_mlflow(self):
        names = _all_names(_render_gateway(mlops=True))
        assert any("roots-mlops-training" in n for n in names)
        assert any("roots-mlops-capabilities" in n for n in names)
        assert any("mlflow" in n for n in names)

    def test_lite_drops_mlops_routes_mlflow_and_capabilities(self):
        names = _all_names(_render_gateway(mlops=False))
        for gone in (
            "roots-mlops-training",
            "roots-mlops-kserve",
            "roots-mlops-capabilities",
            "mlflow",
        ):
            assert not any(gone in n for n in names), (
                f"gateway still renders {gone} with features.mlops=false — a route "
                "or auth policy pointing at a service the platform chart dropped"
            )

    def test_lite_keeps_core_routes(self):
        names = _all_names(_render_gateway(mlops=False))
        assert any("-an" in n for n in names), (
            "core connector route dropped in lite gateway"
        )


class TestCognitoIssuerNotHardcoded:
    """The Cognito issuer must be overridable (partition portability) — no
    render may bake amazonaws.com when an explicit issuer is supplied, and a
    keycloak deploy must carry no Cognito at all."""

    def _cognito_values(self, issuer: str | None) -> dict:
        cognito = {"region": "cn-north-1", "userPoolId": "pool123"}
        if issuer is not None:
            cognito["issuer"] = issuer
        return {
            **_GLOBALS,
            **_components(),
            "externalAuth": {"provider": "cognito", "cognito": cognito},
            "ui": {"hotReload": {"enabled": False}},
        }

    def _issuer_envs(self, docs: list[dict]) -> list[str]:
        found = []
        for d in docs:
            if d.get("kind") != "Deployment":
                continue
            for c in (
                d
                .get("spec", {})
                .get("template", {})
                .get("spec", {})
                .get("containers", [])
            ):
                for e in c.get("env", []):
                    if e.get("name") in ("COGNITO_ISSUER", "WARDEN_COGNITO_ISSUER"):
                        found.append(e.get("value", ""))
        return found

    def test_explicit_issuer_is_used_verbatim(self):
        want = "https://cognito-idp.cn-north-1.amazonaws.com.cn/pool123"
        docs = helm_template_with_values(self._cognito_values(issuer=want))
        issuers = self._issuer_envs(docs)
        assert issuers, "no COGNITO_ISSUER / WARDEN_COGNITO_ISSUER env rendered"
        for v in issuers:
            assert v == want, f"issuer not honoured (partition-hardcoded?): {v}"

    def test_derived_issuer_is_the_fallback_only(self):
        docs = helm_template_with_values(self._cognito_values(issuer=None))
        issuers = self._issuer_envs(docs)
        assert issuers
        for v in issuers:
            assert v == "https://cognito-idp.cn-north-1.amazonaws.com/pool123"

    def test_keycloak_deploy_has_no_cognito(self):
        values = {
            **_GLOBALS,
            **_components(),
            "externalAuth": {"provider": "keycloak"},
            "ui": {"hotReload": {"enabled": False}},
        }
        docs = helm_template_with_values(values)
        blob = yaml.safe_dump_all(docs)
        assert "amazonaws.com" not in blob and "cognito" not in blob.lower(), (
            "a keycloak deploy rendered a Cognito / amazonaws.com reference — "
            "auth must be a clean single switch to keycloak on the other side"
        )
