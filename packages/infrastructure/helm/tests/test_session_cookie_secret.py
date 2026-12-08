"""Render tests: Warden takes the UI's cookie key, client and test-seed flag.

Warden accepts a better-auth session cookie at ``/token/sessions`` and
``/ext-authz`` only if its HMAC verifies under the UI's better-auth secret (its
``JWT_SECRET``), so Warden must read that secret from exactly the source the
UI's own pod reads it, in every render mode and cluster: a different key logs
everybody out, none refuses every cookie.

Warden's identity store admits only the UI's own IdP client, so
``WARDEN_IDENTITY_STORE_PRINCIPALS`` must name the client the UI's pod gets as
``WARDEN_SERVICE_CLIENT_ID`` — as its token names it: Keycloak
``service-account-<client>``, Cognito the client id.

The UI's E2E test seed sets its users' role through ``PUT
/user/{id}/seeded-role``, which Warden mounts only with
``WARDEN_TEST_SEED_ENABLED`` — rendered exactly where the UI's
``ENABLE_TEST_SEED`` is on.
"""

from __future__ import annotations

import copy
import json

import pytest
from helm_test_helpers import (
    AWS_ENV_VALUES_FILES,
    deep_merge,
    find_manifest,
    helm_template_with_values,
    render_aws_env,
    render_local_env,
)

_BASE = {
    "global": {"replicaCount": 1, "imagePullPolicy": "Never"},
    "database": {
        "host": "postgres",
        "name": "fangorn",
        "superuserSecretName": "db",  # pragma: allowlist secret
    },
    "objectStorage": {"bucket": "bucket"},
    "externalAuth": {
        "provider": "keycloak",
        "keycloak": {
            "url": "http://keycloak",
            "issuerUrl": "http://keycloak",
            "realm": "fangorn",
        },
    },
    "valkey": {"mode": "off", "url": "redis://valkey:6379"},
    "entmoot": {"enabled": False},
    "ui": {"enabled": True},
    "warden": {"enabled": True},
    "dbInit": {"enabled": False},
    "mlops": {"enabled": False, "namespace": "fangorn-mlops"},
}


def _with(overlay: dict) -> dict:
    return deep_merge(copy.deepcopy(_BASE), overlay)


def _container_env(manifests: list[dict], name: str) -> list[dict]:
    deployment = find_manifest(manifests, "Deployment", name)
    assert deployment is not None, f"no {name} Deployment rendered"
    return deployment["spec"]["template"]["spec"]["containers"][0]["env"]


def _ui_session_secret(manifests: list[dict]) -> dict | None:
    """The UI's effective JWT_SECRET source: the last entry wins in a pod."""
    env = [e for e in _container_env(manifests, "ui") if e["name"] == "JWT_SECRET"]
    if not env:
        return None
    return {k: v for k, v in env[-1].items() if k != "name"}


def _warden_env(manifests: list[dict]) -> dict[str, dict]:
    env = _container_env(manifests, "warden")
    names = [e["name"] for e in env]
    duplicated = {n for n in names if names.count(n) > 1}
    assert not duplicated, f"Warden env has duplicates: {sorted(duplicated)}"
    return {e["name"]: e for e in env}


def _warden_session_secret(manifests: list[dict]) -> dict | None:
    entry = _warden_env(manifests).get("WARDEN_SESSION_COOKIE_SECRET")
    return None if entry is None else {k: v for k, v in entry.items() if k != "name"}


def _ui_env_value(manifests: list[dict], name: str) -> dict | None:
    """The UI's effective source for ``name``: the last entry wins in a pod."""
    env = [e for e in _container_env(manifests, "ui") if e["name"] == name]
    if not env:
        return None
    return {k: v for k, v in env[-1].items() if k != "name"}


