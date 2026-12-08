"""End-to-end tests for workspace isolation capabilities.

Tests that workspaces are properly isolated from each other and that
data in one workspace cannot be accessed from another.

These tests use dedicated test users with separate workspace assignments:
- test-user-ws1: Has access to ws-test-1 only
- test-user-ws2: Has access to ws-test-2 only

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/test_workspace_isolation.py -v
"""

from collections.abc import AsyncGenerator

import httpx
import pytest
from conftest import (
    MCP_TIMEOUT_STANDARD,
    DatasetTracker,
    catalogue_table_name,
    create_mcp_session,
    get_all_mcp_text,
)
from fixtures.components import roots_direct_routes_exposed
from fixtures.services import GATEWAY_URL, SERVICES

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

_SEED_ROWS = [{"id": 1}, {"id": 2}, {"id": 3}]


async def _seed_dataset(
    client: httpx.AsyncClient, xylem_url: str, workspace_id: str, dataset_id: str
) -> dict:
    """Create a three-row dataset in ``workspace_id``; return its catalogue record."""
    headers = {"X-Fangorn-Workspace": workspace_id}
    create = await client.post(
        f"{xylem_url}/datasets",
        json={"dataset_id": dataset_id, "source": "isolation-test", "data": _SEED_ROWS},
        headers=headers,
    )
    assert create.status_code == 201, f"Seed failed: {create.status_code} {create.text}"
    meta = await client.get(f"{xylem_url}/datasets/{dataset_id}", headers=headers)
    assert meta.status_code == 200, meta.text
    record = meta.json()
    assert record["location"].startswith("s3://"), record
    return record


@pytest.fixture
async def ws1_dataset(
    ws1_client: httpx.AsyncClient,
    ws1_workspace_id: str,
    xylem_url: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """A three-row dataset in ws1, deleted after the test."""
    dataset_id = f"iso-own-{unique_id}"
    # try/finally: the seed's own asserts run after the 201, so a failed check
    # must still delete the row (a 404 here, if the POST never landed, is fine).
    try:
        yield await _seed_dataset(ws1_client, xylem_url, ws1_workspace_id, dataset_id)
    finally:
        await ws1_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )


@pytest.fixture
async def ws2_dataset(
    ws2_client: httpx.AsyncClient,
    ws2_workspace_id: str,
    xylem_url: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """A three-row dataset in ws2, deleted after the test."""
    dataset_id = f"iso-foreign-{unique_id}"
    # try/finally: the seed's own asserts run after the 201, so a failed check
    # must still delete the row (a 404 here, if the POST never landed, is fine).
    try:
        yield await _seed_dataset(ws2_client, xylem_url, ws2_workspace_id, dataset_id)
    finally:
        await ws2_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": ws2_workspace_id},
        )


