"""Render tests: the production UI sends the browser where the browser can go.

The UI sends the browser to `NEXT_PUBLIC_KEYCLOAK_URL` to sign in, and its own
server exchanges the code at `KEYCLOAK_INTERNAL_URL` when that is set, else at
the same URL. With Keycloak inside the cluster those two differ: the browser
reaches it at `externalAuth.keycloak.issuerUrl`, the URL its tokens name as
issuer and the one Warden checks, and the pods at `externalAuth.keycloak.url`.
Giving the browser `url`, an in-cluster name, makes sign-in impossible.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import find_manifest, helm_template_with_values

_IN_CLUSTER = "http://fangorn-auth-keycloak.fangorn-auth.svc.cluster.local:8080"
_BROWSER = "http://localhost:8080"


def _ui_env(keycloak: dict) -> dict[str, str]:
    docs = helm_template_with_values({
        "database": {"host": "postgres", "superuserSecretName": "db"},
        "objectStorage": {"bucket": "bucket"},
        "externalAuth": {
            "provider": "keycloak",
            "keycloak": {"realm": "fangorn", "clientId": "fangorn-ui", **keycloak},
        },
        "valkey": {"mode": "off", "url": "redis://valkey:6379"},
        "ui": {"enabled": True},
    })
    ui = find_manifest(docs, "Deployment", "-ui")
    assert ui, "no UI Deployment rendered"
    (container,) = ui["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e.get("value") for e in container["env"] if "value" in e}


class TestKeycloakUrls:
    def test_the_browser_gets_the_issuer_and_the_server_the_cluster_url(self):
        env = _ui_env({"url": _IN_CLUSTER, "issuerUrl": _BROWSER})
        assert env["NEXT_PUBLIC_KEYCLOAK_URL"] == _BROWSER
        assert env["KEYCLOAK_INTERNAL_URL"] == _IN_CLUSTER

    def test_internal_url_wins_for_the_server(self):
        other = "http://keycloak.auth:8080"
        env = _ui_env({"url": _IN_CLUSTER, "issuerUrl": _BROWSER, "internalUrl": other})
        assert env["NEXT_PUBLIC_KEYCLOAK_URL"] == _BROWSER
        assert env["KEYCLOAK_INTERNAL_URL"] == other

    @pytest.mark.parametrize("issuer", ["", "https://auth.example.com"])
    def test_one_url_for_both_sets_no_internal_url(self, issuer: str):
        """A Keycloak both reach at one address renders as it always did."""
        url = issuer or "https://auth.example.com"
        env = _ui_env({"url": url, "issuerUrl": issuer})
        assert env["NEXT_PUBLIC_KEYCLOAK_URL"] == url
        assert "KEYCLOAK_INTERNAL_URL" not in env