def _assert_warden_admits_the_uis_client(manifests: list[dict]) -> None:
    """Warden's identity-store allowlist is exactly the UI's service client."""
    warden = _warden_env(manifests)
    provider = warden["WARDEN_AUTH_PROVIDER"]["value"]
    prefix = "service-account-" if provider == "keycloak" else ""
    ui_client = _ui_env_value(manifests, "WARDEN_SERVICE_CLIENT_ID") or {}
    principals = warden.get("WARDEN_IDENTITY_STORE_PRINCIPALS")

    if "valueFrom" in ui_client:
        names = [e["name"] for e in _container_env(manifests, "warden")]
        client = warden["FANGORN_UI_SERVICE_CLIENT_ID"]
        assert client["valueFrom"] == ui_client["valueFrom"]
        # $(VAR) expands only from an entry defined earlier in the list.
        assert names.index("FANGORN_UI_SERVICE_CLIENT_ID") < names.index(
            "WARDEN_IDENTITY_STORE_PRINCIPALS"
        )
        expected = [f"{prefix}$(FANGORN_UI_SERVICE_CLIENT_ID)"]
        assert json.loads(principals["value"]) == expected
    elif ui_client.get("value"):
        expected = [f"{prefix}{ui_client['value']}"]
        assert json.loads(principals["value"]) == expected
    else:
        assert principals is None, "the UI has no client, so Warden admits no one"


def _assert_test_seed_matches_the_ui(manifests: list[dict]) -> None:
    """Warden mounts the seed route exactly where the UI's lib/env.ts turns
    its test seed on: ENABLE_TEST_SEED or FANGORN_LOCAL_DEV is "true"."""
    ui_seed = any(
        (_ui_env_value(manifests, name) or {}).get("value") == "true"
        for name in ("ENABLE_TEST_SEED", "FANGORN_LOCAL_DEV")
    )
    warden_seed = _warden_env(manifests).get("WARDEN_TEST_SEED_ENABLED")
    if ui_seed:
        assert warden_seed == {"name": "WARDEN_TEST_SEED_ENABLED", "value": "true"}
    else:
        assert warden_seed is None


_COGNITO = {
    "externalAuth": {
        "provider": "cognito",
        "cognito": {
            "region": "us-east-1",
            "userPoolId": "pool",
            "clientId": "c",
            "domain": "https://auth.example.com",
        },
    }
}

#: Every render mode the UI's env precedence distinguishes.
RENDER_MODES = {
    "keycloak-auth-secret": _BASE,
    "keycloak-machine-client": _with({
        "externalAuth": {"keycloak": {"machineClientId": "ui-client"}}
    }),
    "cognito-auth-secret": _with(_COGNITO),
    "cognito-machine-client": _with(
        deep_merge(_COGNITO, {"externalAuth": {"cognito": {"machineClientId": "m"}}})
    ),
    "env-from-secrets": _with({
        "ui": {
            "envFromSecrets": [
                {
                    "name": "JWT_SECRET",
                    "secretName": "custom-auth",
                    "key": "session-key",
                },
                {"name": "WARDEN_SERVICE_CLIENT_ID", "secretName": "ids", "key": "ui"},
            ]
        }
    }),
    "literal-under-the-auth-secret": _with({
        "ui": {
            "env": {
                "JWT_SECRET": "literal-standalone",
                "WARDEN_SERVICE_CLIENT_ID": "shadowed-by-provider",
                "ENABLE_TEST_SEED": "true",
            }
        }
    }),
    "env-from-secrets-over-a-literal": _with({
        "ui": {
            "env": {"JWT_SECRET": "shadowed", "WARDEN_SERVICE_CLIENT_ID": "lit"},
            "envFromSecrets": [
                {"name": "JWT_SECRET", "secretName": "custom-auth", "key": "k"}
            ],
        }
    }),
    "hot-reload-literal": _with({
        "global": {"hostSourcePath": "/app"},
        "ui": {
            "hotReload": {"enabled": True},
            "env": {
                "JWT_SECRET": "literal-dev-secret",
                "WARDEN_SERVICE_CLIENT_ID": "dev-client",
                "ENABLE_TEST_SEED": "true",
            },
        },
    }),
}


class TestWardenVerifiesTheUisSessionCookie:
    @pytest.mark.parametrize(
        "values", list(RENDER_MODES.values()), ids=list(RENDER_MODES)
    )
    def test_warden_reads_the_secret_the_ui_signs_with(self, values):
        manifests = helm_template_with_values(values)

        ui_secret = _ui_session_secret(manifests)
        assert ui_secret is not None
        assert _warden_session_secret(manifests) == ui_secret

    def test_nothing_to_verify_without_the_ui(self):
        manifests = helm_template_with_values(_with({"ui": {"enabled": False}}))

        assert _warden_session_secret(manifests) is None


