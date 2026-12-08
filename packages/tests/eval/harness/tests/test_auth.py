"""Tests for the eval harness auth flow.

Guards parity with the integration suite's CognitoAuthProvider — the Cognito
token request must use Basic auth + an explicit scope (scoped app clients reject
a bare body-form request), and the workspace must be resolvable from the
principal via Warden /authorize so a live run needs no explicit workspace.
"""

from __future__ import annotations

import base64
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from packages.tests.eval.harness import auth as auth_module
from packages.tests.eval.harness.auth import (
    _post_with_retry,
    get_auth_token,
    resolve_workspace_id,
)
from packages.tests.eval.harness.config import EvalConfig


def _client_ctx(post: AsyncMock) -> MagicMock:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = post
    return client


def _response(json_body: dict) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value=json_body)
    return resp


@pytest.mark.asyncio
async def test_cognito_token_uses_basic_auth_and_scope():
    config = EvalConfig(
        cognito_domain="https://fangorn.auth.us-east-1.amazoncognito.com",
        cognito_client_id="cid",
        cognito_client_secret="csecret",
        cognito_scope="fangorn-api/read fangorn-api/write",
    )
    post = AsyncMock(return_value=_response({"access_token": "tok"}))
    with patch(
        "packages.tests.eval.harness.auth.httpx.AsyncClient",
        return_value=_client_ctx(post),
    ):
        token = await get_auth_token(config)

    assert token == "tok"
    call = post.await_args
    assert call.args[0].endswith("/oauth2/token")
    expected = base64.b64encode(b"cid:csecret").decode()
    assert call.kwargs["headers"]["Authorization"] == f"Basic {expected}"
    assert call.kwargs["data"]["grant_type"] == "client_credentials"
    assert call.kwargs["data"]["scope"] == "fangorn-api/read fangorn-api/write"
    # Secret rides the Basic header, NOT the body (the old, wrong shape).
    assert "client_secret" not in call.kwargs["data"]


@pytest.mark.asyncio
async def test_cognito_domain_without_scheme_is_normalized():
    config = EvalConfig(
        cognito_domain="fangorn.auth.us-east-1.amazoncognito.com",
        cognito_client_id="cid",
        cognito_client_secret="csecret",
    )
    post = AsyncMock(return_value=_response({"access_token": "tok"}))
    with patch(
        "packages.tests.eval.harness.auth.httpx.AsyncClient",
        return_value=_client_ctx(post),
    ):
        await get_auth_token(config)

    assert post.await_args.args[0].startswith("https://")


@pytest.mark.asyncio
async def test_resolve_workspace_id_reads_the_personal_workspace():
    config = EvalConfig(gateway_url="http://localhost:3000")
    post = AsyncMock(return_value=_response({"workspace": {"id": "ws-abc"}}))
    with patch(
        "packages.tests.eval.harness.auth.httpx.AsyncClient",
        return_value=_client_ctx(post),
    ):
        ws = await resolve_workspace_id("tok", config)

    assert ws == "ws-abc"
    call = post.await_args
    assert call.args[0] == "http://localhost:3000/warden/api/v1/workspaces/personal"
    assert call.kwargs["headers"]["Authorization"] == "Bearer tok"


@pytest.mark.asyncio
async def test_post_with_retry_retries_transient_then_succeeds(monkeypatch):
    monkeypatch.setattr(auth_module.asyncio, "sleep", AsyncMock())
    r503, r200 = MagicMock(status_code=503), MagicMock(status_code=200)
    client = MagicMock()
    client.post = AsyncMock(side_effect=[r503, r503, r200])

    out = await _post_with_retry(client, "http://x")

    assert out is r200
    assert client.post.await_count == 3


@pytest.mark.asyncio
async def test_post_with_retry_does_not_retry_client_error(monkeypatch):
    monkeypatch.setattr(auth_module.asyncio, "sleep", AsyncMock())
    r401 = MagicMock(status_code=401)
    client = MagicMock()
    client.post = AsyncMock(return_value=r401)

    out = await _post_with_retry(client, "http://x")

    # A non-transient status returns immediately (caller's raise_for_status
    # surfaces it) — no retry budget burned on a real client error.
    assert out is r401
    assert client.post.await_count == 1


@pytest.mark.asyncio
async def test_post_with_retry_returns_last_transient_after_exhaustion(monkeypatch):
    monkeypatch.setattr(auth_module.asyncio, "sleep", AsyncMock())
    r503 = MagicMock(status_code=503)
    client = MagicMock()
    client.post = AsyncMock(return_value=r503)

    out = await _post_with_retry(client, "http://x")

    # Exhausted → return the last transient response; the caller raises on it.
    assert out is r503
    assert client.post.await_count == auth_module._RETRIES


@pytest.mark.asyncio
async def test_resolve_workspace_id_none_for_principal_without_workspace():
    # A machine client is a valid principal but carries no workspace.
    config = EvalConfig(gateway_url="http://localhost:3000")
    post = AsyncMock(return_value=_response({"principal": {}}))
    with patch(
        "packages.tests.eval.harness.auth.httpx.AsyncClient",
        return_value=_client_ctx(post),
    ):
        ws = await resolve_workspace_id("tok", config)

    assert ws is None
