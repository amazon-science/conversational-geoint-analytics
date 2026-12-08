"""A policed pod that exports traces can reach the OTEL collector.

A NetworkPolicy with an egress section refuses every destination it does not
name, so under an enforcing CNI a pod that sets ``OTEL_EXPORTER_OTLP_ENDPOINT``
loses every span its policy does not let through. Each render below pairs every
policy with the pods it selects and fails when one of them exports to a
collector its policy does not allow.

No policy uses ``ipBlock.except`` either: the VPC CNI enforces an excepted range
as a deny that overrides every other rule of the pod's policies, where upstream
Kubernetes (and k3s) unions the rules, so the same policy would behave
differently on EKS than in development.
"""

from __future__ import annotations

import subprocess  # nosec B404
from urllib.parse import urlparse

import pytest
from helm_test_helpers import (
    AWS_ENV_VALUES_FILES,
    render_aws_env,
    render_local_env,
)

ENDPOINT_VAR = "OTEL_EXPORTER_OTLP_ENDPOINT"


def _render(env_name: str) -> list[dict]:
    return render_local_env() if env_name == "local" else render_aws_env(env_name)


def _pod_template(manifest: dict) -> dict:
    spec = manifest.get("spec") or {}
    if "jobTemplate" in spec:
        spec = spec["jobTemplate"].get("spec") or {}
    return spec.get("template") or {}


def _selected(policy: dict, manifest: dict) -> bool:
    if policy["metadata"].get("namespace") != manifest["metadata"].get("namespace"):
        return False
    selector = policy["spec"]["podSelector"]
    labels = (_pod_template(manifest).get("metadata") or {}).get("labels") or {}
    matches = all(
        labels.get(key) == value
        for key, value in (selector.get("matchLabels") or {}).items()
    )
    for expression in selector.get("matchExpressions") or []:
        assert expression["operator"] == "Exists", expression
        matches = matches and expression["key"] in labels
    return matches


def _collector(manifest: dict) -> tuple[str, int] | None:
    """The (namespace, port) a workload's pods export traces to, if any."""
    containers = (_pod_template(manifest).get("spec") or {}).get("containers") or []
    for container in containers:
        for entry in container.get("env") or []:
            if entry.get("name") == ENDPOINT_VAR and entry.get("value"):
                url = urlparse(entry["value"])
                return url.hostname.split(".")[1], url.port
    return None


def _allows(policy: dict, namespace: str, port: int) -> bool:
    for rule in policy["spec"].get("egress") or []:
        ports = {p.get("port") for p in rule.get("ports") or []}
        if ports and port not in ports:
            continue
        peers = rule.get("to") or []
        if not peers:
            return True
        for peer in peers:
            labels = (peer.get("namespaceSelector") or {}).get("matchLabels") or {}
            if labels.get("kubernetes.io/metadata.name") == namespace:
                return True
            if (peer.get("ipBlock") or {}).get("cidr") == "0.0.0.0/0":
                return True
    return False


def _exporting_pairs(manifests: list[dict]) -> list[tuple[dict, dict]]:
    """Every (egress policy, workload it selects that exports traces)."""
    policies = [m for m in manifests if m.get("kind") == "NetworkPolicy"]
    workloads = [
        m for m in manifests if m.get("kind") in {"Deployment", "CronJob", "Job"}
    ]
    return [
        (policy, workload)
        for policy in policies
        if "Egress" in policy["spec"].get("policyTypes", [])
        for workload in workloads
        if _collector(workload) and _selected(policy, workload)
    ]


def _unreachable_collectors(manifests: list[dict]) -> list[str]:
    blocked = []
    for policy, workload in _exporting_pairs(manifests):
        collector = _collector(workload)
        if not _allows(policy, *collector):
            blocked.append(
                f"{policy['metadata']['name']} -> "
                f"{workload['metadata']['name']} ({collector[0]}:"
                f"{collector[1]})"
            )
    return sorted(blocked)


ENVIRONMENTS = ["local", *sorted(AWS_ENV_VALUES_FILES)]


class TestPolicedPodsReachTheCollector:
    @pytest.mark.parametrize("env_name", ENVIRONMENTS)
    def test_every_exporting_pod_can_send_its_spans(self, env_name: str) -> None:
        assert _unreachable_collectors(_render(env_name)) == []

    @pytest.mark.parametrize("env_name", ENVIRONMENTS)
    def test_the_worker_and_scheduler_policies_are_checked(self, env_name: str) -> None:
        checked = {
            policy["metadata"]["name"]
            for policy, _ in _exporting_pairs(_render(env_name))
        }

        assert {"fangorn-entmoot-worker", "fangorn-script-scheduler"} <= checked

    def test_a_policy_that_omits_the_collector_is_caught(self) -> None:
        labels = {"app.kubernetes.io/component": "worker"}
        policy = {
            "kind": "NetworkPolicy",
            "metadata": {"name": "p"},
            "spec": {
                "podSelector": {"matchLabels": labels},
                "policyTypes": ["Egress"],
                "egress": [{"to": [], "ports": [{"port": 53}]}],
            },
        }
        workload = {
            "kind": "Deployment",
            "metadata": {"name": "w"},
            "spec": {
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "env": [
                                    {
                                        "name": ENDPOINT_VAR,
                                        "value": "http://otel-collector.obs.svc:4317",
                                    }
                                ]
                            }
                        ]
                    },
                },
            },
        }

        assert _unreachable_collectors([policy, workload]) == ["p -> w (obs:4317)"]

    def test_an_endpoint_without_a_port_is_refused_at_render(self) -> None:
        endpoint = "http://otel-collector.fangorn-observability.svc"

        with pytest.raises(subprocess.CalledProcessError) as failed:
            render_local_env({"observability": {"otelEndpoint": endpoint}})

        assert "names no port" in failed.value.stderr


class TestNoPolicyExceptsARange:
    @pytest.mark.parametrize("env_name", ENVIRONMENTS)
    def test_no_ip_block_has_an_except(self, env_name: str) -> None:
        excepting = sorted(
            policy["metadata"]["name"]
            for policy in _render(env_name)
            if policy.get("kind") == "NetworkPolicy"
            for rule in policy["spec"].get("egress") or []
            for peer in rule.get("to") or []
            if (peer.get("ipBlock") or {}).get("except")
        )

        assert excepting == []
