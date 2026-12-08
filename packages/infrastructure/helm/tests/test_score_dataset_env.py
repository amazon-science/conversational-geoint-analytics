"""ScoreDataset's environment follows it to the mlops server.

ScoreDataset is an MLOps tool: roots-mlops-training resolves the model through MLflow and
scores the dataset in process with DuckDB, so roots-mlops-training carries the chart's
MLflow tracking URI and the DuckDB S3 settings. roots-platform-analytics is a pure SQL
server and gets no MLflow URI.
"""

from __future__ import annotations

import yaml
from helm_test_helpers import COMPONENTS_FILE, helm_template_with_values

ANALYTICS_MLFLOW_ENV_VAR = "ROOTS_ANALYTICS_MLFLOW_TRACKING_URI"
MLOPS_ENV_VAR = "ROOTS_MLOPS_MLFLOW_TRACKING_URI"
# MLOpsConfig.mlflow_tracking_uri's default (packages/roots/mlops/fangorn/roots/mlops/training/config.py),
# which roots-mlops-training used before the chart set the env var. The "fangorn"
# release must still render exactly this.
MLOPS_PYTHON_DEFAULT = "http://fangorn-mlflow.fangorn-mlops.svc.cluster.local:5000"


def _render(*, feature: bool, mlops_enabled: bool = True) -> list[dict]:
    components = yaml.safe_load(COMPONENTS_FILE.read_text())
    return helm_template_with_values({
        **components,
        "features": {
            **components.get("features", {}),
            "mlops": {"enabled": feature},
        },
        "mlops": {"enabled": mlops_enabled},
        "global": {
            "imageRegistry": "registry.internal",
            "pythonRepository": "fangorn-python",
            "pythonImageTag": "test",
            "predictorRepository": "fangorn-predictor",
            "predictorImageTag": "test",
            "uiRepository": "fangorn-ui",
            "uiImageTag": "test",
        },
    })


def _server_env(manifests: list[dict], component: str) -> dict[str, str]:
    for manifest in manifests:
        if manifest.get("kind") != "Deployment":
            continue
        labels = manifest["spec"]["template"]["metadata"]["labels"]
        if labels.get("app.kubernetes.io/component") != component:
            continue
        container = manifest["spec"]["template"]["spec"]["containers"][0]
        return {
            entry["name"]: entry.get("value")
            for entry in container.get("env", [])
            if "value" in entry
        }
    raise AssertionError(f"{component} Deployment was not rendered")


def _mlflow_service(manifests: list[dict]) -> dict:
    for manifest in manifests:
        if manifest.get("kind") != "Service":
            continue
        labels = manifest["metadata"].get("labels", {})
        if labels.get("app.kubernetes.io/component") == "mlflow":
            return manifest
    raise AssertionError("MLflow Service was not rendered")


class TestMlopsMlflowEnv:
    def test_mlops_points_at_the_rendered_mlflow_service(self):
        manifests = _render(feature=True)

        svc = _mlflow_service(manifests)
        name = svc["metadata"]["name"]
        namespace = svc["metadata"]["namespace"]
        port = svc["spec"]["ports"][0]["port"]
        assert _server_env(manifests, "roots-mlops-training")[MLOPS_ENV_VAR] == (
            f"http://{name}.{namespace}.svc.cluster.local:{port}"
        )

    def test_mlops_uri_matches_its_previous_python_default(self):
        manifests = _render(feature=True)

        assert _server_env(manifests, "roots-mlops-training")[MLOPS_ENV_VAR] == (
            MLOPS_PYTHON_DEFAULT
        )


class TestMlopsDuckdbEnv:
    def test_mlops_gets_the_duckdb_s3_region(self):
        manifests = _render(feature=True)

        assert "ROOTS_MLOPS_DUCKDB_S3_REGION" in _server_env(
            manifests, "roots-mlops-training"
        )


class TestAnalyticsHasNoMlflow:
    def test_analytics_gets_no_tracking_uri(self):
        manifests = _render(feature=True)

        assert ANALYTICS_MLFLOW_ENV_VAR not in _server_env(
            manifests, "roots-platform-analytics"
        )
