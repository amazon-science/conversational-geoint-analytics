"""Authentication for load tests.

Acquires tokens from Keycloak (local) or Cognito (AWS) and resolves
workspace ID via Warden. Pure sync (requests) — compatible with Locust's
gevent runtime.
"""

from __future__ import annotations

import base64
import logging
import os
import time

import requests

logger = logging.getLogger(__name__)


def get_auth_context(gateway_url: str) -> tuple[str, str, dict[str, str]]:
    """Authenticate and resolve workspace.

    Returns:
        (token, workspace_id, headers) ready for requests.
    """
    token = _get_keycloak_token(gateway_url)
    workspace_id = _resolve_workspace(gateway_url, token)
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Fangorn-Workspace": workspace_id,
        "Content-Type": "application/json",
    }
    return token, workspace_id, headers


def _get_keycloak_token(gateway_url: str) -> str:
    """Get access token from Keycloak or Cognito."""
    if os.getenv("COGNITO_TEST_CLIENTS"):
        return _get_cognito_token()

    keycloak_url = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
    realm = os.getenv("KEYCLOAK_REALM", "fangorn")
    client_id = os.getenv("KEYCLOAK_CLIENT_ID", "fangorn-api")
    client_secret = os.getenv("KEYCLOAK_CLIENT_SECRET", "fangorn-api-secret")

    token_url = f"{keycloak_url}/realms/{realm}/protocol/openid-connect/token"
    resp = requests.post(
        token_url,
        data={
            "grant_type": "password",
            "client_id": client_id,
            "client_secret": client_secret,
            "username": "analyst",
            "password": "analyst",
        },
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def _get_cognito_token() -> str:
    """Get access token from Cognito using client_credentials."""
    import json

    clients = json.loads(os.environ["COGNITO_TEST_CLIENTS"])
    domain = os.environ["COGNITO_DOMAIN"].rstrip("/")
    if not domain.startswith("https://"):
        domain = f"https://{domain}"

    client_id = clients["analyst_client_id"]
    client_secret = clients["analyst_client_secret"]
    credentials = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()

    resp = requests.post(
        f"{domain}/oauth2/token",
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data={
            "grant_type": "client_credentials",
            "scope": clients.get("analyst_scope", "fangorn-api/read fangorn-api/write"),
        },
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def _resolve_workspace(gateway_url: str, token: str) -> str:
    """Resolve the token's personal workspace ID via Warden, with retry."""
    warden_url = f"{gateway_url}/warden"
    last_error = ""
    for attempt in range(3):
        resp = requests.post(
            f"{warden_url}/api/v1/workspaces/personal",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        if resp.status_code in (200, 201):
            return resp.json()["workspace"]["id"]
        last_error = f"{resp.status_code} {resp.text}"
        if attempt < 2:
            time.sleep(2.0)

    raise RuntimeError(
        f"Failed to resolve workspace via Warden after 3 attempts: {last_error}"
    )
