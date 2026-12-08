"""The fangorn realm: a KeycloakRealmImport, identical to the realm it replaced.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_auth_realm.py

Keycloak used to import the realm from a ConfigMap mounted into a hand-rolled
Deployment (`start-dev --import-realm`). It is now a ``k8s.keycloak.org/v2beta1``
KeycloakRealmImport the Keycloak Operator imports into the chart's Keycloak CR.
The move must not change the realm: ``_BASE_REALM`` is that ConfigMap's JSON as
the base commit rendered it (59f0a5d0c, unchanged since 71022c06c), and the
import's realm must equal it — except that the two client secrets are no longer
literals but ``${PLACEHOLDER}``s the operator fills from a Secret, whose values
must be the old literals so every client keeps working.

The realm also grants the ``fangorn-api`` service account the ``admin`` role,
which ``make register-servers-job REGISTER_JOB_GRANT_TYPE=client_credentials``
needs to reach the ``require_platform_admin``-gated registry API. Its
correctness rests on things no other test observes: the role name is exactly
``admin``, and the grant is a ``serviceAccountClientId`` user entry Keycloak's
import honours — a typo surfaces only as an opaque 401/403 at registration time.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess  # nosec B404

import pytest
import yaml
from helm_test_helpers import CLUSTERS_DIR, HELM_ROOT

AUTH_CHART = HELM_ROOT / "auth"
_SETS = [
    # Required (no default); helm-deploy-auth.sh sets them.
    "postgresql.imageName=ghcr.io/cloudnative-pg/postgresql:test",
    "keycloak.image.tag=26.8.1",
    "keycloak.hostname=http://localhost:8080",
]
_PLACEHOLDER = re.compile(r"^\$\{([A-Z0-9_]+)\}$")

# The base commit's rendered realm-configmap.yaml (default values). The client
# secrets in it are the dev literals the platform's clients are configured with.
_BASE_REALM = json.loads(
    r"""
    {
        "realm": "fangorn",
        "enabled": true,
        "displayName": "Fangorn Platform",
        "sslRequired": "none",
        "registrationAllowed": false,
        "loginWithEmailAllowed": true,
        "duplicateEmailsAllowed": false,
        "resetPasswordAllowed": true,
        "editUsernameAllowed": false,
        "bruteForceProtected": false,
        "roles": {
            "realm": [
                {
                    "name": "analyst",
                    "description": "Platform analyst"
                },
                {
                    "name": "admin",
                    "description": "Platform administrator"
                }
            ]
        },
        "clients": [
            {
                "clientId": "fangorn-ui",
                "name": "Fangorn UI",
                "description": "UI web application (confidential client for better-auth server-side token exchange)",
                "enabled": true,
                "publicClient": false,
                "standardFlowEnabled": true,
                "directAccessGrantsEnabled": true,
                "secret": "fangorn-ui-secret",
                "rootUrl": "http://localhost:3000",
                "baseUrl": "/",
                "redirectUris": [
                    "http://localhost:3000/*",
                    "http://localhost/*",
                    "http://127.0.0.1/*"
                ],
                "webOrigins": [
                    "http://localhost:3000",
                    "http://localhost",
                    "http://127.0.0.1"
                ],
                "protocol": "openid-connect",
                "attributes": {
                    "pkce.code.challenge.method": "S256"
                },
                "protocolMappers": [
                    {
                        "name": "realm roles",
                        "protocol": "openid-connect",
                        "protocolMapper": "oidc-usermodel-realm-role-mapper",
                        "consentRequired": false,
                        "config": {
                            "multivalued": "true",
                            "id.token.claim": "true",
                            "access.token.claim": "true",
                            "claim.name": "realm_access.roles",
                            "jsonType.label": "String"
                        }
                    }
                ]
            },
            {
                "clientId": "fangorn-api",
                "name": "Fangorn API",
                "enabled": true,
                "publicClient": false,
                "serviceAccountsEnabled": true,
                "standardFlowEnabled": false,
                "directAccessGrantsEnabled": true,
                "secret": "fangorn-api-secret",
                "protocol": "openid-connect"
            }
        ],
        "users": [
            {
                "username": "service-account-fangorn-api",
                "enabled": true,
                "serviceAccountClientId": "fangorn-api",
                "realmRoles": [
                    "admin"
                ]
            },
            {
                "username": "analyst",
                "email": "analyst@fangorn.local",
                "enabled": true,
                "emailVerified": true,
                "firstName": "Demo",
                "lastName": "Analyst",
                "credentials": [
                    {
                        "type": "password",
                        "value": "analyst",
                        "temporary": false
                    }
                ],
                "realmRoles": [
                    "analyst"
                ]
            },
            {
                "username": "admin",
                "email": "admin@fangorn.local",
                "enabled": true,
                "emailVerified": true,
                "firstName": "Demo",
                "lastName": "Admin",
                "credentials": [
                    {
                        "type": "password",
                        "value": "admin",
                        "temporary": false
                    }
                ],
                "realmRoles": [
                    "admin",
                    "analyst"
                ]
            },
            {
                "username": "test-user-ws1",
                "email": "test-ws1@fangorn.local",
                "enabled": true,
                "emailVerified": true,
                "firstName": "Test",
                "lastName": "Workspace1",
                "requiredActions": [],
                "credentials": [
                    {
                        "type": "password",
                        "value": "test123",
                        "temporary": false
                    }
                ],
                "realmRoles": [
                    "analyst"
                ]
            },
            {
                "username": "test-user-ws2",
                "email": "test-ws2@fangorn.local",
                "enabled": true,
                "emailVerified": true,
                "firstName": "Test",
                "lastName": "Workspace2",
                "requiredActions": [],
                "credentials": [
                    {
                        "type": "password",
                        "value": "test123",
                        "temporary": false
                    }
                ],
                "realmRoles": [
                    "analyst"
                ]
            },
            {
                "username": "test-role-viewer",
                "email": "test-viewer@fangorn.local",
                "enabled": true,
                "emailVerified": true,
                "firstName": "Test",
                "lastName": "Viewer",
                "requiredActions": [],
                "credentials": [
                    {
                        "type": "password",
                        "value": "test123",
                        "temporary": false
                    }
                ],
                "realmRoles": [
                    "analyst"
                ]
            },
            {
                "username": "test-role-editor",
                "email": "test-editor@fangorn.local",
                "enabled": true,
                "emailVerified": true,
                "firstName": "Test",
                "lastName": "Editor",
                "requiredActions": [],
                "credentials": [
                    {
                        "type": "password",
                        "value": "test123",
                        "temporary": false
                    }
                ],
                "realmRoles": [
                    "analyst"
                ]
            },
            {
                "username": "test-new-user",
                "email": "test-new@fangorn.local",
                "enabled": true,
                "emailVerified": true,
                "firstName": "Test",
                "lastName": "NewUser",
                "requiredActions": [],
                "credentials": [
                    {
                        "type": "password",
                        "value": "test123",
                        "temporary": false
                    }
                ],
                "realmRoles": [
                    "analyst"
                ]
            }
        ],
        "defaultDefaultClientScopes": [
            "profile",
            "email",
            "roles"
        ],
        "accessTokenLifespan": 3600,
        "ssoSessionIdleTimeout": 1800,
        "ssoSessionMaxLifespan": 36000
    }
    """
)


def _render(*extra: str) -> list[dict]:
    cmd = ["helm", "template", "fangorn-auth", str(AUTH_CHART), "-n", "fangorn-auth"]
    for arg in [*_SETS, *extra]:
        cmd += ["--set", arg]
    result = subprocess.run(  # nosec B603 B607
        cmd, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _one(docs: list[dict], kind: str, name: str | None = None) -> dict:
    found = [
        d
        for d in docs
        if d["kind"] == kind and (name is None or d["metadata"]["name"] == name)
    ]
    assert len(found) == 1, f"expected one {kind} {name or ''}, got {len(found)}"
    return found[0]


@pytest.fixture(scope="module")
def docs() -> list[dict]:
    return _render()


@pytest.fixture(scope="module")
def realm_import(docs: list[dict]) -> dict:
    return _one(docs, "KeycloakRealmImport", "fangorn")


@pytest.fixture(scope="module")
def realm(realm_import: dict) -> dict:
    return realm_import["spec"]["realm"]


@pytest.fixture(scope="module")
def local_env() -> dict:
    values = yaml.safe_load((CLUSTERS_DIR / "local" / "values.yaml").read_text())
    return values["ui"]["env"]


@pytest.fixture(scope="module")
def auth_clients() -> dict:
    values = yaml.safe_load((AUTH_CHART / "values.yaml").read_text())
    return values["keycloak"]["realm"]["clients"]


def _clients(realm: dict) -> dict[str, dict]:
    return {c["clientId"]: c for c in realm["clients"]}


def _user(realm: dict, **match: str) -> dict | None:
    for user in realm.get("users", []):
        if all(user.get(k) == v for k, v in match.items()):
            return user
    return None


def _secret_values(docs: list[dict], realm_import: dict) -> dict[str, str]:
    """Each placeholder → the value the operator substitutes for it."""
    resolved = {}
    for name, ref in realm_import["spec"]["placeholders"].items():
        secret = _one(docs, "Secret", ref["secret"]["name"])
        resolved[name] = secret["stringData"][ref["secret"]["key"]]
    return resolved


class TestTheImport:
    def test_it_is_a_realm_import_for_the_chart_keycloak(self, docs, realm_import):
        assert realm_import["apiVersion"] == "k8s.keycloak.org/v2beta1"
        keycloak = _one(docs, "Keycloak")
        assert realm_import["spec"]["keycloakCRName"] == keycloak["metadata"]["name"]

    def test_the_realm_configmap_is_gone(self, docs):
        assert not [d for d in docs if d["kind"] == "ConfigMap"]


class TestParityWithTheBaseRealm:
    def test_the_realm_is_the_base_realm_with_secrets_as_placeholders(
        self, realm, realm_import
    ):
        expected = copy.deepcopy(_BASE_REALM)
        placeholders = realm_import["spec"]["placeholders"]
        by_client = {
            "fangorn-ui": "FANGORN_UI_CLIENT_SECRET",  # pragma: allowlist secret
            "fangorn-api": "FANGORN_API_CLIENT_SECRET",  # pragma: allowlist secret
        }
        for client in expected["clients"]:
            name = by_client[client["clientId"]]
            assert name in placeholders
            client["secret"] = "${" + name + "}"
        assert realm == expected

    def test_the_placeholders_resolve_to_the_base_literals(self, docs, realm_import):
        """The operator's substitution gives every client its old secret."""
        resolved = _secret_values(docs, realm_import)
        realm = realm_import["spec"]["realm"]
        for client_id, base in _clients(_BASE_REALM).items():
            match = _PLACEHOLDER.match(_clients(realm)[client_id]["secret"])
            assert match, client_id
            assert resolved[match.group(1)] == base["secret"]

    def test_ssl_required_follows_values(self):
        realm = _one(
            _render("keycloak.realm.sslRequired=external"), "KeycloakRealmImport"
        )["spec"]["realm"]
        assert realm["sslRequired"] == "external"
        assert _BASE_REALM["sslRequired"] == "none"


