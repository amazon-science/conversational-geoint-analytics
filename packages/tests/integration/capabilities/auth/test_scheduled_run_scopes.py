"""A scheduled run produces output but cannot make a person's change.

Warden mints a scheduled run's token as its owner, with ``read`` and
``execute``. The owner's role would let the run do anything the owner may, so
``/authorize`` and every route also check the token's scope: a person's change
needs ``write``, which the run does not hold, while what running code produces
needs only ``execute``.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/auth/test_scheduled_run_scopes.py -v
"""

import uuid
from collections.abc import AsyncGenerator

import httpx
import pytest
from fixtures.auth import (
    create_isolated_workspace,
    delete_isolated_workspace,
    mint_scheduled_execution_token,
)
from pydantic import BaseModel

pytestmark = [
    pytest.mark.capability,
    pytest.mark.usefixtures(
        "require_xylem", "require_warden", "require_entmoot", "require_keycloak"
    ),
]

MISSING_WRITE = "Missing required scope: write"


class ScheduledRun(BaseModel):
    """A workspace the test user owns, and a scheduled run acting as that owner.

    Attributes:
        workspace_id: The isolated workspace the run is bound to.
        script_id: A script the owner saved there, the run's own.
        token: The run's execution token (``read`` and ``execute``).
    """

    workspace_id: str
    script_id: str
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "X-Fangorn-Workspace": self.workspace_id,
        }


@pytest.fixture
async def scheduled_run(
    http_client: httpx.AsyncClient,
    authenticated_client: httpx.AsyncClient,
    auth_token: str,
    warden_url: str,
    entmoot_url: str,
) -> AsyncGenerator[ScheduledRun, None]:
    """An owner's script and the token its scheduled run would hold."""
    workspace_id = await create_isolated_workspace(
        http_client, auth_token, name=f"integ-run-scopes-{uuid.uuid4().hex[:8]}"
    )
    headers = {"X-Fangorn-Workspace": workspace_id}
    script_id = f"script-{uuid.uuid4()}"
    try:
        workspace = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{workspace_id}", headers=headers
        )
        assert workspace.status_code == 200, workspace.text
        saved = await authenticated_client.post(
            f"{entmoot_url}/scripts",
            json={"id": script_id, "name": "Scope probe", "code": "x = 1"},
            headers=headers,
        )
        assert saved.status_code == 201, saved.text
        token = await mint_scheduled_execution_token(
            http_client,
            principal_id=workspace.json()["owner_id"],
            workspace_id=workspace_id,
            scopes=["read", "execute"],
            resource_id=script_id,
        )
        yield ScheduledRun(workspace_id=workspace_id, script_id=script_id, token=token)
    finally:
        await authenticated_client.delete(
            f"{entmoot_url}/scripts/{script_id}", headers=headers
        )
        await delete_isolated_workspace(http_client, auth_token, workspace_id)


class TestAScheduledRunCannotMakeAPersonsChange:
    @pytest.mark.failure_mode
    async def test_the_run_cannot_create_a_dataset(
        self,
        http_client: httpx.AsyncClient,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        scheduled_run: ScheduledRun,
    ) -> None:
        dataset_id = f"run-scopes-{uuid.uuid4().hex[:8]}"
        try:
            created = await http_client.post(
                f"{xylem_url}/datasets",
                json={
                    "dataset_id": dataset_id,
                    "source": "integration-test",
                    "data": [{"id": 1}],
                },
                headers=scheduled_run.headers,
                timeout=30.0,
            )
            assert created.status_code == 403, created.text
            assert created.json()["detail"] == MISSING_WRITE
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": scheduled_run.workspace_id},
            )

    @pytest.mark.failure_mode
    async def test_the_run_cannot_rewrite_its_script(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        scheduled_run: ScheduledRun,
    ) -> None:
        rewritten = await http_client.post(
            f"{entmoot_url}/scripts",
            json={
                "id": scheduled_run.script_id,
                "name": "Rewritten by its run",
                "code": "y = 2",
            },
            headers=scheduled_run.headers,
            timeout=30.0,
        )

        assert rewritten.status_code == 403, rewritten.text
        assert rewritten.json()["detail"] == MISSING_WRITE

    @pytest.mark.failure_mode
    async def test_the_run_cannot_add_a_member(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        role_viewer_user_id: str,
        scheduled_run: ScheduledRun,
    ) -> None:
        added = await http_client.post(
            f"{warden_url}/api/v1/workspaces/{scheduled_run.workspace_id}/members",
            json={"user_id": role_viewer_user_id, "role": "member"},
            headers=scheduled_run.headers,
            timeout=30.0,
        )

        assert added.status_code == 403, added.text
        assert added.json()["detail"] == MISSING_WRITE


class TestAScheduledRunProducesOutput:
    async def test_the_run_declares_its_monitor_state(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        scheduled_run: ScheduledRun,
    ) -> None:
        monitor = {"script_id": scheduled_run.script_id, "name": "Scope probe"}
        try:
            declared = await http_client.put(
                f"{entmoot_url}/alerts/state",
                json={**monitor, "state": "ok"},
                headers=scheduled_run.headers,
                timeout=30.0,
            )

            assert declared.status_code == 200, declared.text
            assert declared.json()["state"] == "ok"
            assert declared.json()["script_id"] == scheduled_run.script_id
        finally:
            await http_client.post(
                f"{entmoot_url}/alerts/clear",
                json=monitor,
                headers=scheduled_run.headers,
                timeout=30.0,
            )