@pytest.fixture
async def second_workspace_dataset(
    ws1_client: httpx.AsyncClient,
    warden_url: str,
    xylem_url: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """A three-row dataset in a second team workspace ws1 owns.

    ws1 is a member of it, which grants no read from ws1's active workspace. The
    dataset is deleted and the workspace archived after the test, whatever
    happens.
    """
    created = await ws1_client.post(
        f"{warden_url}/api/v1/workspaces",
        json={"name": f"Isolation Second {unique_id}", "workspace_type": "team"},
    )
    assert created.status_code == 201, f"Fixture setup failed: {created.text}"
    workspace_id = created.json()["workspace"]["id"]
    dataset_id = f"iso-second-{unique_id}"
    try:
        yield await _seed_dataset(ws1_client, xylem_url, workspace_id, dataset_id)
    finally:
        await ws1_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        await ws1_client.delete(f"{warden_url}/api/v1/workspaces/{workspace_id}")


@pytest.fixture
async def ws1_tracked_datasets(
    ws1_client: httpx.AsyncClient,
    xylem_url: str,
) -> AsyncGenerator[DatasetTracker, None]:
    """``tracked_datasets`` for ws1's tool outputs, deleted as the ws1 user."""
    tracker = DatasetTracker()
    yield tracker
    for ws_id, ds_id in tracker.tracked:
        await ws1_client.delete(
            f"{xylem_url}/datasets/{ds_id}",
            headers={"X-Fangorn-Workspace": ws_id},
        )


@pytest.fixture
async def ws1_mcp_headers(ws1_auth_token: str, ws1_workspace_id: str) -> dict[str, str]:
    """Gateway MCP headers for the ws1 user in ws1."""
    return {
        "Authorization": f"Bearer {ws1_auth_token}",
        "X-Fangorn-Workspace": ws1_workspace_id,
    }


async def _listed_dataset_ids(
    client: httpx.AsyncClient, xylem_url: str, workspace_id: str
) -> set[str]:
    """Every dataset id ``GET /datasets`` lists for ``workspace_id``, all pages.

    The listing is a ``PaginatedResponse``; reading ``items`` directly (no
    fallback) makes a shape change fail here rather than yield an empty list.
    """
    ids: set[str] = set()
    cursor: str | None = None
    while True:
        params = {"limit": 100} | ({"cursor": cursor} if cursor else {})
        response = await client.get(
            f"{xylem_url}/datasets",
            params=params,
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200, response.text
        page = response.json()
        ids.update(item["id"] for item in page["items"])
        if not page["has_more"]:
            return ids
        assert page["next_cursor"] and page["next_cursor"] != cursor, page
        cursor = page["next_cursor"]


@pytest.mark.usefixtures("require_xylem", "require_warden")
class TestWorkspaceIsolation:
    """Tests for workspace isolation between users."""

    async def test_user_can_create_dataset_in_own_workspace(
        self,
        ws1_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """User can create dataset in their assigned workspace."""
        dataset_id = f"ws1-dataset-{unique_id}"

        response = await ws1_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "isolation-test",
                "title": "Workspace 1 Dataset",
                "data": [{"id": 1, "name": "Test"}],
            },
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )

        assert response.status_code == 201

        # Cleanup
        await ws1_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )

    async def test_user_can_read_own_workspace_dataset(
        self,
        ws1_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """User can read dataset from their own workspace."""
        dataset_id = f"ws1-read-{unique_id}"
        headers = {"X-Fangorn-Workspace": ws1_workspace_id}

        # Create dataset
        create_response = await ws1_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "isolation-test",
                "data": [{"id": 1}],
            },
            headers=headers,
        )
        assert create_response.status_code == 201

        try:
            # Read dataset
            get_response = await ws1_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )
            assert get_response.status_code == 200
            assert get_response.json()["id"] == dataset_id
        finally:
            await ws1_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )


@pytest.mark.usefixtures("require_xylem", "require_warden")
class TestWorkspaceIsolationFailureModes:
    """Failure mode tests for workspace isolation."""

    @pytest.mark.failure_mode
    async def test_user_cannot_read_other_workspace_dataset(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """User cannot read dataset from another user's workspace."""
        dataset_id = f"ws1-private-{unique_id}"

        # User 1 creates dataset in workspace 1
        create_response = await ws1_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "isolation-test",
                "data": [{"id": 1, "secret": "ws1-only"}],
            },
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert create_response.status_code == 201

        try:
            # User 2 tries to read from workspace 1 - should fail
            get_response = await ws2_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
            # Should be 403 Forbidden or 404 Not Found
            assert get_response.status_code in [403, 404]
        finally:
            await ws1_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )

    @pytest.mark.failure_mode
    async def test_user_cannot_delete_other_workspace_dataset(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """User cannot delete dataset from another user's workspace."""
        dataset_id = f"ws1-nodelete-{unique_id}"

        # User 1 creates dataset
        create_response = await ws1_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "isolation-test",
                "data": [{"id": 1}],
            },
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert create_response.status_code == 201

        try:
            # User 2 tries to delete - should fail
            delete_response = await ws2_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
            assert delete_response.status_code in [403, 404]

            # Verify dataset still exists for user 1
            verify_response = await ws1_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
            assert verify_response.status_code == 200
        finally:
            await ws1_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )

    @pytest.mark.failure_mode
    async def test_user_cannot_list_other_workspace_datasets(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """User cannot see datasets from another workspace in list."""
        dataset_id = f"ws1-hidden-{unique_id}"

        # User 1 creates dataset
        create_response = await ws1_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "isolation-test",
                "data": [{"id": 1}],
            },
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert create_response.status_code == 201

        try:
            # The positive case proves the listing is read correctly: without it
            # an empty or misparsed list would satisfy the negative one below.
            ws1_ids = await _listed_dataset_ids(ws1_client, xylem_url, ws1_workspace_id)
            assert dataset_id in ws1_ids, (
                f"{dataset_id} missing from its own workspace's listing"
            )

            ws2_ids = await _listed_dataset_ids(ws2_client, xylem_url, ws2_workspace_id)
            assert dataset_id not in ws2_ids, (
                f"{dataset_id} from {ws1_workspace_id} is listed in {ws2_workspace_id}"
            )
        finally:
            await ws1_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )


