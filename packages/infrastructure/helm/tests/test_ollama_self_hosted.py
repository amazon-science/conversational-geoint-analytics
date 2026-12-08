"""Render-suite coverage for the self-hosted Ollama model server.

Ollama serves a small, tool-capable model (default llama3.2:3b) that LiteLLM
proxies behind the OpenAI chat-completions API.
"""

from __future__ import annotations

import pytest
import yaml
from helm_test_helpers import (
    CLUSTERS_DIR,
    egress_ports,
    find_manifest,
    helm_template_cluster,
    helm_template_with_values,
    render_local_env,
)

_OLLAMA_PORT = 11434

# The fork keeps the self-hosted path off in clusters/local; a developer opts in
# with both switches.
_LOCAL_OPT_IN = {"ollama": {"enabled": True}, "litellm": {"enabled": True}}


def _deployment(manifests: list[dict], component: str) -> dict | None:
    """Exact-name Deployment lookup — never substring.

    find_manifest substring-matches, and "entmoot" matches
    fangorn-entmoot-worker (which sorts first in the rendered output), so this
    would never resolve to the API deployment. Mirrors
    test_litellm_openai_compatible.py::_deployment.
    """
    for doc in manifests:
        if (
            doc.get("kind") == "Deployment"
            and doc.get("metadata", {}).get("name") == f"fangorn-{component}"
        ):
            return doc
    return None


def _secret_key_ref(env: list[dict], name: str) -> dict | None:
    for entry in env:
        if entry.get("name") == name:
            return (entry.get("valueFrom") or {}).get("secretKeyRef")
    return None


_SAMPLE_LITELLM_CONFIG = (
    "model_list:\n"
    "  - model_name: llama3.2-3b\n"
    "    litellm_params:\n"
    "      model: openai/llama3.2:3b\n"
    "      api_base: http://fangorn-ollama:11434/v1\n"
)


def _enabled_values() -> dict:
    """Enable both the model server and the proxy that fronts it."""
    return {
        "ollama": {"enabled": True},
        "litellm": {"enabled": True, "config": _SAMPLE_LITELLM_CONFIG},
    }


class TestDefaultsAreInert:
    """A Bedrock-only deploy (chart defaults) renders no Ollama resources."""

    def test_no_ollama_resources_by_default(self) -> None:
        manifests = helm_template_with_values({})
        ollama = [
            doc
            for doc in manifests
            if "ollama" in doc.get("metadata", {}).get("name", "")
        ]
        assert ollama == []


