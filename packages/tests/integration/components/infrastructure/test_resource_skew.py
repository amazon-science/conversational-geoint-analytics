"""Validates that Helm-rendered pod resource specs stay within skew bounds.

Shells out to ``helm template`` and checks every container's
requests-vs-limits ratio. Flags configurations where the gap between
requests and limits is large enough that the scheduler can over-pack
nodes — pods get placed based on requests but burst toward limits,
saturating actual node capacity.

Parametrized across all cluster environments that ship a values.yaml.

These tests are static (no cluster, no auth). They carry the ``static``
marker and run in the always-stage ``unit-tests:integration-static`` CI
job with the other infrastructure checks.
"""

import subprocess
from pathlib import Path

import pytest
import yaml
from fixtures.components import COMPONENTS_PATH, find_repo_root

pytestmark = pytest.mark.static

REPO_ROOT = find_repo_root(Path(__file__).resolve())
FANGORN_CHART = REPO_ROOT / "packages/infrastructure/helm/fangorn"
CLUSTERS_DIR = REPO_ROOT / "packages/infrastructure/clusters"

MAX_MEMORY_RATIO = 2.0
MAX_CPU_RATIO = 2.0
MAX_MEMORY_GAP_MI = 8192


def _discover_environments() -> list[str]:
    """Find all cluster environments that ship a standalone values.yaml."""
    envs = []
    for env_dir in sorted(CLUSTERS_DIR.iterdir()):
        if not env_dir.is_dir():
            continue
        if (env_dir / "values.yaml").is_file():
            envs.append(env_dir.name)
    return envs


ENVIRONMENTS = _discover_environments()


def _helm_template(env: str) -> list[dict]:
    env_dir = CLUSTERS_DIR / env
    values_file = env_dir / "values.yaml"

    if not values_file.is_file():
        pytest.skip(f"No values found for env={env}")

    cmd = [
        "helm",
        "template",
        "fangorn",
        str(FANGORN_CHART),
        "-f",
        str(FANGORN_CHART / "values.yaml"),
        "-f",
        str(values_file),
        "-f",
        str(COMPONENTS_PATH),
    ]

    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


def _parse_quantity(value: str) -> float:
    """Parse a Kubernetes resource quantity to a base numeric value.

    Returns memory in MiB, CPU in millicores.
    """
    if not value:
        return 0.0
    value = str(value)
    if value.endswith("Gi"):
        return float(value[:-2]) * 1024
    if value.endswith("Mi"):
        return float(value[:-2])
    if value.endswith("Ki"):
        return float(value[:-2]) / 1024
    if value.endswith("m"):
        return float(value[:-1])
    # Bare number: memory in bytes, CPU in cores
    num = float(value)
    if num > 10:
        return num / (1024 * 1024)
    return num * 1000


def _extract_containers(docs: list[dict]) -> list[dict]:
    """Extract all containers with resource specs from rendered docs."""
    containers = []
    for doc in docs:
        kind = doc.get("kind", "")
        if kind not in ("Deployment", "StatefulSet", "CronJob"):
            continue
        meta_name = (doc.get("metadata") or {}).get("name", "unknown")

        if kind == "CronJob":
            pod_spec = (
                doc
                .get("spec", {})
                .get("jobTemplate", {})
                .get("spec", {})
                .get("template", {})
                .get("spec", {})
            )
        else:
            pod_spec = doc.get("spec", {}).get("template", {}).get("spec", {})

        for container in pod_spec.get("containers", []):
            resources = container.get("resources", {})
            if not resources.get("requests") and not resources.get("limits"):
                continue
            containers.append({
                "workload": f"{kind}/{meta_name}",
                "container": container.get("name", "unnamed"),
                "requests": resources.get("requests", {}),
                "limits": resources.get("limits", {}),
            })
    return containers


@pytest.fixture(scope="module", params=ENVIRONMENTS, ids=ENVIRONMENTS)
def env_render(request) -> tuple[str, list[dict]]:
    env = request.param
    docs = _helm_template(env)
    return env, docs


@pytest.fixture(scope="module")
def env_containers(env_render: tuple[str, list[dict]]) -> tuple[str, list[dict]]:
    env, docs = env_render
    containers = _extract_containers(docs)
    assert containers, f"No containers with resource specs found for env={env}"
    return env, containers