@pytest.mark.usefixtures("require_xylem", "require_warden")
class TestSameDatasetIdDifferentWorkspaces:
    """Tests for dataset ID uniqueness within workspaces."""

    async def test_same_id_allowed_in_different_workspaces(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """Same dataset ID can exist in different workspaces."""
        dataset_id = f"shared-id-{unique_id}"

        # Create in workspace 1
        response1 = await ws1_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "isolation-test",
                "title": "Workspace 1 Version",
                "data": [{"workspace": "ws1"}],
            },
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert response1.status_code == 201

        # Create same ID in workspace 2
        response2 = await ws2_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "isolation-test",
                "title": "Workspace 2 Version",
                "data": [{"workspace": "ws2"}],
            },
            headers={"X-Fangorn-Workspace": ws2_workspace_id},
        )
        assert response2.status_code == 201

        try:
            # Verify each user sees their own version
            get1 = await ws1_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
            assert get1.status_code == 200
            assert get1.json()["title"] == "Workspace 1 Version"

            get2 = await ws2_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws2_workspace_id},
            )
            assert get2.status_code == 200
            assert get2.json()["title"] == "Workspace 2 Version"
        finally:
            await ws1_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
            await ws2_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws2_workspace_id},
            )


@pytest.mark.usefixtures("require_xylem", "require_warden")
class TestCrossTenantPathTraversal:
    """Tests for S3 path traversal prevention (CWE-22, PenPal #5)."""

    @pytest.mark.failure_mode
    async def test_register_external_cross_workspace_location_denied(
        self,
        ws1_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
        xylem_s3_bucket: str,
        xylem_s3_prefix: str,
    ) -> None:
        """Registering a dataset pointing to another workspace's S3 prefix is denied."""
        response = await ws1_client.post(
            f"{xylem_url}/datasets/register",
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
            json={
                "dataset_id": f"exploit-{unique_id}",
                "source": "external",
                "structure": "structured",
                "location": f"s3://{xylem_s3_bucket}/{xylem_s3_prefix}/{ws2_workspace_id}/stolen/data.parquet",
                "table_format": "parquet",
            },
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_register_external_wrong_bucket_denied(
        self,
        ws1_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """Registering a dataset pointing to a different S3 bucket is denied."""
        response = await ws1_client.post(
            f"{xylem_url}/datasets/register",
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
            json={
                "dataset_id": f"exploit-bucket-{unique_id}",
                "source": "external",
                "structure": "structured",
                "location": f"s3://evil-bucket/xylem/data/{ws1_workspace_id}/src/data.parquet",
                "table_format": "parquet",
            },
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_register_external_path_traversal_denied(
        self,
        ws1_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
        xylem_s3_bucket: str,
        xylem_s3_prefix: str,
    ) -> None:
        """Registering a dataset with path traversal (..) is denied."""
        response = await ws1_client.post(
            f"{xylem_url}/datasets/register",
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
            json={
                "dataset_id": f"exploit-traversal-{unique_id}",
                "source": "external",
                "structure": "structured",
                "location": f"s3://{xylem_s3_bucket}/{xylem_s3_prefix}/{ws1_workspace_id}/../{ws2_workspace_id}/data.parquet",
                "table_format": "parquet",
            },
        )
        assert response.status_code == 403


@pytest.mark.usefixtures(
    "require_xylem", "require_warden", "require_roots_platform_analytics"
)
class TestGatewayRefusesForeignDatasetLocations:
    """A roots tool called through Xylem cannot be pointed at another workspace.

    With the direct ``/roots/*`` routes off, Xylem's gateway is the only way to a
    roots server, and its dataset resolution is the boundary: storage comes from
    the caller's own catalogue, never from the request. These drive that through
    the live gateway as ws1, naming ws2's real dataset and its S3 location.
    """

    async def test_own_workspace_dataset_is_read(
        self,
        roots_analytics_mcp_url: str,
        ws1_mcp_headers: dict[str, str],
        ws1_workspace_id: str,
        ws1_dataset: dict,
        ws1_tracked_datasets: DatasetTracker,
    ) -> None:
        """Positive control: ws1 queries its own dataset by id and gets its rows."""
        table = catalogue_table_name(ws1_dataset)
        async with create_mcp_session(
            roots_analytics_mcp_url, ws1_mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="RunSQLQuery",
                arguments={
                    "datasets": [ws1_dataset["id"]],
                    # A tagged string, so the match can't come from an id or
                    # timestamp elsewhere in the result text.
                    "sql_query": (
                        f"SELECT 'own-rows-' || COUNT(*) AS marker FROM \"{table}\""
                    ),
                },
            )
        ws1_tracked_datasets.track_output(ws1_workspace_id, result)
        text = "\n".join(get_all_mcp_text(result))
        assert not result.isError, f"Own-workspace query failed: {text}"
        assert f"own-rows-{len(_SEED_ROWS)}" in text, f"Expected the row count: {text}"

    @pytest.mark.failure_mode
    @pytest.mark.parametrize(
        ("with_id", "rule"),
        [
            # The id is looked up in ws1's catalogue, where ws2's dataset is not;
            # the location beside it is ignored.
            pytest.param(True, "was not found in workspace", id="id-and-location"),
            # A location with no id has nothing to authorize against.
            pytest.param(False, "cannot be authorized", id="location-only"),
        ],
    )
    async def test_foreign_workspace_object_is_refused(
        self,
        roots_analytics_mcp_url: str,
        ws1_mcp_headers: dict[str, str],
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        ws2_dataset: dict,
        ws1_tracked_datasets: DatasetTracker,
        with_id: bool,
        rule: str,
    ) -> None:
        """A WorkspaceObject-shaped ref to ws2's data errors without reading it."""
        foreign = ws2_dataset["location"]
        assert f"/{ws2_workspace_id}/" in foreign, foreign
        ref = {"location": foreign, "table_name": catalogue_table_name(ws2_dataset)}
        if with_id:
            ref["id"] = ws2_dataset["id"]
        async with create_mcp_session(
            roots_analytics_mcp_url, ws1_mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="RunSQLQuery",
                arguments={"datasets": [ref], "sql_query": "SELECT COUNT(*) FROM t"},
            )
        ws1_tracked_datasets.track_output(ws1_workspace_id, result)
        text = "\n".join(get_all_mcp_text(result))
        assert result.isError, f"ws1 read ws2's dataset: {text}"
        assert rule in text, f"Refusal should name the rule ({rule!r}): {text}"
        assert foreign not in text and f"{ws2_workspace_id}/" not in text, (
            f"Refusal echoes ws2's storage path: {text}"
        )

    @pytest.mark.failure_mode
    @pytest.mark.parametrize("with_own", [False, True], ids=["alone", "mixed-list"])
    async def test_member_workspace_dataset_is_refused(
        self,
        roots_analytics_mcp_url: str,
        ws1_mcp_headers: dict[str, str],
        ws1_workspace_id: str,
        ws1_dataset: dict,
        second_workspace_dataset: dict,
        ws1_tracked_datasets: DatasetTracker,
        with_own: bool,
    ) -> None:
        """A dataset from another workspace ws1 belongs to is refused in a tool.

        ws1 is a member of the second workspace, but data crosses workspaces only
        by copy: a tool reads the active workspace alone, so the id is simply not
        found there. Next to one of ws1's own datasets it still refuses the call
        rather than running on ws1's alone.
        """
        other_ws = second_workspace_dataset["workspace_id"]
        assert other_ws != ws1_workspace_id
        datasets = [second_workspace_dataset["id"]]
        if with_own:
            datasets.insert(0, ws1_dataset["id"])
        async with create_mcp_session(
            roots_analytics_mcp_url, ws1_mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="RunSQLQuery",
                arguments={"datasets": datasets, "sql_query": "SELECT 1"},
            )
        ws1_tracked_datasets.track_output(ws1_workspace_id, result)
        text = "\n".join(get_all_mcp_text(result))
        assert result.isError, f"ws1 ran a tool on another workspace's data: {text}"
        assert "was not found in workspace" in text, (
            f"Refusal should be a plain not-found: {text}"
        )
        location = second_workspace_dataset["location"]
        assert location not in text and other_ws not in text, (
            f"Refusal echoes the other workspace or its storage path: {text}"
        )

    @pytest.mark.failure_mode
    async def test_foreign_raw_location_is_refused(
        self,
        ws1_client: httpx.AsyncClient,
        xylem_url: str,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        ws1_dataset: dict,
        ws2_dataset: dict,
        ws1_tracked_datasets: DatasetTracker,
    ) -> None:
        """A raw ``s3://`` ``*_location`` in ws2 is refused before any dispatch.

        No roots tool declares a ``*_location`` today, and the gateway MCP's
        argument model drops undeclared params, so this goes through REST invoke,
        which hands the resolver the arguments as sent.
        """
        foreign = ws2_dataset["location"]
        response = await ws1_client.post(
            f"{xylem_url}/gateway/tools/roots-platform-analytics/RunSQLQuery/invoke",
            json={
                "arguments": {
                    "datasets": [ws1_dataset["id"]],
                    "sql_query": "SELECT 1",
                    "source_location": foreign,
                }
            },
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        if response.status_code == 200 and response.json().get("datastore_ref"):
            ws1_tracked_datasets.track(
                ws1_workspace_id, response.json()["datastore_ref"]
            )
        detail = response.text
        assert response.status_code == 422, (
            f"Expected 422 for a foreign raw location: {response.status_code} {detail}"
        )
        assert "outside this workspace" in detail, (
            f"Refusal should name the rule: {detail}"
        )
        assert foreign not in detail and f"{ws2_workspace_id}/" not in detail, (
            f"Refusal echoes ws2's storage path: {detail}"
        )


@pytest.mark.usefixtures("require_gateway")
class TestRootsDirectRoutesClosed:
    """The gateway has no route to a roots server unless one is asked for.

    A direct ``/roots/<server>`` call reaches the tool without Xylem resolving its
    dataset arguments, so a caller could hand any S3 location to a reader. The
    routes render only with ``roots.exposeDirectRoutes``, off in every
    environment; only Xylem calls the servers, on their in-cluster URLs.
    """

    async def test_roots_mcp_paths_do_not_reach_a_server(
        self,
        http_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
    ) -> None:
        """An authenticated MCP initialize on every ``/roots/*`` path is unrouted.

        A live roots server answers ``initialize`` with 200 and an
        ``mcp-session-id``. With no route the request falls through to the UI
        catch-all, which redirects (307), or to nothing (404).
        """
        if roots_direct_routes_exposed():
            pytest.skip(
                "FANGORN_ROOTS_DIRECT_ROUTES says this cluster exposes /roots/*"
            )
        paths = sorted(
            service.gateway_path
            for service in SERVICES.values()
            if service.gateway_path.startswith("/roots/")
        )
        assert paths, "SERVICES lists no roots servers to probe"
        reached = {}
        for path in paths:
            response = await http_client.post(
                f"{GATEWAY_URL}{path}/mcp",
                headers={
                    "Authorization": f"Bearer {auth_token}",
                    "X-Fangorn-Workspace": workspace_id,
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "integration", "version": "0"},
                    },
                },
            )
            if (
                response.status_code not in (307, 404)
                or "mcp-session-id" in response.headers
            ):
                reached[path] = response.status_code
        assert reached == {}, (
            f"The gateway routes these paths to a roots server: {reached}. "
            "Direct /roots/* routes must stay off (roots.exposeDirectRoutes)."
        )