class TestEnabledRendersTheServer:
    """Enabling ollama renders the Deployment, Service, and NetworkPolicy."""

    def test_core_resources_render(self) -> None:
        manifests = helm_template_with_values(_enabled_values())
        assert find_manifest(manifests, "Deployment", "ollama") is not None
        assert find_manifest(manifests, "Service", "ollama") is not None
        assert find_manifest(manifests, "NetworkPolicy", "ollama") is not None

    def test_service_exposes_the_inference_port(self) -> None:
        manifests = helm_template_with_values(_enabled_values())
        svc = find_manifest(manifests, "Service", "ollama")
        ports = {p["port"] for p in svc["spec"]["ports"]}
        assert _OLLAMA_PORT in ports

    def test_served_model_is_pulled_at_startup(self) -> None:
        """The image ships no weights — a postStart hook pulls the model."""
        manifests = helm_template_with_values(_enabled_values())
        dep = find_manifest(manifests, "Deployment", "ollama")
        container = dep["spec"]["template"]["spec"]["containers"][0]
        post_start = container["lifecycle"]["postStart"]["exec"]["command"]
        joined = " ".join(post_start)
        assert "ollama pull" in joined
        assert "llama3.2:3b" in joined
        assert "ollama list" in joined and joined.index("ollama list") < joined.index(
            "ollama pull"
        )

    def test_default_model_is_the_cpu_friendly_tool_capable_default(self) -> None:
        manifests = helm_template_with_values(_enabled_values())
        dep = find_manifest(manifests, "Deployment", "ollama")
        probe = dep["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]
        joined = " ".join(probe["exec"]["command"])
        assert "llama3.2:3b" in joined


class TestNetworkIsolation:
    """Ollama is unauthenticated — the NetworkPolicy IS its access control."""

    def test_ingress_only_from_litellm(self) -> None:
        manifests = helm_template_with_values(_enabled_values())
        netpol = find_manifest(manifests, "NetworkPolicy", "ollama")
        ingress = netpol["spec"]["ingress"]
        # Exactly one ingress rule, from the litellm component only.
        assert len(ingress) == 1
        selectors = [
            peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"]
            for peer in ingress[0]["from"]
        ]
        assert selectors == ["litellm"]

    def test_egress_allows_dns_and_registry_pull(self) -> None:
        """First-boot `ollama pull` needs DNS + HTTPS to the model registry."""
        manifests = helm_template_with_values(_enabled_values())
        netpol = find_manifest(manifests, "NetworkPolicy", "ollama")
        ports = egress_ports(netpol)
        assert 53 in ports
        assert 443 in ports


class TestLitellmReachesOllama:
    """The proxy's egress must permit the in-cluster, non-443 Ollama backend."""

    def test_litellm_egress_includes_ollama_port(self) -> None:
        manifests = helm_template_with_values({
            "ollama": {"enabled": True},
            "litellm": {
                "enabled": True,
                "config": _SAMPLE_LITELLM_CONFIG,
                "extraEgress": [
                    {
                        "to": [
                            {
                                "podSelector": {
                                    "matchLabels": {
                                        "app.kubernetes.io/component": "ollama"
                                    }
                                }
                            }
                        ],
                        "ports": [{"protocol": "TCP", "port": _OLLAMA_PORT}],
                    }
                ],
            },
        })
        netpol = find_manifest(manifests, "NetworkPolicy", "litellm")
        assert _OLLAMA_PORT in egress_ports(netpol)


class TestLocalOverlayWiresTheWholePath:
    """The committed local overlay leaves the path off, and opting in renders it
    end to end, so the opt-in cannot silently break on `make dev`, independent
    of any live cluster."""

    def _env_value(self, env: list[dict], name: str) -> str | None:
        for entry in env:
            if entry.get("name") == name:
                return entry.get("value")
        return None

    def test_local_overlay_leaves_the_path_off(self) -> None:
        manifests = render_local_env()

        assert find_manifest(manifests, "Deployment", "ollama") is None
        assert find_manifest(manifests, "Deployment", "litellm") is None
        dep = _deployment(manifests, "entmoot")
        assert dep is not None, "entmoot Deployment not rendered"
        env = dep["spec"]["template"]["spec"]["containers"][0].get("env", [])
        assert self._env_value(env, "ENTMOOT_OPENAI_BASE_URL") is None

    def test_opting_in_enables_ollama_litellm_and_entmoot_base_url(self) -> None:
        manifests = render_local_env(_LOCAL_OPT_IN)

        # Both halves of the self-hosted path render.
        assert find_manifest(manifests, "Deployment", "ollama") is not None
        assert find_manifest(manifests, "Deployment", "litellm") is not None

        # Entmoot (the API, not the worker) is pointed at the in-cluster
        # proxy, not Bedrock.
        dep = _deployment(manifests, "entmoot")
        assert dep is not None, "entmoot Deployment not rendered"
        env = dep["spec"]["template"]["spec"]["containers"][0].get("env", [])
        base_url = self._env_value(env, "ENTMOOT_OPENAI_BASE_URL")
        assert base_url is not None
        assert base_url.endswith("-litellm:4000/v1")


@pytest.mark.parametrize("cluster", ["local", "review"])
def test_entmoot_and_litellm_share_the_master_key(cluster: str) -> None:
    """Entmoot's ENTMOOT_OPENAI_API_KEY and the proxy's LITELLM_MASTER_KEY
    must read the same secretKeyRef (name AND key), or the adapter sends its
    placeholder key and every call 401s. Asserted as a cross-manifest
    identity, not just "both set". Both overlays wire the two sides
    independently, so each is checked (local with the opt-in switched on).
    """
    manifests = (
        render_local_env(_LOCAL_OPT_IN)
        if cluster == "local"
        else helm_template_cluster(cluster)
    )

    litellm_dep = _deployment(manifests, "litellm")
    assert litellm_dep is not None, "litellm Deployment not rendered"
    litellm_env = litellm_dep["spec"]["template"]["spec"]["containers"][0].get(
        "env", []
    )
    proxy_ref = _secret_key_ref(litellm_env, "LITELLM_MASTER_KEY")
    assert proxy_ref is not None, "litellm did not render LITELLM_MASTER_KEY"

    entmoot_dep = _deployment(manifests, "entmoot")
    assert entmoot_dep is not None, "entmoot Deployment not rendered"
    entmoot_env = entmoot_dep["spec"]["template"]["spec"]["containers"][0].get(
        "env", []
    )
    adapter_ref = _secret_key_ref(entmoot_env, "ENTMOOT_OPENAI_API_KEY")
    assert adapter_ref is not None, (
        "entmoot did not render ENTMOOT_OPENAI_API_KEY — "
        "entmoot.openaiCompatible.apiKeySecret is unset"
    )

    assert adapter_ref["name"] == proxy_ref["name"]
    assert adapter_ref["key"] == proxy_ref["key"]


def test_the_review_master_key_is_generated_in_cluster_not_committed() -> None:
    """Review's LiteLLM key comes from an ESO Password generator, generated once.

    No plain Secret (so no committed key) creates litellm-dev-secret.
    """
    path = CLUSTERS_DIR / "review" / "platform.yaml"
    docs = [d for d in yaml.safe_load_all(path.read_text()) if d]

    assert not [
        d
        for d in docs
        if d["kind"] == "Secret" and d["metadata"]["name"] == "litellm-dev-secret"
    ]
    (external,) = [
        d
        for d in docs
        if d["kind"] == "ExternalSecret"
        and d["spec"]["target"]["name"] == "litellm-dev-secret"
    ]
    assert external["spec"]["refreshInterval"] == "0"
    (source,) = external["spec"]["dataFrom"]
    generator = source["sourceRef"]["generatorRef"]
    assert generator["kind"] == "Password"
    assert [
        d
        for d in docs
        if d["kind"] == "Password" and d["metadata"]["name"] == generator["name"]
    ]
    assert source["rewrite"] == [
        {"regexp": {"source": "password", "target": "master-key"}}
    ]
