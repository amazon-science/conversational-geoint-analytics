"""Workspace lifecycle as a user lives it, proven with real calls.

Each story here is checked by doing the thing the UI does — list Home, open a
workspace, read its datasets — as the affected user, not by asking Warden
"would this be allowed?":

- a colleague added to a workspace sees it on Home and loses it on removal
- a non-member cannot list, open or read another team's workspace
- once a workspace is deleted its former members lose access, their tokens
  stop working and its grants stop matching
- personal workspaces refuse create, delete and added members
- a genuinely new user (fresh identity every run) gets exactly one personal
  workspace that they own

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/warden/test_workspace_lifecycle.py -v
"""

import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable

import httpx
import pytest
from fixtures.auth import (
    create_isolated_workspace,
    delete_isolated_workspace,
    list_workspaces,
    resolve_user_id,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.usefixtures("require_warden", "require_xylem"),
]

SESSION_COOKIE = "fangorn_session_token"

# A fresh interactive user: (cookies, user_id). Built by ``fresh_user``.
FreshUser = tuple[dict[str, str], str]


@pytest.fixture
async def fresh_user_factory(
    service_client: httpx.AsyncClient,
    warden_url: str,
    sign_session_cookie: Callable[[str], str],
) -> AsyncGenerator[Callable[[], Awaitable[FreshUser]], None]:
    """Create never-seen-before users the way the UI's auth adapter does.

    ``POST /user`` then ``POST /sessions`` with the UI's own service client, and
    a session cookie signed with the UI's secret — the same three steps a real
    first sign-in takes. Every user has a random id and email, so first-time
    provisioning is genuinely first-time on every run. Teardown deletes the
    user (cascading their sessions); their personal workspace cannot be
    archived through any API, so it is left behind, ownerless.
    """
    user_ids: list[str] = []

    async def _create() -> FreshUser:
        suffix = uuid.uuid4().hex[:16]
        user_id = f"itest-lifecycle-{suffix}"
        user_ids.append(user_id)
        created = await service_client.post(
            f"{warden_url}/api/v1/user",
            json={
                "id": user_id,
                "email": f"{user_id}@fangorn.test",
                "name": f"Lifecycle Test {suffix}",
                "email_verified": True,
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["id"] == user_id, "a fresh email must not upsert"

        token = f"itest-lifecycle-{uuid.uuid4().hex}"
        session = await service_client.post(
            f"{warden_url}/api/v1/sessions",
            json={
                "id": f"sess-{uuid.uuid4().hex[:12]}",
                "token": token,
                "user_id": user_id,
                "expires_at": "2099-01-01T00:00:00Z",
                "ip_address": "127.0.0.1",
            },
        )
        assert session.status_code == 201, session.text
        return {SESSION_COOKIE: sign_session_cookie(token)}, user_id

    yield _create
    for user_id in user_ids:
        await service_client.delete(f"{warden_url}/api/v1/sessions?user_id={user_id}")
        await service_client.delete(f"{warden_url}/api/v1/user/{user_id}")


@pytest.fixture
async def team_workspace(
    http_client: httpx.AsyncClient,
    ws1_auth_token: str,
    unique_id: str,
) -> AsyncGenerator[str, None]:
    """A team workspace owned by test-user-ws1; archived on teardown."""
    ws_id = await create_isolated_workspace(
        http_client, ws1_auth_token, name=f"Lifecycle {unique_id}"
    )
    yield ws_id
    await delete_isolated_workspace(http_client, ws1_auth_token, ws_id)


def _bearer(token: str, workspace_id: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if workspace_id:
        headers["X-Fangorn-Workspace"] = workspace_id
    return headers


async def _seed_dataset(
    client: httpx.AsyncClient,
    xylem_url: str,
    token: str,
    workspace_id: str,
    dataset_id: str,
) -> None:
    response = await client.post(
        f"{xylem_url}/datasets",
        json={
            "dataset_id": dataset_id,
            "source": "integration-test",
            "title": "Lifecycle Ports",
            "data": [
                {"port_name": "Copenhagen", "berths": 42},
                {"port_name": "Aarhus", "berths": 18},
            ],
        },
        headers=_bearer(token, workspace_id),
        timeout=30.0,
    )
    assert response.status_code == 201, response.text


async def _list_datasets(
    client: httpx.AsyncClient, xylem_url: str, token: str, workspace_id: str
) -> httpx.Response:
    return await client.get(
        f"{xylem_url}/datasets",
        params={"limit": 100},
        headers=_bearer(token, workspace_id),
        timeout=30.0,
    )


async def _authorize(
    client: httpx.AsyncClient,
    warden_url: str,
    token: str,
    workspace_id: str,
    action: str,
    resource: str,
) -> bool:
    response = await client.post(
        f"{warden_url}/api/v1/authorize",
        json={"subject": "", "action": action, "resource": resource},
        headers=_bearer(token, workspace_id),
    )
    assert response.status_code == 200, response.text
    return response.json()["authorized"]


async def _exchange_session(
    client: httpx.AsyncClient,
    warden_url: str,
    cookies: dict[str, str],
    workspace_id: str,
    scope: list[str],
) -> httpx.Response:
    return await client.post(
        f"{warden_url}/api/v1/token/sessions",
        json={"workspace_id": workspace_id, "scope": scope},
        cookies=cookies,
    )


class TestSharedWorkspaceOnColleaguesHome:
    """Added → on the colleague's Home; removed → gone."""

    async def test_added_colleague_sees_workspace_and_loses_it_on_removal(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        ws1_auth_token: str,
        ws2_auth_token: str,
        team_workspace: str,
    ) -> None:
        """The colleague's own listing gains the workspace as viewer, then drops it."""
        colleague_id = await resolve_user_id(http_client, ws2_auth_token)
        assert team_workspace not in await list_workspaces(
            http_client, warden_url, ws2_auth_token
        )

        added = await http_client.post(
            f"{warden_url}/api/v1/workspaces/{team_workspace}/members",
            json={"user_id": colleague_id, "role": "viewer"},
            headers=_bearer(ws1_auth_token),
        )
        assert added.status_code == 201, added.text

        listing = await list_workspaces(http_client, warden_url, ws2_auth_token)
        assert team_workspace in listing, "shared workspace missing from Home"
        assert listing[team_workspace]["role"] == "viewer"
        opened = await http_client.get(
            f"{warden_url}/api/v1/workspaces/{team_workspace}",
            headers=_bearer(ws2_auth_token),
        )
        assert opened.status_code == 200, opened.text

        removed = await http_client.delete(
            f"{warden_url}/api/v1/workspaces/{team_workspace}/members/{colleague_id}",
            headers=_bearer(ws1_auth_token),
        )
        assert removed.status_code == 204, removed.text

        assert team_workspace not in await list_workspaces(
            http_client, warden_url, ws2_auth_token
        ), "removed colleague still sees the workspace on Home"
        reopened = await http_client.get(
            f"{warden_url}/api/v1/workspaces/{team_workspace}",
            headers=_bearer(ws2_auth_token),
        )
        assert reopened.status_code == 403


class TestNonMemberRefused:
    """A user who isn't a member cannot reach another team's workspace."""

    async def test_non_member_cannot_list_open_or_read_it(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        xylem_url: str,
        ws1_auth_token: str,
        ws2_auth_token: str,
        team_workspace: str,
        fresh_user_factory: Callable[[], Awaitable[FreshUser]],
        unique_id: str,
    ) -> None:
        """Every door the UI uses is shut: Home, the page, a session, the data.

        There are no public workspaces: a workspace's data is readable by its
        members only, so not even a viewer's read token is minted for it.
        """
        dataset_id = f"lifecycle-private-{unique_id[:8]}"
        await _seed_dataset(
            http_client, xylem_url, ws1_auth_token, team_workspace, dataset_id
        )
        try:
            assert team_workspace not in await list_workspaces(
                http_client, warden_url, ws2_auth_token
            )
            opened = await http_client.get(
                f"{warden_url}/api/v1/workspaces/{team_workspace}",
                headers=_bearer(ws2_auth_token),
            )
            assert opened.status_code == 403, opened.text
            assert not await _authorize(
                http_client,
                warden_url,
                ws2_auth_token,
                team_workspace,
                "read",
                "dataset",
            )
            listed = await _list_datasets(
                http_client, xylem_url, ws2_auth_token, team_workspace
            )
            assert listed.status_code == 403, listed.text

            cookies, _ = await fresh_user_factory()
            exchange = await _exchange_session(
                http_client, warden_url, cookies, team_workspace, ["user", "read"]
            )
            assert exchange.status_code == 403, exchange.text
        finally:
            await http_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=_bearer(ws1_auth_token, team_workspace),
                timeout=30.0,
            )


class TestDeletedWorkspaceAccess:
    """Real calls by a former member after the owner deletes the workspace."""

    async def test_former_member_loses_access_after_delete(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        xylem_url: str,
        ws1_auth_token: str,
        ws2_auth_token: str,
        team_workspace: str,
        fresh_user_factory: Callable[[], Awaitable[FreshUser]],
    ) -> None:
        """Home, opening, listing data and a still-valid token all stop."""
        ws_id = team_workspace
        member_id = await resolve_user_id(http_client, ws2_auth_token)
        cookies, session_user_id = await fresh_user_factory()
        for user_id in (member_id, session_user_id):
            added = await http_client.post(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members",
                json={"user_id": user_id, "role": "member"},
                headers=_bearer(ws1_auth_token),
            )
            assert added.status_code == 201, added.text

        exchange = await _exchange_session(
            http_client, warden_url, cookies, ws_id, ["user", "read"]
        )
        assert exchange.status_code == 200, exchange.text
        session_token = exchange.json()["access_token"]

        # While a member, both identities really list the workspace's datasets.
        for token in (ws2_auth_token, session_token):
            listed = await _list_datasets(http_client, xylem_url, token, ws_id)
            assert listed.status_code == 200, listed.text

        deleted = await http_client.delete(
            f"{warden_url}/api/v1/workspaces/{ws_id}",
            headers=_bearer(ws1_auth_token),
        )
        assert deleted.status_code == 204, deleted.text

        assert ws_id not in await list_workspaces(
            http_client, warden_url, ws2_auth_token
        )
        opened = await http_client.get(
            f"{warden_url}/api/v1/workspaces/{ws_id}",
            headers=_bearer(ws2_auth_token),
        )
        assert opened.status_code == 404
        for token in (ws2_auth_token, session_token):
            listed = await _list_datasets(http_client, xylem_url, token, ws_id)
            assert listed.status_code == 403, (
                f"former member still lists datasets: {listed.status_code} "
                f"{listed.text[:300]}"
            )
        reexchange = await _exchange_session(
            http_client, warden_url, cookies, ws_id, ["user", "read"]
        )
        assert reexchange.status_code == 403, reexchange.text

    async def test_grant_stops_matching_after_delete(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        ws1_auth_token: str,
        ws2_auth_token: str,
        team_workspace: str,
        unique_id: str,
    ) -> None:
        """A resource grant that admitted the member is refused once archived."""
        ws_id = team_workspace
        member_id = await resolve_user_id(http_client, ws2_auth_token)
        added = await http_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/members",
            json={"user_id": member_id, "role": "member"},
            headers=_bearer(ws1_auth_token),
        )
        assert added.status_code == 201, added.text
        # No seed migration grants roles anything on this type, so only the
        # grant below can admit the member.
        resource_type = "itest_lifecycle_report"
        granted_resource = f"{resource_type}:granted-{unique_id}"
        grant = await http_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            json={
                "subject_id": member_id,
                "subject_type": "user",
                "action": "read",
                "resource_type": resource_type,
                "resource_id": f"granted-{unique_id}",
            },
            headers=_bearer(ws1_auth_token),
        )
        assert grant.status_code == 201, grant.text

        # The grant is what admits the member: a sibling resource is refused.
        assert await _authorize(
            http_client, warden_url, ws2_auth_token, ws_id, "read", granted_resource
        )
        assert not await _authorize(
            http_client,
            warden_url,
            ws2_auth_token,
            ws_id,
            "read",
            f"{resource_type}:ungranted-{unique_id}",
        )

        deleted = await http_client.delete(
            f"{warden_url}/api/v1/workspaces/{ws_id}",
            headers=_bearer(ws1_auth_token),
        )
        assert deleted.status_code == 204, deleted.text

        assert not await _authorize(
            http_client, warden_url, ws2_auth_token, ws_id, "read", granted_resource
        )
        listed = await http_client.get(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            headers=_bearer(ws1_auth_token),
        )
        assert listed.status_code == 404


