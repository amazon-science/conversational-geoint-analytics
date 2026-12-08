"""Render-suite coverage for the LiteLLM proxy + openai_compatible chart surface."""

from __future__ import annotations

import subprocess

import pytest
from helm_test_helpers import find_manifest, helm_template_with_values

_SAMPLE_CONFIG = (
    "model_list:\n"
    "  - model_name: gemma-3-27b-it\n"
    "    litellm_params:\n"
    "      model: openai/gemma-3-27b-it\n"
    "      api_base: http://ollama:11434/v1\n"
)
_CERT_MOUNT = "/etc/entmoot/openai-certs"


def _deployment(manifests: list[dict], component: str) -> dict | None:
    """Exact-name Deployment lookup — never substring.

    find_manifest substring-matches, and "entmoot" matches
    fangorn-entmoot-worker (which sorts first in the rendered output), so the
    API deployment would never be the one under test. Mirrors
    test_entmoot_service_accounts.py::_deployment.
    """
    for doc in manifests:
        if (
            doc.get("kind") == "Deployment"
            and doc.get("metadata", {}).get("name") == f"fangorn-{component}"
        ):
            return doc
    return None


def _entmoot_env(manifests: list[dict], component: str) -> list[dict]:
    """The container env list for the entmoot or entmoot-worker Deployment."""
    dep = _deployment(manifests, component)
    assert dep is not None, f"{component} Deployment not rendered"
    containers = dep["spec"]["template"]["spec"]["containers"]
    return containers[0].get("env") or []


def _env_value(env: list[dict], name: str) -> str | None:
    for entry in env:
        if entry.get("name") == name:
            return entry.get("value")
    return None


def _env_names(env: list[dict]) -> set[str]:
    return {entry.get("name") for entry in env}


class TestDefaultsAreInert:
    """A Bedrock-only deploy (chart defaults) renders nothing new."""

    def test_no_litellm_resources_by_default(self) -> None:
        manifests = helm_template_with_values({})

        litellm_kinds = [
            doc
            for doc in manifests
            if "litellm" in doc.get("metadata", {}).get("name", "")
        ]
        assert litellm_kinds == []

    def test_no_openai_env_on_entmoot_or_worker_by_default(self) -> None:
        manifests = helm_template_with_values({})

        for component in ("entmoot", "entmoot-worker"):
            env_names = _env_names(_entmoot_env(manifests, component))
            openai_vars = {
                n for n in env_names if n and n.startswith("ENTMOOT_OPENAI_")
            }
            assert openai_vars == set(), f"{component} leaked {openai_vars}"


class TestEmptyConfigAborts:
    """litellm.enabled=true with no config is a hard render error."""

    def test_enabled_without_config_fails_the_render(self) -> None:
        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            helm_template_with_values({"litellm": {"enabled": True, "config": ""}})

        assert "litellm.config is empty" in excinfo.value.stderr

    def test_enabled_with_config_renders_the_proxy(self) -> None:
        manifests = helm_template_with_values({
            "litellm": {"enabled": True, "config": _SAMPLE_CONFIG}
        })

        assert find_manifest(manifests, "Deployment", "litellm") is not None
        assert find_manifest(manifests, "Service", "litellm") is not None


class TestObservability:
    """litellm sits on the inference path like its six sibling Deployments —
    same OTEL gate, so a slow/failing upstream call isn't a trace gap."""

    def test_otel_endpoint_set_when_observability_enabled(self) -> None:
        manifests = helm_template_with_values({
            "litellm": {"enabled": True, "config": _SAMPLE_CONFIG},
            "observability": {
                "enabled": True,
                "otelEndpoint": "http://otel-collector:4317",
            },
        })

        env = _entmoot_env(manifests, "litellm")
        assert (
            _env_value(env, "OTEL_EXPORTER_OTLP_ENDPOINT")
            == "http://otel-collector:4317"
        )

    def test_no_otel_env_when_observability_disabled(self) -> None:
        manifests = helm_template_with_values({
            "litellm": {"enabled": True, "config": _SAMPLE_CONFIG},
            "observability": {"enabled": False},
        })

        env = _entmoot_env(manifests, "litellm")
        assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in _env_names(env)


