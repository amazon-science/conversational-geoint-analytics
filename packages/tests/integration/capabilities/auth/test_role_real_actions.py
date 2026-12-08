"""End-to-end tests that a workspace role decides real Xylem dataset actions.

Warden's /authorize answers are covered in
``components/warden/test_role_authorization_matrix.py``; these tests check that
Xylem enforces the same answers: a viewer reads, a viewer's writes are refused,
and the same write succeeds once Warden promotes the viewer to member.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/auth/test_role_real_actions.py -v
"""

from collections.abc import AsyncGenerator

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.usefixtures("require_xylem", "require_warden", "require_keycloak"),
]


def _register_body(
    dataset_id: str, workspace_id: str, bucket: str, prefix: str
) -> dict:
    """Body for POST /datasets/register at a location the workspace may use.

    Registering writes catalogue metadata only (no S3 object), so these
    role checks don't depend on the cluster's S3 credentials.
    """
    return {
        "dataset_id": dataset_id,
        "source": "integration-test",
        "type": "TABULAR",
        "title": f"Role real-action {dataset_id}",
        "location": (
            f"s3://{bucket}/{prefix}/{workspace_id}/integration-test/"
            f"{dataset_id}/**/*.parquet"
        ),
        "table_format": "parquet",
    }


@pytest.fixture
async def viewer_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    unique_id: str,
    role_viewer_user_id: str,
) -> AsyncGenerator[dict, None]:
    """A workspace the default test user owns, with test-role-viewer as viewer."""
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces",
        json={"name": f"RoleRealActions {unique_id}"},
    )
    assert response.status_code == 201, f"Fixture setup failed: {response.text}"
    workspace = response.json().get("workspace", response.json())
    ws_id = workspace["id"]

    resp = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces/{ws_id}/members",
        json={"user_id": role_viewer_user_id, "role": "viewer"},
    )
    assert resp.status_code in [201, 409], f"Add viewer failed: {resp.text}"

    yield {"workspace_id": ws_id, "viewer_id": role_viewer_user_id}

    await authenticated_client.delete(f"{warden_url}/api/v1/workspaces/{ws_id}")


@pytest.fixture
async def owner_dataset(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    viewer_workspace: dict,
    unique_id: str,
    xylem_s3_bucket: str,
    xylem_s3_prefix: str,
) -> AsyncGenerator[dict, None]:
    """A dataset the owner registered in viewer_workspace."""
    ws_id = viewer_workspace["workspace_id"]
    headers = {"X-Fangorn-Workspace": ws_id}
    body = _register_body(
        f"role-real-{unique_id}", ws_id, xylem_s3_bucket, xylem_s3_prefix
    )
    response = await authenticated_client.post(
        f"{xylem_url}/datasets/register", json=body, headers=headers
    )
    assert response.status_code == 201, f"Fixture setup failed: {response.text}"
    yield body
    await authenticated_client.delete(
        f"{xylem_url}/datasets/{body['dataset_id']}", headers=headers
    )


class TestRoleRealActions:
    """Each role does exactly what it allows against Xylem, not just /authorize."""

    async def test_viewer_reads_workspace_datasets(
        self,
        role_viewer_client: httpx.AsyncClient,
        xylem_url: str,
        viewer_workspace: dict,
        owner_dataset: dict,
    ) -> None:
        """A viewer lists the workspace's datasets and reads one's metadata."""
        headers = {"X-Fangorn-Workspace": viewer_workspace["workspace_id"]}
        dataset_id = owner_dataset["dataset_id"]

        listed = await role_viewer_client.get(f"{xylem_url}/datasets", headers=headers)
        assert listed.status_code == 200, listed.text
        assert dataset_id in [d["id"] for d in listed.json()["items"]]

        meta = await role_viewer_client.get(
            f"{xylem_url}/datasets/{dataset_id}", headers=headers
        )
        assert meta.status_code == 200, meta.text
        assert meta.json()["id"] == dataset_id
        assert meta.json()["location"] == owner_dataset["location"]

    @pytest.mark.failure_mode
    async def test_viewer_dataset_writes_refused(
        self,
        authenticated_client: httpx.AsyncClient,
        role_viewer_client: httpx.AsyncClient,
        xylem_url: str,
        viewer_workspace: dict,
        owner_dataset: dict,
        unique_id: str,
        xylem_s3_bucket: str,
        xylem_s3_prefix: str,
    ) -> None:
        """A viewer can't register, create or delete a dataset; nothing changes."""
        ws_id = viewer_workspace["workspace_id"]
        headers = {"X-Fangorn-Workspace": ws_id}
        new_id = f"viewer-write-{unique_id}"
        kept_id = owner_dataset["dataset_id"]

        try:
            register = await role_viewer_client.post(
                f"{xylem_url}/datasets/register",
                json=_register_body(new_id, ws_id, xylem_s3_bucket, xylem_s3_prefix),
                headers=headers,
            )
            assert register.status_code == 403, register.text
            assert register.json()["detail"] == "Missing required scope: write"
            create = await role_viewer_client.post(
                f"{xylem_url}/datasets",
                json={
                    "dataset_id": new_id,
                    "source": "integration-test",
                    "data": [{"id": 1}],
                },
                headers=headers,
            )
            assert create.status_code == 403, create.text
            assert create.json()["detail"] == "Missing required scope: write"
            delete = await role_viewer_client.delete(
                f"{xylem_url}/datasets/{kept_id}", headers=headers
            )
            assert delete.status_code == 403, delete.text
            assert delete.json()["detail"] == "Missing required scope: write"

            missing = await authenticated_client.get(
                f"{xylem_url}/datasets/{new_id}", headers=headers
            )
            assert missing.status_code == 404, missing.text
            kept = await authenticated_client.get(
                f"{xylem_url}/datasets/{kept_id}", headers=headers
            )
            assert kept.status_code == 200, kept.text
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{new_id}", headers=headers
            )

    async def test_viewer_promoted_to_member_can_write(
        self,
        authenticated_client: httpx.AsyncClient,
        role_viewer_client: httpx.AsyncClient,
        warden_url: str,
        xylem_url: str,
        viewer_workspace: dict,
        unique_id: str,
        xylem_s3_bucket: str,
        xylem_s3_prefix: str,
    ) -> None:
        """The write a viewer is refused succeeds after promotion to member."""
        ws_id = viewer_workspace["workspace_id"]
        headers = {"X-Fangorn-Workspace": ws_id}
        body = _register_body(
            f"promoted-write-{unique_id}", ws_id, xylem_s3_bucket, xylem_s3_prefix
        )

        try:
            refused = await role_viewer_client.post(
                f"{xylem_url}/datasets/register", json=body, headers=headers
            )
            assert refused.status_code == 403, refused.text

            promote = await authenticated_client.patch(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members/"
                f"{viewer_workspace['viewer_id']}",
                json={"role": "member"},
            )
            assert promote.status_code == 200, promote.text

            created = await role_viewer_client.post(
                f"{xylem_url}/datasets/register", json=body, headers=headers
            )
            assert created.status_code == 201, created.text
            meta = await authenticated_client.get(
                f"{xylem_url}/datasets/{body['dataset_id']}", headers=headers
            )
            assert meta.status_code == 200, meta.text
            assert meta.json()["location"] == body["location"]
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{body['dataset_id']}", headers=headers
            )