class TestPersonalWorkspaceRefusals:
    """The owner of a personal workspace still cannot reshape it."""

    async def test_create_personal_workspace_refused(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        ws1_auth_token: str,
        ws1_workspace_id: str,
        unique_id: str,
    ) -> None:
        """``POST /workspaces`` with type personal is 403 and creates nothing."""
        name = f"Second Personal {unique_id}"
        response = await http_client.post(
            f"{warden_url}/api/v1/workspaces",
            json={"name": name, "workspace_type": "personal"},
            headers=_bearer(ws1_auth_token),
        )
        assert response.status_code == 403, response.text

        personal = await http_client.get(
            f"{warden_url}/api/v1/workspaces",
            params={"workspace_type": "personal"},
            headers=_bearer(ws1_auth_token),
        )
        assert personal.status_code == 200
        assert [w["id"] for w in personal.json()["items"]] == [ws1_workspace_id]

    async def test_delete_personal_workspace_refused(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        ws1_auth_token: str,
        ws1_workspace_id: str,
    ) -> None:
        """The owner's DELETE is 400 and the workspace still opens."""
        response = await http_client.delete(
            f"{warden_url}/api/v1/workspaces/{ws1_workspace_id}",
            headers=_bearer(ws1_auth_token),
        )
        assert response.status_code == 400, response.text

        opened = await http_client.get(
            f"{warden_url}/api/v1/workspaces/{ws1_workspace_id}",
            headers=_bearer(ws1_auth_token),
        )
        assert opened.status_code == 200
        assert opened.json()["workspace_type"] == "personal"

    async def test_add_member_to_personal_workspace_refused(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        ws1_auth_token: str,
        ws1_workspace_id: str,
        ws2_auth_token: str,
    ) -> None:
        """Adding a colleague is 400 and they never gain the workspace."""
        colleague_id = await resolve_user_id(http_client, ws2_auth_token)
        response = await http_client.post(
            f"{warden_url}/api/v1/workspaces/{ws1_workspace_id}/members",
            json={"user_id": colleague_id, "role": "viewer"},
            headers=_bearer(ws1_auth_token),
        )
        assert response.status_code == 400, response.text

        members = await http_client.get(
            f"{warden_url}/api/v1/workspaces/{ws1_workspace_id}/members",
            headers=_bearer(ws1_auth_token),
        )
        assert members.status_code == 200
        assert colleague_id not in {m["user_id"] for m in members.json()["items"]}
        assert ws1_workspace_id not in await list_workspaces(
            http_client, warden_url, ws2_auth_token
        )


