"""DuckDB custom S3 endpoint TLS rendering."""

from __future__ import annotations

import yaml
from helm_test_helpers import COMPONENTS_FILE, helm_template_with_values


def _env_for(manifests: list[dict], component: str) -> dict[str, str]:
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
    raise AssertionError(f"Deployment for {component!r} was not rendered")


def _render(endpoint: str, *, with_ca_bundle: bool = False) -> list[dict]:
    components = yaml.safe_load(COMPONENTS_FILE.read_text())
    global_values = {
        "imageRegistry": "registry.internal",
        "pythonRepository": "fangorn-python",
        "pythonImageTag": "test",
        "predictorRepository": "fangorn-predictor",
        "predictorImageTag": "test",
        "uiRepository": "fangorn-ui",
        "uiImageTag": "test",
    }
    if with_ca_bundle:
        global_values["caBundle"] = {
            "secretName": "customer-ca",
            "mountPath": "/etc/ssl/certs/customer-ca.pem",
        }
    return helm_template_with_values({
        **components,
        "features": {
            **components.get("features", {}),
            "mlops": {"enabled": True},
        },
        "global": global_values,
        "objectStorage": {
            "bucket": "customer-bucket",
            "endpoint": endpoint,
            "region": "customer-region",
        },
    })


def test_https_endpoint_enables_duckdb_ssl():
    manifests = _render("https://s3.customer.internal:443")

    xylem_env = _env_for(manifests, "xylem")
    analytics_env = _env_for(manifests, "roots-platform-analytics")
    kserve_env = _env_for(manifests, "roots-mlops-kserve")

    assert xylem_env["XYLEM_DUCKDB_S3_ENDPOINT"] == ("https://s3.customer.internal:443")
    assert xylem_env["XYLEM_DUCKDB_S3_USE_SSL"] == "true"
    assert analytics_env["ROOTS_ANALYTICS_DUCKDB_S3_ENDPOINT"] == (
        "https://s3.customer.internal:443"
    )
    assert analytics_env["ROOTS_ANALYTICS_DUCKDB_S3_USE_SSL"] == "true"
    assert kserve_env["ROOTS_KSERVE_DUCKDB_S3_ENDPOINT"] == (
        "https://s3.customer.internal:443"
    )
    assert kserve_env["ROOTS_KSERVE_DUCKDB_S3_USE_SSL"] == "true"


def test_http_endpoint_keeps_duckdb_ssl_disabled():
    manifests = _render("http://minio:9000")

    xylem_env = _env_for(manifests, "xylem")
    analytics_env = _env_for(manifests, "roots-platform-analytics")
    kserve_env = _env_for(manifests, "roots-mlops-kserve")

    assert xylem_env["XYLEM_DUCKDB_S3_USE_SSL"] == "false"
    assert analytics_env["ROOTS_ANALYTICS_DUCKDB_S3_USE_SSL"] == "false"
    assert kserve_env["ROOTS_KSERVE_DUCKDB_S3_USE_SSL"] == "false"


def test_ca_bundle_is_exposed_to_duckdb_services():
    manifests = _render(
        "https://s3.customer.internal:443",
        with_ca_bundle=True,
    )

    for component in ("xylem", "roots-platform-analytics", "roots-mlops-kserve"):
        env = _env_for(manifests, component)
        assert env["SSL_CERT_FILE"] == "/etc/ssl/certs/customer-ca.pem"
