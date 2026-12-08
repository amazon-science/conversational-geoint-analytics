"""A read-only person opens a workspace in the browser and can read but not change it.

The browser asks Warden for what a member may do (``user read write
execute``) in every workspace it opens. A viewer gets the read part of that
request: a token that lists and reads the workspace's datasets, and that Xylem
refuses for any change. Someone who is not a member gets no token at all.

The session is seeded as a platform analyst, so no platform role can stand in
for the workspace role these tests are about.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/auth/test_read_only_session.py -v
"""

import base64
import json
import os
import uuid
from collections.abc import AsyncGenerator

import httpx
import pytest
from fixtures.auth import (
    create_isolated_workspace,
    delete_isolated_workspace,
    seed_member_session,
    seed_session,
)
from pydantic import BaseModel

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.usefixtures("require_xylem", "require_warden"),
]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
WARDEN_URL = f"{GATEWAY_URL}/warden"
XYLEM_URL = f"{GATEWAY_URL}/xylem/api/v1"
BROWSER_SCOPES = ["user", "read", "write", "execute"]


class Opened(BaseModel):
    """A workspace opened through the real session exchange.

    Attributes:
        workspace_id: The workspace the token is bound to.
        dataset_id: A dataset its owner put there.
        token: The execution token Warden minted for the browser.
    """

    workspace_id: str
    dataset_id: str
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "X-Fangorn-Workspace": self.workspace_id,
        }

    @property
    def claims(self) -> dict:
        payload = self.token.split(".")[1]
        padded = payload + "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(padded))


async def _seed_dataset(
    client: httpx.AsyncClient, token: str, workspace_id: str
) -> str:
    dataset_id = f"read-only-{uuid.uuid4().hex[:8]}"
    created = await client.post(
        f"{XYLEM_URL}/datasets",
        json={
            "dataset_id": dataset_id,
            "source": "integration-test",
            "title": "Read-only session probe",
            "data": [{"port": "Aarhus", "berths": 18}, {"port": "Oslo", "berths": 9}],
        },
        headers={
            "Authorization": f"Bearer {token}",
            "X-Fangorn-Workspace": workspace_id,
        },
        timeout=30.0,
    )
    assert created.status_code == 201, created.text
    return dataset_id


async def _open(
    client: httpx.AsyncClient, cookies: dict[str, str], workspace_id: str
) -> httpx.Response:
    return await client.post(
        f"{WARDEN_URL}/api/v1/token/sessions",
        json={"workspace_id": workspace_id, "scope": BROWSER_SCOPES},
        cookies=cookies,
        timeout=10.0,
    )


async def _opened(
    client: httpx.AsyncClient,
    cookies: dict[str, str],
    workspace_id: str,
    dataset_id: str,
) -> Opened:
    response = await _open(client, cookies, workspace_id)
    assert response.status_code == 200, response.text
    assert response.json()["scope"].split() == ["user", "read"]
    return Opened(
        workspace_id=workspace_id,
        dataset_id=dataset_id,
        token=response.json()["access_token"],
    )


@pytest.fixture
async def viewer_opened(
    http_client: httpx.AsyncClient, auth_token: str
) -> AsyncGenerator[Opened, None]:
    """A viewer of a private workspace, opening it from the browser."""
    workspace_id = await create_isolated_workspace(
        http_client, auth_token, name=f"integ-viewer-{uuid.uuid4().hex[:8]}"
    )
    try:
        cookies, _ = await seed_member_session(
            http_client, auth_token, workspace_id, "viewer", platform_role="analyst"
        )
        dataset_id = await _seed_dataset(http_client, auth_token, workspace_id)
        yield await _opened(http_client, cookies, workspace_id, dataset_id)
    finally:
        await delete_isolated_workspace(http_client, auth_token, workspace_id)


async def _assert_reads(client: httpx.AsyncClient, opened: Opened) -> None:
    listed = await client.get(
        f"{XYLEM_URL}/datasets", headers=opened.headers, timeout=30.0
    )
    assert listed.status_code == 200, listed.text
    assert opened.dataset_id in {item["id"] for item in listed.json()["items"]}

    rows = await client.get(
        f"{XYLEM_URL}/datasets/{opened.dataset_id}/data",
        headers=opened.headers,
        timeout=30.0,
    )
    assert rows.status_code == 200, rows.text
    assert {row["port"] for row in rows.json()["data"]} == {"Aarhus", "Oslo"}


async def _assert_cannot_change(client: httpx.AsyncClient, opened: Opened) -> None:
    created = await client.post(
        f"{XYLEM_URL}/datasets",
        json={
            "dataset_id": f"not-allowed-{uuid.uuid4().hex[:8]}",
            "source": "integration-test",
            "title": "Must not be written",
            "data": [{"x": 1}],
        },
        headers=opened.headers,
        timeout=30.0,
    )
    assert created.status_code == 403, created.text

    deleted = await client.delete(
        f"{XYLEM_URL}/datasets/{opened.dataset_id}",
        headers=opened.headers,
        timeout=30.0,
    )
    assert deleted.status_code == 403, deleted.text

    still_there = await client.get(
        f"{XYLEM_URL}/datasets/{opened.dataset_id}",
        headers=opened.headers,
        timeout=30.0,
    )
    assert still_there.status_code == 200, still_there.text


class TestAViewerReadsAWorkspaceButCannotChangeIt:
    async def test_the_token_carries_only_the_read_scopes(
        self, viewer_opened: Opened
    ) -> None:
        assert viewer_opened.claims["warden:scopes"] == ["user", "read"]
        assert viewer_opened.claims["warden:workspace_id"] == (
            viewer_opened.workspace_id
        )

    async def test_the_viewer_reads_the_workspaces_data(
        self, http_client: httpx.AsyncClient, viewer_opened: Opened
    ) -> None:
        await _assert_reads(http_client, viewer_opened)

    @pytest.mark.failure_mode
    async def test_the_viewer_cannot_create_or_delete_data(
        self, http_client: httpx.AsyncClient, viewer_opened: Opened
    ) -> None:
        await _assert_cannot_change(http_client, viewer_opened)


class TestAWorkspaceTheUserCannotReadStaysClosed:
    @pytest.mark.failure_mode
    async def test_a_private_workspace_they_are_not_in_gets_no_token(
        self, http_client: httpx.AsyncClient, auth_token: str
    ) -> None:
        cookies, _ = await seed_session(http_client, platform_role="analyst")
        workspace_id = await create_isolated_workspace(
            http_client, auth_token, name=f"integ-closed-{uuid.uuid4().hex[:8]}"
        )
        try:
            response = await _open(http_client, cookies, workspace_id)
        finally:
            await delete_isolated_workspace(http_client, auth_token, workspace_id)

        assert response.status_code == 403, response.text
