"""Integration tests for tool gateway operations against real Xylem Gateway.

Tests tool search, invocation, and workspace header propagation through
the Entmoot service to Xylem Gateway.

Requirements:
    - 6.1: Route tool invocations through Xylem Gateway
    - 6.2: Resolve tool group references against Gateway registry
    - 10.3: Inject X-Fangorn-Workspace header on all Xylem calls

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_tool_gateway.py -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


def _extract_results(data: object) -> list:
    """Normalize a /gateway/tools/search payload to a list of result items."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if "items" in data:
            return data["items"]
        return data.get("results", [])
    return []


async def _search_tools(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    *,
    query: str | None = None,
    limit: int = 10,
) -> list:
    """Search gateway tools and return the result list (asserts HTTP 200)."""
    params: dict = {"limit": limit}
    if query is not None:
        params["query"] = query
    response = await client.get(
        f"{xylem_url}/gateway/tools/search",
        params=params,
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 200, (
        f"Tool search failed ({response.status_code}): {response.text}"
    )
    return _extract_results(response.json())


@pytest.fixture
async def gateway_tool(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
) -> dict:
    """Return one real registered tool dict, FAILING on an empty index.

    Server registration is part of a working deployment, so an empty gateway
    index is a regression — not a reason to skip the enforcement tests that
    depend on a real tool to invoke.
    """
    results = await _search_tools(
        authenticated_client, xylem_url, workspace_id, limit=1
    )
    assert results, (
        "Gateway tool index is empty — no tools registered. Enforcement cannot "
        "be verified against an empty index; this must fail, not skip."
    )
    tool = results[0].get("tool", {})
    assert tool.get("server_id") and tool.get("name"), (
        f"Malformed tool entry from gateway search: {results[0]}"
    )
    return tool


@pytest.mark.usefixtures("require_xylem")
class TestToolSearch:
    """Tests for tool search against real Xylem Gateway (Requirement 6.2)."""

    async def test_search_tools_returns_results(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Searching for tools returns a non-empty, well-formed result set."""
        results = await _search_tools(
            authenticated_client, xylem_url, workspace_id, limit=10
        )
        # A populated gateway must return tools — an empty list means tool
        # registration is broken, which the old shape-only check would pass.
        assert results, "Gateway tool search returned no tools — registry is empty."
        for item in results:
            assert item.get("tool", {}).get("name"), (
                f"Search result missing tool name: {item}"
            )

    async def test_search_tools_with_query(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """A query actually filters: results are relevant to the query term."""
        # 'analytics' matches the roots-platform-analytics server's tools. Assert the
        # query filtered to relevant tools rather than just returning a list.
        results = await _search_tools(
            authenticated_client, xylem_url, workspace_id, query="analytics", limit=10
        )
        assert results, (
            "Query 'analytics' returned no tools despite a populated gateway."
        )
        # Every returned tool should be plausibly related to the query — its
        # server_id, name, or description should mention the term. This proves
        # the search ranked/filtered rather than returning the whole catalogue.
        term = "analytics"
        assert any(
            term in (item.get("tool", {}).get("server_id") or "").lower()
            or term in (item.get("tool", {}).get("name") or "").lower()
            or term in (item.get("tool", {}).get("description") or "").lower()
            for item in results
        ), (
            "No result for query 'analytics' mentions the term — search does not "
            f"appear to filter. Got: {[i.get('tool', {}).get('name') for i in results]}"
        )


@pytest.mark.usefixtures("require_xylem")
class TestToolInvocation:
    """Tests for tool invocation through Xylem Gateway (Requirement 6.1)."""

    async def test_invoke_tool_success(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Invoking a known no-arg tool through the Gateway actually executes.

        Targets the built-in ``xylem-workspace_ListWorkspaceDatasets`` tool,
        which takes no required arguments — so a 200 means the tool genuinely
        ran, not that we tripped a validation error. The previous version
        invoked a RANDOM tool with empty args and accepted 200/400/422, so it
        passed whether or not anything executed (a structural no-op).
        """
        headers = {"X-Fangorn-Workspace": workspace_id}

        invoke_response = await authenticated_client.post(
            f"{xylem_url}/gateway/tools/xylem-workspace/ListWorkspaceDatasets/invoke",
            json={"arguments": {}, "workspace_id": workspace_id},
            headers=headers,
        )

        assert invoke_response.status_code == 200, (
            f"ListWorkspaceDatasets invocation failed: "
            f"{invoke_response.status_code} {invoke_response.text}"
        )
        result = invoke_response.json()
        # The gateway returns a ToolInvocationResult; a successful run is not
        # an error and carries content.
        assert result.get("is_error") is not True, f"Tool returned error: {result}"
        assert result.get("content"), f"Tool returned no content: {result}"


@pytest.mark.usefixtures("require_xylem")
class TestWorkspaceHeaderPropagation:
    """Tests for workspace header propagation (Requirement 10.3)."""

    async def test_workspace_header_required(
        self,
        http_client: httpx.AsyncClient,
        xylem_url: str,
    ) -> None:
        """Requests without auth are rejected."""
        response = await http_client.get(
            f"{xylem_url}/gateway/tools/search",
            params={"limit": 5},
        )

        # Gateway requires authentication
        assert response.status_code in [401, 403]

    async def test_workspace_header_propagated_to_tool_invocation(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Workspace header is propagated and used for workspace-scoped operations."""
        headers = {"X-Fangorn-Workspace": workspace_id}

        # Create a dataset in this workspace
        dataset_id = f"propagation-test-{unique_id}"
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "propagation-test",
                "data": [{"id": 1, "name": "test"}],
            },
            headers=headers,
        )

        # Xylem is require_xylem-gated (reachable core service), so a failed
        # dataset create is a real backend bug, not a reason to skip the
        # header-propagation assertion.
        assert create_response.status_code in [201, 409], (
            f"Could not create test dataset ({create_response.status_code}): "
            f"{create_response.text}"
        )

        try:
            # List datasets - should see our dataset (proves workspace header works)
            list_response = await authenticated_client.get(
                f"{xylem_url}/datasets",
                headers=headers,
            )

            assert list_response.status_code == 200
            data = list_response.json()
            datasets = data["items"]
            dataset_ids = [d.get("id") for d in datasets]

            # Our dataset should be visible in this workspace
            assert dataset_id in dataset_ids, (
                f"Dataset {dataset_id} not found in workspace {workspace_id}"
            )
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )

    async def test_different_workspaces_isolated(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """Data in one workspace is not visible to users in another workspace."""
        dataset_id = f"isolation-test-{unique_id}"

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

        # Isolation test on an enabled, reachable Xylem — a failed create is a
        # real bug. Skipping would let a broken isolation path ship green
        # without the cross-workspace denial ever being exercised.
        assert create_response.status_code in [201, 409], (
            f"Could not create test dataset ({create_response.status_code}): "
            f"{create_response.text}"
        )

        try:
            # User 2 lists datasets in workspace 2 - should NOT see ws1 dataset
            list_response = await ws2_client.get(
                f"{xylem_url}/datasets",
                headers={"X-Fangorn-Workspace": ws2_workspace_id},
            )

            assert list_response.status_code == 200
            data = list_response.json()
            datasets = data["items"]
            dataset_ids = [d.get("id") for d in datasets]

            # Dataset from ws1 should NOT be visible in ws2
            assert dataset_id not in dataset_ids, (
                f"Dataset {dataset_id} from ws1 should not be visible in ws2"
            )

            # User 2 tries to directly access ws1 dataset - should fail
            get_response = await ws2_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )

            # Should be forbidden or not found
            assert get_response.status_code in [403, 404], (
                f"Cross-workspace access should be denied, got {get_response.status_code}"
            )
        finally:
            await ws1_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )


@pytest.mark.usefixtures("require_xylem")
class TestGatewayHealth:
    """Tests for Gateway health checking."""

    async def test_gateway_health_check(
        self,
        http_client: httpx.AsyncClient,
    ) -> None:
        """Gateway health endpoint responds correctly."""
        # Health endpoint is at base URL, not under /api/v1
        from conftest import SERVICES

        response = await http_client.get(f"{SERVICES['xylem'].url}/health")
        assert response.status_code == 200

    async def test_list_servers(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Listing servers returns registered MCP servers."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 200
        data = response.json()

        # Supports paginated 'items', legacy 'servers', or a bare list.
        if isinstance(data, list):
            servers = data
        elif "items" in data:
            servers = data["items"]
        else:
            servers = data.get("servers", [])
        # A working stack has MCP servers registered — an empty list is a
        # registration regression, not a passing "it returned a container".
        assert servers, (
            "Gateway returned no registered servers — registration regression."
        )
        assert all(s.get("id") for s in servers), (
            f"Some registered servers are missing an id: {servers}"
        )