class TestBaseUrlPrecedence:
    """fangorn.openaiCompatibleEnv base-URL resolution."""

    def test_explicit_base_url_beats_in_cluster_litellm(self) -> None:
        manifests = helm_template_with_values({
            "litellm": {"enabled": True, "config": _SAMPLE_CONFIG},
            "entmoot": {"openaiCompatible": {"baseUrl": "https://gateway.example/v1"}},
        })

        env = _entmoot_env(manifests, "entmoot")
        assert (
            _env_value(env, "ENTMOOT_OPENAI_BASE_URL") == "https://gateway.example/v1"
        )

    def test_falls_back_to_in_cluster_litellm_url(self) -> None:
        manifests = helm_template_with_values({
            "litellm": {"enabled": True, "config": _SAMPLE_CONFIG}
        })

        env = _entmoot_env(manifests, "entmoot")
        base_url = _env_value(env, "ENTMOOT_OPENAI_BASE_URL")
        assert base_url is not None
        assert base_url.endswith("-litellm:4000/v1")

    def test_nothing_emitted_when_neither_source_is_set(self) -> None:

        manifests = helm_template_with_values({"litellm": {"enabled": False}})

        for component in ("entmoot", "entmoot-worker"):
            env = _entmoot_env(manifests, component)
            assert _env_value(env, "ENTMOOT_OPENAI_BASE_URL") is None


class TestClientCertCrossTemplateInvariant:
    """The cert env paths must agree with the mounted volume, and gating must
    decide whether the cert volume exists at all."""

    def _values_with_cert(self) -> dict:
        return {
            "litellm": {"enabled": True, "config": _SAMPLE_CONFIG},
            "entmoot": {
                "openaiCompatible": {
                    "clientCertSecret": {
                        "name": "openai-npe-cert",
                    }
                }
            },
        }

    def test_cert_env_paths_match_the_volume_mount(self) -> None:
        manifests = helm_template_with_values(self._values_with_cert())
        dep = _deployment(manifests, "entmoot")
        container = dep["spec"]["template"]["spec"]["containers"][0]
        env = _entmoot_env(manifests, "entmoot")

        cert_path = _env_value(env, "ENTMOOT_OPENAI_CLIENT_CERT")
        key_path = _env_value(env, "ENTMOOT_OPENAI_CLIENT_KEY")
        assert cert_path == f"{_CERT_MOUNT}/tls.crt"
        assert key_path == f"{_CERT_MOUNT}/tls.key"
        # No per-connector CA path: trusting a private-PKI gateway server cert
        # goes through global.caBundle, not a clientCertSecret CA key.
        assert _env_value(env, "ENTMOOT_OPENAI_CA_CERT") is None

        mounts = container.get("volumeMounts", [])
        cert_mount = next(
            (m for m in mounts if m.get("name") == "openai-client-cert"), None
        )
        assert cert_mount is not None, "cert env set but no volumeMount rendered"
        assert cert_mount["mountPath"] == _CERT_MOUNT

        volumes = dep["spec"]["template"]["spec"].get("volumes", [])
        assert any(v.get("name") == "openai-client-cert" for v in volumes)

    def test_no_cert_volume_without_a_cert_secret(self) -> None:
        manifests = helm_template_with_values({
            "litellm": {"enabled": True, "config": _SAMPLE_CONFIG}
        })
        dep = _deployment(manifests, "entmoot")
        pod_spec = dep["spec"]["template"]["spec"]
        container = pod_spec["containers"][0]

        env_names = _env_names(_entmoot_env(manifests, "entmoot"))
        assert "ENTMOOT_OPENAI_CLIENT_CERT" not in env_names
        mounts = container.get("volumeMounts", [])
        assert all(m.get("name") != "openai-client-cert" for m in mounts)
        volumes = pod_spec.get("volumes", [])
        assert all(v.get("name") != "openai-client-cert" for v in volumes)