class TestFirstTimeProvisioning:
    """A user Fangorn has never seen gets exactly one personal workspace."""

    async def test_new_user_gets_exactly_one_owned_personal_workspace(
        self,
        http_client: httpx.AsyncClient,
        service_client: httpx.AsyncClient,
        warden_url: str,
        fresh_user_factory: Callable[[], Awaitable[FreshUser]],
    ) -> None:
        """First sign-in provisions one; signing in again does not add another."""
        cookies, user_id = await fresh_user_factory()

        async def _personal() -> list[dict]:
            exchange = await _exchange_session(
                http_client, warden_url, cookies, "system", ["user"]
            )
            assert exchange.status_code == 200, exchange.text
            response = await http_client.get(
                f"{warden_url}/api/v1/workspaces",
                params={"workspace_type": "personal"},
                headers=_bearer(exchange.json()["access_token"]),
            )
            assert response.status_code == 200, response.text
            return response.json()["items"]

        first = await _personal()
        assert len(first) == 1, f"expected one personal workspace, got {first}"
        assert first[0]["role"] == "owner"

        # The adapter re-upserts the user on every sign-in.
        again = await service_client.post(
            f"{warden_url}/api/v1/user",
            json={
                "id": f"{user_id}-ignored",
                "email": f"{user_id}@fangorn.test",
                "email_verified": True,
            },
        )
        assert again.status_code == 201, again.text
        assert again.json()["id"] == user_id
        second = await _personal()
        assert [w["id"] for w in second] == [first[0]["id"]]

        opened = await http_client.post(
            f"{warden_url}/api/v1/token/sessions",
            json={"workspace_id": first[0]["id"], "scope": ["user", "write"]},
            cookies=cookies,
        )
        assert opened.status_code == 200, (
            f"new user cannot work in their own personal workspace: {opened.text}"
        )
