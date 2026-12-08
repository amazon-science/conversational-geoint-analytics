"""Shared auth utility for the eval harness.

Provides Cognito client-credentials token acquisition used by both
the runner (live mode) and MLflow logger (gateway auth).

The Cognito path mirrors the integration suite's ``CognitoAuthProvider``
(``packages/tests/integration/fixtures/auth_provider.py``) — Basic-auth header
plus an explicit ``scope`` — so a token minted here is accepted by the same
review-env Cognito app clients the verify suite uses. The two used to diverge
(this posted client_id/secret in the body with no scope), which worked against
Keycloak but not the scoped Cognito clients.
"""

from __future__ import annotations

import asyncio
import base64

import httpx

from packages.tests.eval.harness.config import EvalConfig

# Transient window mirrored from the integration suite's
# ``_post_authorize_with_retry`` (fixtures/auth.py): a Warden/gateway replica
# rolling over mid-deploy shouldn't fail the run. eval-smoke is a blocking verify
# gate that runs right after the helm deploys, so a single flap on the token or
# /authorize POST would otherwise red an unrelated MR. 8 * 5s = 40s covers a
# pod's startup-probe window with margin.
_TRANSIENT_STATUSES = frozenset({502, 503, 504})
_TRANSIENT_ERRORS = (
    httpx.ConnectError,
    httpx.ReadError,
    httpx.RemoteProtocolError,
    httpx.ReadTimeout,
    httpx.ConnectTimeout,
)
_RETRIES = 8
_RETRY_DELAY = 5.0


async def _post_with_retry(
    client: httpx.AsyncClient, url: str, **kwargs
) -> httpx.Response:
    """POST, retrying across the transient window; non-transient statuses return
    immediately (the caller's ``raise_for_status`` surfaces them)."""
    last_response: httpx.Response | None = None
    for attempt in range(_RETRIES):
        try:
            response = await client.post(url, **kwargs)
        except _TRANSIENT_ERRORS:
            if attempt == _RETRIES - 1:
                raise
        else:
            if response.status_code not in _TRANSIENT_STATUSES:
                return response
            last_response = response
        if attempt < _RETRIES - 1:
            await asyncio.sleep(_RETRY_DELAY)
    assert last_response is not None  # only reached after a transient status
    return last_response


async def get_auth_token(config: EvalConfig | None = None) -> str | None:
    """Get auth token for Fangorn API access.

    Tries Cognito first (for EKS/gateway), falls back to Keycloak (local k3s),
    returns None if neither is available (in-cluster without auth).

    Args:
        config: Eval configuration. If None, uses default.

    Returns:
        Bearer token string, or None for in-cluster access.
    """
    if config is None:
        config = EvalConfig()

    secret_value = config.cognito_client_secret.get_secret_value()
    if config.cognito_domain and config.cognito_client_id and secret_value:
        # Basic-auth + explicit scope, matching CognitoAuthProvider — the scoped
        # app clients reject a bare body-form client_credentials request.
        domain = config.cognito_domain.rstrip("/")
        if not domain.startswith("https://"):
            domain = f"https://{domain}"
        credentials = base64.b64encode(
            f"{config.cognito_client_id}:{secret_value}".encode()
        ).decode()
        async with httpx.AsyncClient() as client:
            response = await _post_with_retry(
                client,
                f"{domain}/oauth2/token",
                headers={
                    "Authorization": f"Basic {credentials}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={
                    "grant_type": "client_credentials",
                    "scope": config.cognito_scope,
                },
            )
            response.raise_for_status()
            return response.json()["access_token"]

    if config.keycloak_url:
        try:
            async with httpx.AsyncClient() as client:
                response = await _post_with_retry(
                    client,
                    f"{config.keycloak_url}/realms/fangorn/protocol/openid-connect/token",
                    data={
                        "grant_type": "password",
                        "client_id": "fangorn-ui",
                        "client_secret": config.keycloak_client_secret.get_secret_value(),
                        "username": config.keycloak_username,
                        "password": config.keycloak_password,
                    },
                    timeout=5.0,
                )
                response.raise_for_status()
                return response.json()["access_token"]
        except Exception:
            pass

    return None


async def resolve_workspace_id(
    token: str, config: EvalConfig | None = None
) -> str | None:
    """Resolve the caller's personal workspace from Warden.

    Mirrors the integration suite's ``_resolve_workspace`` so a live run needs
    no pre-set ``FANGORN_WORKSPACE_ID``: ``POST /workspaces/personal`` returns the
    token's personal workspace, provisioning it on first call.
    """
    if config is None:
        config = EvalConfig()
    warden_url = f"{config.gateway_url.rstrip('/')}/warden"
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await _post_with_retry(
            client,
            f"{warden_url}/api/v1/workspaces/personal",
            headers={"Authorization": f"Bearer {token}"},
        )
        response.raise_for_status()
        return ((response.json() or {}).get("workspace") or {}).get("id")
