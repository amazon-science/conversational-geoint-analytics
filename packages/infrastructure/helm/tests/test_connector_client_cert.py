"""Per-server mTLS client-cert (NPE cert) mount for MCP connectors.

A connector whose upstream API authenticates the caller with a client cert (an
NPE cert) declares `clientCert.secretName` on its `roots.<kind>.servers[]` entry.
The chart must then mount that secret's cert+key into the pod AND set the
connector's `ROOTS_<TYPE>_CLIENT_CERT_PATH` / `_CLIENT_KEY_PATH` env vars to the
mounted paths — the convention the connector config reads (`client_cert_path` /
`client_key_path`). With no `clientCert` block, none of that renders.

This is the delivery half of the mTLS story; the code half is the connector
config + httpx `cert=` (e.g. `roots/openapi/config.py`). Server-cert trust is a
separate, global concern (the CA bundle), not exercised here.
"""

from __future__ import annotations

import yaml
from helm_test_helpers import helm_template_with_values

_RES = {
    "requests": {"cpu": "100m", "memory": "128Mi"},
    "limits": {"cpu": "100m", "memory": "128Mi"},
}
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


def _components() -> dict:
    from helm_test_helpers import COMPONENTS_FILE

    return yaml.safe_load(COMPONENTS_FILE.read_text())


def _render(server: dict) -> list[dict]:
    components = _components()
    # A server renders only when its name is a components.yaml key (the
    # component gate) — exactly the entry an operator adds for a new connector.
    components.setdefault("components", {})[server["name"]] = {}
    values = {
        **_GLOBALS,
        **components,
        "roots": {"openapi": {"servers": [server]}},
    }
    return helm_template_with_values(values)


def _deploy(docs: list[dict], name_contains: str) -> dict:
    for d in docs:
        if d.get("kind") == "Deployment" and name_contains in (
            d.get("metadata", {}).get("name", "")
        ):
            return d
    raise AssertionError(f"no Deployment matching {name_contains!r}")


def _container(dep: dict) -> dict:
    return dep["spec"]["template"]["spec"]["containers"][0]


class TestClientCertMount:
    def _server(self, **overrides) -> dict:
        base = {
            "name": "roots-openapi-secure",
            "routePath": "secure",
            "resources": _RES,
            "env": {"ROOTS_OPENAPI_SPEC_URL": "https://api.example.gov/openapi.json"},
        }
        base.update(overrides)
        return base

    def test_client_cert_secret_is_mounted_and_env_set(self):
        docs = _render(
            self._server(
                clientCert={
                    "secretName": "myapi-npe-cert",
                    "certKey": "tls.crt",
                    "keyKey": "tls.key",
                    "mountPath": "/etc/fangorn/client-cert",
                }
            )
        )
        dep = _deploy(docs, "roots-openapi-secure")
        spec = dep["spec"]["template"]["spec"]

        # Volume from the named secret.
        vol = next(v for v in spec["volumes"] if v["name"] == "client-cert")
        assert vol["secret"]["secretName"] == "myapi-npe-cert"

        # Read-only mount at the requested path.
        c = _container(dep)
        mount = next(m for m in c["volumeMounts"] if m["name"] == "client-cert")
        assert mount["mountPath"] == "/etc/fangorn/client-cert"
        assert mount["readOnly"] is True

        # Env vars point at the mounted files, following the connector's prefix.
        env = {e["name"]: e.get("value") for e in c["env"]}
        assert (
            env["ROOTS_OPENAPI_CLIENT_CERT_PATH"] == "/etc/fangorn/client-cert/tls.crt"
        )
        assert (
            env["ROOTS_OPENAPI_CLIENT_KEY_PATH"] == "/etc/fangorn/client-cert/tls.key"
        )

    def test_defaults_when_only_secret_name_given(self):
        docs = _render(self._server(clientCert={"secretName": "npe"}))
        c = _container(_deploy(docs, "roots-openapi-secure"))
        env = {e["name"]: e.get("value") for e in c["env"]}
        # kubernetes.io/tls default keys + default mount path.
        assert (
            env["ROOTS_OPENAPI_CLIENT_CERT_PATH"] == "/etc/fangorn/client-cert/tls.crt"
        )
        assert (
            env["ROOTS_OPENAPI_CLIENT_KEY_PATH"] == "/etc/fangorn/client-cert/tls.key"
        )

    def test_no_client_cert_block_mounts_nothing(self):
        docs = _render(self._server())
        dep = _deploy(docs, "roots-openapi-secure")
        c = _container(dep)
        vols = {v["name"] for v in dep["spec"]["template"]["spec"].get("volumes", [])}
        mounts = {m["name"] for m in c.get("volumeMounts", [])}
        env_names = {e["name"] for e in c["env"]}
        assert "client-cert" not in vols
        assert "client-cert" not in mounts
        assert "ROOTS_OPENAPI_CLIENT_CERT_PATH" not in env_names