class TestResourceSkew:
    """Validates that resource requests/limits ratios stay within bounds."""

    def test_memory_ratio_within_bounds(self, env_containers: tuple[str, list[dict]]):
        env, containers = env_containers
        violations = []
        for c in containers:
            req = _parse_quantity(c["requests"].get("memory", "0"))
            lim = _parse_quantity(c["limits"].get("memory", "0"))
            if req == 0 or lim == 0:
                continue
            ratio = lim / req
            if ratio > MAX_MEMORY_RATIO:
                violations.append(
                    f"  {c['workload']}/{c['container']}: "
                    f"requests={c['requests']['memory']} limits={c['limits']['memory']} "
                    f"ratio={ratio:.1f}x (max {MAX_MEMORY_RATIO}x)"
                )
        assert not violations, (
            f"[{env}] Memory limits/requests ratio exceeds {MAX_MEMORY_RATIO}x — "
            f"scheduler will over-pack nodes:\n" + "\n".join(violations)
        )

    def test_cpu_ratio_within_bounds(self, env_containers: tuple[str, list[dict]]):
        env, containers = env_containers
        violations = []
        for c in containers:
            req = _parse_quantity(c["requests"].get("cpu", "0"))
            lim = _parse_quantity(c["limits"].get("cpu", "0"))
            if req == 0 or lim == 0:
                continue
            ratio = lim / req
            if ratio > MAX_CPU_RATIO:
                violations.append(
                    f"  {c['workload']}/{c['container']}: "
                    f"requests={c['requests']['cpu']} limits={c['limits']['cpu']} "
                    f"ratio={ratio:.1f}x (max {MAX_CPU_RATIO}x)"
                )
        assert not violations, (
            f"[{env}] CPU limits/requests ratio exceeds {MAX_CPU_RATIO}x — "
            f"scheduler will over-pack nodes:\n" + "\n".join(violations)
        )

    def test_memory_gap_within_bounds(self, env_containers: tuple[str, list[dict]]):
        env, containers = env_containers
        violations = []
        for c in containers:
            req = _parse_quantity(c["requests"].get("memory", "0"))
            lim = _parse_quantity(c["limits"].get("memory", "0"))
            if req == 0 or lim == 0:
                continue
            gap = lim - req
            if gap > MAX_MEMORY_GAP_MI:
                violations.append(
                    f"  {c['workload']}/{c['container']}: "
                    f"requests={c['requests']['memory']} limits={c['limits']['memory']} "
                    f"gap={gap:.0f}Mi (max {MAX_MEMORY_GAP_MI}Mi)"
                )
        assert not violations, (
            f"[{env}] Memory gap (limits - requests) exceeds {MAX_MEMORY_GAP_MI}Mi — "
            f"burst headroom too large:\n" + "\n".join(violations)
        )

    def test_all_containers_have_requests(self, env_containers: tuple[str, list[dict]]):
        env, containers = env_containers
        missing = []
        for c in containers:
            if not c["requests"].get("memory") or not c["requests"].get("cpu"):
                missing.append(
                    f"  {c['workload']}/{c['container']}: "
                    f"memory={c['requests'].get('memory', 'MISSING')} "
                    f"cpu={c['requests'].get('cpu', 'MISSING')}"
                )
        assert not missing, (
            f"[{env}] Containers missing resource requests (scheduler cannot "
            f"bin-pack without them):\n" + "\n".join(missing)
        )

    def test_all_containers_have_limits(self, env_containers: tuple[str, list[dict]]):
        env, containers = env_containers
        missing = []
        for c in containers:
            if not c["limits"].get("memory"):
                missing.append(
                    f"  {c['workload']}/{c['container']}: memory limit MISSING"
                )
        assert not missing, (
            f"[{env}] Containers missing memory limits (unbounded burst causes "
            f"OOMKills on co-located pods):\n" + "\n".join(missing)
        )


class TestTopologySpread:
    """Validates that multi-replica workloads have anti-affinity constraints."""

    def test_multi_replica_has_topology_spread(
        self, env_render: tuple[str, list[dict]]
    ):
        env, docs = env_render
        violations = []
        for doc in docs:
            if doc.get("kind") != "Deployment":
                continue
            meta_name = (doc.get("metadata") or {}).get("name", "unknown")
            spec = doc.get("spec", {})
            replicas = spec.get("replicas", 1)
            if replicas <= 1:
                continue
            pod_spec = spec.get("template", {}).get("spec", {})
            constraints = pod_spec.get("topologySpreadConstraints", [])
            has_hostname_spread = any(
                c.get("topologyKey") == "kubernetes.io/hostname" for c in constraints
            )
            if not has_hostname_spread:
                violations.append(
                    f"  {meta_name}: replicas={replicas} but no "
                    f"topologySpreadConstraint on kubernetes.io/hostname"
                )
        assert not violations, (
            f"[{env}] Multi-replica Deployments without topology spread will "
            f"stack on one node, compounding the burst-vs-request skew:\n"
            + "\n".join(violations)
        )