class TestNoLiteralClientSecret:
    def test_every_client_secret_is_a_placeholder(self, realm):
        for client in realm["clients"]:
            if "secret" in client:
                assert _PLACEHOLDER.match(client["secret"]), client["clientId"]

    def test_no_secret_value_appears_in_the_realm(self, docs, realm_import):
        text = json.dumps(realm_import["spec"]["realm"])
        for value in _secret_values(docs, realm_import).values():
            assert value not in text

    def test_the_secret_follows_values(self):
        docs = _render(
            "keycloak.realm.clients.ui.secret=u1",
            "keycloak.realm.clients.api.secret=a1",
        )
        resolved = _secret_values(docs, _one(docs, "KeycloakRealmImport"))
        assert sorted(resolved.values()) == ["a1", "u1"]


class TestThePlatformUsesTheSameSecrets:
    """The platform's copies live in another namespace's values; hold them equal."""

    def test_the_ui_client_secret(self, local_env, auth_clients):
        assert local_env["KEYCLOAK_CLIENT_SECRET"] == auth_clients["ui"]["secret"]

    def test_the_service_client_secret(self, local_env, auth_clients):
        assert (
            local_env["WARDEN_SERVICE_CLIENT_SECRET"] == auth_clients["api"]["secret"]
        )


class TestTheRealmContents:
    def test_fangorn_api_service_account_has_admin_role(self, realm):
        sa = _user(realm, serviceAccountClientId="fangorn-api")
        assert sa is not None, (
            "no users[] entry with serviceAccountClientId=fangorn-api — the "
            "client_credentials registration path cannot reach the admin-gated API"
        )
        assert "admin" in sa.get("realmRoles", []), (
            f"fangorn-api service account lacks the admin realm role: "
            f"{sa.get('realmRoles')}"
        )

    def test_seeded_users_keep_their_roles(self, realm):
        analyst = _user(realm, username="analyst")
        admin = _user(realm, username="admin")
        assert analyst is not None and "analyst" in analyst.get("realmRoles", [])
        assert admin is not None and "admin" in admin.get("realmRoles", [])