@pytest.mark.parametrize("env_name", sorted(AWS_ENV_VALUES_FILES))
def test_every_aws_env_gives_warden_the_uis_session_secret(env_name):
    manifests = render_aws_env(env_name)

    ui_secret = _ui_session_secret(manifests)
    assert ui_secret is not None, f"{env_name}: the UI has no JWT_SECRET"
    assert _warden_session_secret(manifests) == ui_secret


def test_the_local_cluster_gives_warden_the_uis_session_secret():
    manifests = render_local_env()

    assert _ui_session_secret(manifests) == {"value": "local-deploy-secret"}
    assert _warden_session_secret(manifests) == {"value": "local-deploy-secret"}


class TestWardenAdmitsOnlyTheUisClient:
    @pytest.mark.parametrize(
        "values", list(RENDER_MODES.values()), ids=list(RENDER_MODES)
    )
    def test_allowlist_is_the_uis_client(self, values):
        _assert_warden_admits_the_uis_client(helm_template_with_values(values))

    @pytest.mark.parametrize("env_name", sorted(AWS_ENV_VALUES_FILES))
    def test_every_aws_env_admits_the_uis_client(self, env_name):
        _assert_warden_admits_the_uis_client(render_aws_env(env_name))

    @pytest.mark.parametrize("env_name", sorted(AWS_ENV_VALUES_FILES))
    def test_aws_test_envs_admit_the_integration_suites_client(self, env_name):
        """The integration suite's Cognito service client is the admin test
        client (COGNITO_TEST_CLIENTS), so the UI — and Warden — use it too."""
        client = _warden_env(render_aws_env(env_name))["FANGORN_UI_SERVICE_CLIENT_ID"]
        assert client["valueFrom"]["secretKeyRef"] == {
            "name": "fangorn-test-client-secrets",
            "key": "admin_client_id",
        }

    def test_local_admits_the_integration_suites_keycloak_client(self):
        warden = _warden_env(render_local_env())
        assert json.loads(warden["WARDEN_IDENTITY_STORE_PRINCIPALS"]["value"]) == [
            "service-account-fangorn-api"
        ]

    def test_no_ui_admits_no_one(self):
        manifests = helm_template_with_values(_with({"ui": {"enabled": False}}))
        assert "WARDEN_IDENTITY_STORE_PRINCIPALS" not in _warden_env(manifests)

    def test_an_explicit_warden_value_wins(self):
        values = _with({
            "warden": {"env": {"WARDEN_IDENTITY_STORE_PRINCIPALS": '["custom"]'}}
        })
        warden = _warden_env(helm_template_with_values(values))
        assert warden["WARDEN_IDENTITY_STORE_PRINCIPALS"]["value"] == '["custom"]'


class TestWardenSeedsRolesExactlyWhereTheUiTestSeedIs:
    def test_off_by_default(self):
        warden = _warden_env(helm_template_with_values(_BASE))
        assert "WARDEN_TEST_SEED_ENABLED" not in warden

    @pytest.mark.parametrize(
        "values", list(RENDER_MODES.values()), ids=list(RENDER_MODES)
    )
    def test_render_modes(self, values):
        _assert_test_seed_matches_the_ui(helm_template_with_values(values))

    @pytest.mark.parametrize("env_name", sorted(AWS_ENV_VALUES_FILES))
    def test_aws_envs_seed(self, env_name):
        manifests = render_aws_env(env_name)
        _assert_test_seed_matches_the_ui(manifests)
        assert "WARDEN_TEST_SEED_ENABLED" in _warden_env(manifests)

    def test_local_seeds(self):
        manifests = render_local_env()
        _assert_test_seed_matches_the_ui(manifests)
        assert "WARDEN_TEST_SEED_ENABLED" in _warden_env(manifests)

    def test_local_dev_alone_turns_the_ui_seed_on(self):
        values = _with({"ui": {"env": {"FANGORN_LOCAL_DEV": "true"}}})
        warden = _warden_env(helm_template_with_values(values))
        assert warden["WARDEN_TEST_SEED_ENABLED"]["value"] == "true"

    def test_ui_seed_off_means_warden_seed_off(self):
        manifests = render_local_env({"ui": {"env": {"ENABLE_TEST_SEED": "false"}}})
        assert "WARDEN_TEST_SEED_ENABLED" not in _warden_env(manifests)
