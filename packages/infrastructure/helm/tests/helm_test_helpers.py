"""Shared rendering utilities for Helm template tests.

Provides cluster-iteration helpers, value-composition functions, and Kubernetes
resource-parsing utilities used by all sizing/capacity/contract tests.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404
import tempfile
from pathlib import Path

import pytest
import yaml
from render_invariants import OBSERVABILITY_API_VERSIONS, global_values

# ---------------------------------------------------------------------------
# Path constants
# ---------------------------------------------------------------------------

HELM_ROOT = Path(__file__).resolve().parent.parent
INFRA_ROOT = HELM_ROOT.parent
CHART_PATH = HELM_ROOT / "fangorn"
CLUSTERS_DIR = INFRA_ROOT / "clusters"
COMPONENTS_FILE = INFRA_ROOT / "config" / "components.yaml"
VALUES_TPL = HELM_ROOT / "fangorn" / "values.yaml.tpl"

# Per-environment cluster values paths (relative to CLUSTERS_DIR)
AWS_ENV_VALUES_FILES = {
    "review": "review/values.yaml",
    "integ": "integ/values.yaml",
}


# OBSERVABILITY_API_VERSIONS (render_invariants.py) is re-exported for the
# helm tests that import it from here.
__all__ = ["OBSERVABILITY_API_VERSIONS"]


def observability_deploy_values() -> dict[str, str]:
    """The values helm-deploy-observability.sh always sets, in both modes.

    The FluentBit CR's image tag has no chart default (the chart `required`s
    it); the deploy sets it from FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION.
    """
    pins = (INFRA_ROOT / "operator-versions.env").read_text()
    match = re.search(r"^FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION=(\S+)$", pins, re.M)
    assert match, "FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION is not pinned"
    return {"fluentBit.image.tag": match.group(1)}


# ---------------------------------------------------------------------------
# Dict merge
# ---------------------------------------------------------------------------


def deep_merge(base: dict, overlay: dict) -> dict:
    """Recursively merge overlay into base (overlay wins)."""
    result = base.copy()
    for key, value in overlay.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


# ---------------------------------------------------------------------------
# Helm rendering
# ---------------------------------------------------------------------------


def helm_template(cluster: str) -> list[dict]:
    """Run helm template for a cluster and return parsed manifests.

    Loads values.yaml from the cluster directory and renders the fangorn chart.
    """
    values_file = CLUSTERS_DIR / cluster / "values.yaml"

    cmd = ["helm", "template", "fangorn", str(CHART_PATH)]
    if values_file.exists():
        cmd.extend(["-f", str(values_file)])

    result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)  # nosec B603
    docs = list(yaml.safe_load_all(result.stdout))
    return [d for d in docs if d is not None]


def helm_template_cluster(cluster: str) -> list[dict]:
    """Render fangorn chart using only the cluster values.yaml (no Flux merge)."""
    values_file = CLUSTERS_DIR / cluster / "values.yaml"
    if not values_file.exists():
        pytest.skip(f"Cluster values not found: {values_file}")
    result = subprocess.run(  # nosec B607
        ["helm", "template", "fangorn", str(CHART_PATH), "-f", str(values_file)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return [d for d in yaml.safe_load_all(result.stdout) if d is not None]


# Namespace every render happens in. `helm template` otherwise takes
# `.Release.Namespace` from the AMBIENT kube context, so a chart that interpolates
# it (e.g. the ServiceAccount subjects in Warden's allowlist) renders differently
# on a developer machine ("default") than on the CI runner
# ("gitlab-runner-amd64") — a test asserting the rendered string then passes
# locally and fails in CI. Pinning it makes the render deterministic.
TEST_NAMESPACE = "fangorn-platform"


def service_accounts(docs: list[dict]) -> dict[tuple[str, str], dict]:
    """Index rendered ServiceAccounts by (namespace, name).

    An account without a namespace lands in the release namespace.
    """
    return {
        (d["metadata"].get("namespace", TEST_NAMESPACE), d["metadata"]["name"]): d
        for d in docs
        if d["kind"] == "ServiceAccount"
    }


def helm_template_with_values(values: dict) -> list[dict]:
    """Render fangorn chart with provided values dict, return parsed manifests."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.dump(values, f)
        tmp_path = f.name
    try:
        result = subprocess.run(  # nosec B607
            [
                "helm",
                "template",
                "fangorn",
                str(CHART_PATH),
                "-f",  # nosec B603
                tmp_path,
                "--namespace",
                TEST_NAMESPACE,
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return [d for d in yaml.safe_load_all(result.stdout) if d is not None]
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def render_local_env(overrides: dict | None = None) -> list[dict]:
    """Render fangorn chart as helm-deploy-fangorn.sh MODE=local does.

    Layers config/components.yaml, clusters/local/global.yaml when present, then
    clusters/local/values.yaml, then the values the script passes with --set
    (host source path, bucket, UI secret).

    Args:
        overrides: Values merged over the deploy's, for a test's own case.

    Returns:
        The rendered manifests.
    """
    values = yaml.safe_load(COMPONENTS_FILE.read_text())
    for values_file in [
        *global_values("local"),
        CLUSTERS_DIR / "local" / "values.yaml",
    ]:
        values = deep_merge(values, yaml.safe_load(values_file.read_text()) or {})
    values = deep_merge(
        values,
        {
            "global": {
                "hostSourcePath": "/repo",
                "hostSourceUid": 1000,
                "hostSourceGid": 1000,
            },
            "objectStorage": {"bucket": "bucket"},
            "ui": {"env": {"JWT_SECRET": "local-deploy-secret"}},
        },
    )
    return helm_template_with_values(deep_merge(values, overrides or {}))


def helm_template_chart(
    chart_dir: Path, *, api_versions: tuple[str, ...] = (), **set_values: str
) -> list[dict]:  # nosec B607
    """helm template an arbitrary chart with --set overrides, return manifests.

    For charts other than fangorn (e.g. the gateway chart). On a render failure
    it raises AssertionError with helm's stderr, so a test can assert a chart's
    own `fail` message via `pytest.raises(AssertionError, match=...)`.
    `api_versions` are passed as `--api-versions`, for a chart that renders an
    operator's CRs only when the cluster serves their API.
    """
    args = ["helm", "template", "t", str(chart_dir)]
    for api_version in api_versions:
        args += ["--api-versions", api_version]
    for key, value in set_values.items():
        args += ["--set", f"{key}={value}"]
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)  # nosec B603
    if result.returncode != 0:
        raise AssertionError(f"helm template failed:\n{result.stderr}")
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def render_aws_env(  # nosec B607
    env_name: str,
    env: dict[str, str] | None = None,
    overrides: dict | None = None,
) -> list[dict]:
    """Render fangorn chart with the full deploy-time value composition.

    Mirrors scripts/helm-deploy-fangorn.sh: envsubst values.yaml.tpl, then
    overlay config/components.yaml, clusters/<env>/global.yaml when present, then
    clusters/<env>/values.yaml.
    Without this composition, MCP servers gated on components.yaml never
    render and the test silently passes.

    Args:
        env_name: Environment whose cluster files are layered.
        env: Extra envsubst variables (what the deploy reads from SSM or the
            env contract); unset ones render empty, as in the deploy.
        overrides: Values applied last, the way an operator's own values file
            would be.

    Returns:
        The rendered manifests.
    """
    values_file = CLUSTERS_DIR / AWS_ENV_VALUES_FILES[env_name]
    if not values_file.exists():  # nosec B607
        pytest.skip(f"{env_name}: cluster values not found at {values_file}")
    if not VALUES_TPL.exists():
        pytest.skip(f"values.yaml.tpl missing at {VALUES_TPL}")
    if not COMPONENTS_FILE.exists():
        pytest.skip(f"components.yaml missing at {COMPONENTS_FILE}")

    tpl_text = VALUES_TPL.read_text()
    rendered_tpl = _envsubst(
        tpl_text,
        {
            "TARGET": env_name,
            "GATEWAY_URL": "http://example.test:3000",
            "FANGORN_DB_PROXY_ENABLED": "true",
            **{k: os.environ[k] for k in os.environ if k.startswith("FANGORN_TEST_")},
            **(env or {}),
        },
    )

    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        f.write(rendered_tpl)
        tpl_path = f.name
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as f:
        yaml.safe_dump(overrides or {}, f)
        overrides_path = f.name
    try:
        result = subprocess.run(  # nosec B607
            [
                "helm",
                "template",
                "fangorn",
                str(CHART_PATH),
                "--namespace",
                TEST_NAMESPACE,
                "-f",
                tpl_path,
                "-f",
                str(COMPONENTS_FILE),
                *(arg for path in global_values(env_name) for arg in ("-f", str(path))),
                "-f",
                str(values_file),
                "-f",
                overrides_path,
            ],
            capture_output=True,  # nosec B607
            text=True,
            check=True,
            timeout=60,
        )
    finally:
        Path(tpl_path).unlink(missing_ok=True)
        Path(overrides_path).unlink(missing_ok=True)
    return [d for d in yaml.safe_load_all(result.stdout) if d is not None]


# ---------------------------------------------------------------------------
# Kubernetes resource parsing
# ---------------------------------------------------------------------------


def parse_memory_gi(value: str) -> float:
    """Convert Kubernetes memory string to GB (float)."""
    value = str(value)
    if value.endswith("Gi"):  # nosec B607
        return float(value[:-2])
    if value.endswith("Mi"):
        return float(value[:-2]) / 1024
    if value.endswith("Ki"):
        return float(value[:-2]) / (1024 * 1024)
    return float(value) / (1024**3)


def parse_cpu(value: str) -> float:
    """Convert Kubernetes CPU string to cores."""
    value = str(value)
    if value.endswith("m"):
        return float(value[:-1]) / 1000
    return float(value)


# ---------------------------------------------------------------------------
# Manifest finders — shared across the render-test modules (network policy,
# resources, HPA, PDB) so each file imports rather than redefining them.
# ---------------------------------------------------------------------------


def find_manifest(manifests: list[dict], kind: str, name_contains: str) -> dict | None:
    """First manifest of `kind` whose metadata.name contains `name_contains`."""
    for doc in manifests:
        if doc.get("kind") == kind and name_contains in doc.get("metadata", {}).get(
            "name", ""
        ):
            return doc
    return None


def egress_ports(netpol: dict) -> list[int]:
    """All egress ports declared on a NetworkPolicy manifest."""
    return [
        p.get("port")
        for rule in netpol.get("spec", {}).get("egress", [])
        for p in rule.get("ports", [])
    ]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _envsubst(template: str, mapping: dict[str, str]) -> str:
    """Bash-style ${VAR} substitution. Unset vars become empty strings."""
    out = template
    for k, v in mapping.items():
        out = out.replace(f"${{{k}}}", v)
    return re.sub(r"\$\{[A-Z0-9_]+\}", "", out)


def never_pulled_foreign_images(
    docs: list[dict], built_repositories: set[str]
) -> list[str]:
    """Images set to `imagePullPolicy: Never` that the local build never produces.

    `Never` means the node must already hold the image. That only holds for the
    images `make build` imports into the cluster, so any other image under it
    fails with ErrImageNeverPull on a fresh cluster.
    """
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            image = node.get("image")
            if (
                node.get("imagePullPolicy") == "Never"
                and isinstance(image, str)
                and image.rsplit(":", 1)[0] not in built_repositories
            ):
                found.add(image)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(docs)
    return sorted(found)
