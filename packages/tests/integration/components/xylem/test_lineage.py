"""Integration tests for Xylem dataset lineage.

Tests the full write path (tool invocation → lineage recording) and
read path (lineage API → graph response) against real services.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_lineage.py -v
"""

import httpx
import pytest
from conftest import GEOSPATIAL_BUFFER_TOOL, GEOSPATIAL_SERVER_ID, buffer_point_args

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

# The source dataset for the write-path tests. Lineage is Xylem's subject, so
# the producer is in-cluster roots-geospatial-geoprocessing Buffer around a fixed point — a
# public upstream (ArcGIS) outage must not turn lineage red.
_PRODUCER_URL = (
    "{xylem_url}/gateway/tools/"
    f"{GEOSPATIAL_SERVER_ID}/{GEOSPATIAL_BUFFER_TOOL}/invoke"
)
_PRODUCER_TOOL_NAME = f"{GEOSPATIAL_SERVER_ID}.{GEOSPATIAL_BUFFER_TOOL}"


async def _invoke_tool(
    client: httpx.AsyncClient,
    url: str,
    *,
    json: dict,
    workspace_id: str,
) -> httpx.Response:
    """POST a gateway tool invocation; the caller asserts on the status.

    Every producer here is in-cluster, so a timeout or connection error is a
    real failure — there is no external upstream to excuse it.
    """
    return await client.post(
        url,
        json=json,
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=30.0,
    )


@pytest.mark.usefixtures("require_xylem")
class TestLineageEndpoint:
    """Tests for GET /api/v1/lineage/{dataset_id} response shape."""

    async def test_lineage_returns_valid_graph(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
    ) -> None:
        """Lineage endpoint returns a valid graph response for any dataset."""
        dataset_id = f"test-lineage-{unique_id}"

        response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "title": "Lineage Test Dataset",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 201

        try:
            lineage = await authenticated_client.get(
                f"{xylem_url}/lineage/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

            assert lineage.status_code == 200
            graph = lineage.json()
            assert graph["root_id"] == dataset_id
            assert isinstance(graph["nodes"], list)
            assert isinstance(graph["edges"], list)
            # Root always present as a node
            node_ids = [n["id"] for n in graph["nodes"]]
            assert dataset_id in node_ids
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_lineage_direction_filtering(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
    ) -> None:
        """Direction parameter is accepted and returns valid responses."""
        dataset_id = f"test-lineage-dir-{unique_id}"

        await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "title": "Direction Test",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        try:
            for direction in ("ancestors", "descendants", "both"):
                response = await authenticated_client.get(
                    f"{xylem_url}/lineage/{dataset_id}",
                    params={"direction": direction, "depth": 5},
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
                assert response.status_code == 200, (
                    f"direction={direction} failed: {response.text}"
                )
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_lineage_invalid_direction_rejected(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Invalid direction parameter returns 422."""
        response = await authenticated_client.get(
            f"{xylem_url}/lineage/any-dataset",
            params={"direction": "invalid"},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 422

    async def test_lineage_nonexistent_dataset_returns_root_only(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Non-existent dataset returns graph with just the root node."""
        response = await authenticated_client.get(
            f"{xylem_url}/lineage/does-not-exist-999",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200
        graph = response.json()
        assert graph["root_id"] == "does-not-exist-999"
        assert len(graph["edges"]) == 0


@pytest.mark.usefixtures(
    "require_xylem",
    "require_roots_geospatial_geoprocessing",
    "require_roots_platform_analytics",
)
class TestLineageRecording:
    """Tests that tool invocations through the gateway record lineage.

    Gated on the components these tests actually drive (geospatial + analytics):
    if a component is disabled in components.yaml the test skips. But when
    the component IS available, a failed invocation or missing lineage edge
    is a real failure — not something to skip past. A skip here used to hide
    broken lineage recording behind "the tool didn't produce a dataset".
    """

    async def test_tool_invocation_creates_lineage_edges(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Invoking a tool that produces a dataset records lineage."""
        # Invoke a real dataset-producing tool through the gateway.
        tool_call_id = f"test-inv-{unique_id}"
        response = await _invoke_tool(
            authenticated_client,
            _PRODUCER_URL.format(xylem_url=xylem_url),
            json={
                "arguments": buffer_point_args(f"Lineage source {unique_id}"),
                "tool_call_meta": {
                    "execution_id": f"exec-test-{unique_id}",
                    "workspace_id": workspace_id,
                    "tool_call_id": tool_call_id,
                    "tool_name": _PRODUCER_TOOL_NAME,
                },
            },
            workspace_id=workspace_id,
        )

        # The component is available (require_* gated above), so a failed
        # invocation is a real failure, not a reason to skip.
        assert response.status_code == 200, (
            f"Tool invocation failed: {response.status_code} {response.text}"
        )

        result = response.json()
        assert result.get("persisted"), (
            f"Tool invocation did not persist a dataset. Response: {result}"
        )

        output_id = result["datastore_ref"]

        try:
            # Query lineage for the output dataset
            lineage = await authenticated_client.get(
                f"{xylem_url}/lineage/{output_id}",
                params={"direction": "ancestors"},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert lineage.status_code == 200

            graph = lineage.json()
            assert graph["root_id"] == output_id

            # Should have at least the root dataset + its producing invocation
            node_types = {n["type"] for n in graph["nodes"]}
            assert "dataset" in node_types

            # The invocation that produced this dataset MUST be recorded —
            # this is the whole point of the test. A previously-optional
            # `if invocation_nodes:` let broken lineage recording pass.
            invocation_nodes = [n for n in graph["nodes"] if n["type"] == "invocation"]
            assert invocation_nodes, (
                "Lineage graph has no invocation node — the tool call that "
                f"produced {output_id} was not recorded. Nodes: {graph['nodes']}"
            )
            inv = invocation_nodes[0]
            assert inv["server_id"] == GEOSPATIAL_SERVER_ID
            assert inv["tool_name"] == GEOSPATIAL_BUFFER_TOOL
            assert inv.get("arguments") is not None
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{output_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_chained_invocations_produce_connected_lineage(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Two sequential tool calls produce a connected lineage chain."""
        # Step 1: Produce dataset A via a real dataset-producing tool.
        call_id_1 = f"test-chain-1-{unique_id}"
        resp1 = await _invoke_tool(
            authenticated_client,
            _PRODUCER_URL.format(xylem_url=xylem_url),
            json={
                "arguments": buffer_point_args(f"Lineage source {unique_id}"),
                "tool_call_meta": {
                    "execution_id": f"exec-chain-{unique_id}",
                    "workspace_id": workspace_id,
                    "tool_call_id": call_id_1,
                    "tool_name": _PRODUCER_TOOL_NAME,
                },
            },
            workspace_id=workspace_id,
        )

        assert resp1.status_code == 200 and resp1.json().get("persisted"), (
            f"First tool invocation did not persist a dataset: "
            f"{resp1.status_code} {resp1.text}"
        )

        dataset_a = resp1.json()["datastore_ref"]

        # Fetch dataset A's metadata to build a proper RunSQLQuery descriptor.
        meta_a = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_a}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_a.status_code == 200, f"Dataset A metadata: {meta_a.text}"
        meta_a_json = meta_a.json()
        table_a = meta_a_json.get("table_name") or "input"

        # Step 2: Run analytics on dataset A (produces dataset B). RunSQLQuery
        # takes `sql_query` (not `query`) and a structured `datasets` list with
        # the table descriptor — matching the contract in test_data_lifecycle.
        call_id_2 = f"test-chain-2-{unique_id}"
        resp2 = await authenticated_client.post(
            f"{xylem_url}/gateway/tools/roots-platform-analytics/RunSQLQuery/invoke",
            json={
                "arguments": {
                    "datasets": [
                        {
                            "id": dataset_a,
                            "workspace_id": workspace_id,
                            "title": meta_a_json.get("title", "Chain Step 1"),
                            "table_name": table_a,
                            "location": meta_a_json.get("location"),
                            "structure": "structured",
                            "mime_type": "application/vnd.apache.parquet",
                        }
                    ],
                    "sql_query": f'SELECT * FROM "{table_a}" LIMIT 5',
                    "result_name": "Chain Step 2",
                },
                "tool_call_meta": {
                    "execution_id": f"exec-chain-{unique_id}",
                    "workspace_id": workspace_id,
                    "tool_call_id": call_id_2,
                    "tool_name": "roots-analytics.RunSQLQuery",
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=30.0,
        )

        if resp2.status_code != 200 or not resp2.json().get("persisted"):
            # Cleanup first dataset, then fail — the component is available,
            # so a non-persisting analytics call is a real regression.
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_a}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            pytest.fail(
                f"Second tool invocation did not persist a dataset: "
                f"{resp2.status_code} {resp2.text}"
            )

        dataset_b = resp2.json()["datastore_ref"]

        try:
            # Query lineage for dataset B — should show full chain
            lineage = await authenticated_client.get(
                f"{xylem_url}/lineage/{dataset_b}",
                params={"direction": "ancestors"},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert lineage.status_code == 200

            graph = lineage.json()
            node_ids = {n["id"] for n in graph["nodes"]}

            # Dataset B should be in the graph
            assert dataset_b in node_ids

            # The chain MUST be recorded: dataset A is an ancestor of B,
            # connected through invocation nodes and edges. A previously-
            # optional `if dataset_a in node_ids:` let a broken chain pass.
            assert dataset_a in node_ids, (
                f"Lineage chain broken: ancestor {dataset_a} not in graph for "
                f"{dataset_b}. Nodes: {sorted(node_ids)}"
            )
            invocation_nodes = [n for n in graph["nodes"] if n["type"] == "invocation"]
            assert len(invocation_nodes) >= 1, (
                f"Connected chain has no invocation nodes. Nodes: {graph['nodes']}"
            )
            # Two invocations (fetch + analytics) → at least two edges.
            assert len(graph["edges"]) >= 2, (
                f"Chain should have >=2 edges, got {len(graph['edges'])}: "
                f"{graph['edges']}"
            )

        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_b}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_a}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )


@pytest.mark.usefixtures("require_xylem", "require_roots_platform_artifacts")
class TestArtifactLineageRecording:
    """``POST /lineage/artifact`` records provenance on the save that happened.

    An artifact is the one workspace object whose id is NOT its producing tool
    call id — roots mints a uuid for it, while a dataset from a feature query is
    named after the tool_call_id. That mismatch is what let the endpoint mint a
    SECOND invocation keyed by the artifact id, drawing one save as two nodes:
    the parented one plus a childless duplicate. Only a real SaveArtifact
    reproduces it, so this drives that tool through the gateway.
    """

    async def test_one_save_is_one_invocation_node(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        tool_call_id = f"test-artsave-{unique_id}"
        execution_id = f"exec-artsave-{unique_id}"
        saved = await authenticated_client.post(
            f"{xylem_url}/gateway/tools/roots-platform-artifacts/SaveArtifact/invoke",
            json={
                "arguments": {
                    "title": f"Lineage Test Report {unique_id}",
                    "content": (
                        "<!DOCTYPE html><html><body><h1>Lineage test</h1>"
                        "<p>Fixed figures, no data.</p></body></html>"
                    ),
                    "artifact_type": "html",
                },
                "tool_call_meta": {
                    "execution_id": execution_id,
                    "workspace_id": workspace_id,
                    "tool_call_id": tool_call_id,
                    "tool_name": "roots-artifacts.SaveArtifact",
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=60.0,
        )
        assert saved.status_code == 200 and saved.json().get("persisted"), (
            f"SaveArtifact did not persist a document: {saved.status_code} {saved.text}"
        )
        artifact_id = saved.json()["datastore_ref"]

        # Everything after the artifact exists runs inside the try, so a failing
        # assertion still reaps it from the shared workspace.
        try:
            # The precondition for the bug: the artifact's id is not the call's id.
            assert artifact_id != tool_call_id, (
                "artifact id equals the tool_call_id — this fixture no longer "
                "reproduces the duplicate-node case"
            )

            recorded = await authenticated_client.post(
                f"{xylem_url}/lineage/artifact",
                json={"artifact_id": artifact_id, "execution_ids": [execution_id]},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert recorded.status_code == 202, (
                f"artifact lineage record failed: {recorded.text}"
            )
            assert recorded.json()["status"] == "recorded"

            lineage = await authenticated_client.get(
                f"{xylem_url}/lineage/{artifact_id}",
                params={"direction": "ancestors", "depth": 5},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert lineage.status_code == 200
            graph = lineage.json()

            producers = {
                e["source"] for e in graph["edges"] if e["target"] == artifact_id
            }
            assert producers == {f"inv-{tool_call_id}"}, (
                f"expected exactly the recorded save of {artifact_id} as its "
                f"producer, got {sorted(producers)}"
            )
            node_ids = {n["id"] for n in graph["nodes"]}
            assert f"inv-{artifact_id}" not in node_ids, (
                "a second invocation was minted for the same save — the "
                f"duplicate node is back. Nodes: {sorted(node_ids)}"
            )
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{artifact_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    @pytest.mark.usefixtures(
        "require_roots_geospatial_geoprocessing", "require_roots_platform_analytics"
    )
    async def test_artifact_is_credited_to_the_query_result_not_the_raw_fetch(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Provenance is where the dataflow ended, with the fetch still reachable.

        Crediting the datasets a session READ drew the report as if it came
        straight off raw data and left the query that computed its figures
        outside the artifact's ancestors entirely.
        """
        execution_id = f"exec-frontier-{unique_id}"
        fetch_call_id = f"test-frontier-fetch-{unique_id}"
        sql_call_id = f"test-frontier-sql-{unique_id}"
        save_call_id = f"test-frontier-save-{unique_id}"

        fetched = await _invoke_tool(
            authenticated_client,
            _PRODUCER_URL.format(xylem_url=xylem_url),
            json={
                "arguments": buffer_point_args(f"Lineage source {unique_id}"),
                "tool_call_meta": {
                    "execution_id": execution_id,
                    "workspace_id": workspace_id,
                    "tool_call_id": fetch_call_id,
                    "tool_name": _PRODUCER_TOOL_NAME,
                },
            },
            workspace_id=workspace_id,
        )
        assert fetched.status_code == 200 and fetched.json().get("persisted"), (
            f"Source fetch did not persist a dataset: {fetched.text}"
        )
        raw_id = fetched.json()["datastore_ref"]

        artifact_id = None
        result_id = None
        try:
            meta = await authenticated_client.get(
                f"{xylem_url}/datasets/{raw_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert meta.status_code == 200, meta.text
            raw_meta = meta.json()
            table = raw_meta.get("table_name") or "input"

            queried = await authenticated_client.post(
                f"{xylem_url}/gateway/tools/roots-platform-analytics/RunSQLQuery/invoke",
                json={
                    "arguments": {
                        "datasets": [
                            {
                                "id": raw_id,
                                "workspace_id": workspace_id,
                                "title": raw_meta.get("title", "Raw fetch"),
                                "table_name": table,
                                "location": raw_meta.get("location"),
                                "structure": "structured",
                                "mime_type": "application/vnd.apache.parquet",
                            }
                        ],
                        "sql_query": f'SELECT count(*) AS n FROM "{table}"',
                        "result_name": "Frontier Count",
                    },
                    "tool_call_meta": {
                        "execution_id": execution_id,
                        "workspace_id": workspace_id,
                        "tool_call_id": sql_call_id,
                        "tool_name": "roots-analytics.RunSQLQuery",
                    },
                },
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=60.0,
            )
            assert queried.status_code == 200 and queried.json().get("persisted"), (
                f"analytics query did not persist a result: {queried.text}"
            )
            result_id = queried.json()["datastore_ref"]

            saved = await authenticated_client.post(
                f"{xylem_url}/gateway/tools/roots-platform-artifacts/SaveArtifact/invoke",
                json={
                    "arguments": {
                        "title": f"Frontier Report {unique_id}",
                        "content": (
                            "<!DOCTYPE html><html><body><h1>Count</h1></body></html>"
                        ),
                        "artifact_type": "html",
                    },
                    "tool_call_meta": {
                        "execution_id": execution_id,
                        "workspace_id": workspace_id,
                        "tool_call_id": save_call_id,
                        "tool_name": "roots-artifacts.SaveArtifact",
                    },
                },
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=60.0,
            )
            assert saved.status_code == 200 and saved.json().get("persisted"), (
                saved.text
            )
            artifact_id = saved.json()["datastore_ref"]

            recorded = await authenticated_client.post(
                f"{xylem_url}/lineage/artifact",
                json={"artifact_id": artifact_id, "execution_ids": [execution_id]},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert recorded.status_code == 202, recorded.text

            lineage = await authenticated_client.get(
                f"{xylem_url}/lineage/{artifact_id}",
                params={"direction": "ancestors", "depth": 5},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert lineage.status_code == 200
            graph = lineage.json()

            parents = {
                e["source"]
                for e in graph["edges"]
                if e["target"] == f"inv-{save_call_id}"
            }
            assert parents == {result_id}, (
                f"expected the query result {result_id} as the sole source, got "
                f"{sorted(parents)}"
            )
            assert raw_id in {n["id"] for n in graph["nodes"]}, (
                f"raw fetch {raw_id} unreachable from the artifact; ancestors must "
                f"still walk through the query. Nodes: "
                f"{[n['id'] for n in graph['nodes']]}"
            )
        finally:
            for object_id in (artifact_id, result_id, raw_id):
                if object_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{object_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )

    async def test_unknown_artifact_is_not_recorded(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Provenance for an object that was never created is meaningless.

        Recording it anyway wrote an invocation row and edges hanging off
        nothing, for any id a caller cared to claim.
        """
        ghost_id = f"test-never-saved-{unique_id}"

        recorded = await authenticated_client.post(
            f"{xylem_url}/lineage/artifact",
            json={"artifact_id": ghost_id, "execution_ids": [f"exec-{unique_id}"]},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert recorded.status_code == 404, recorded.text

        lineage = await authenticated_client.get(
            f"{xylem_url}/lineage/{ghost_id}",
            params={"direction": "ancestors"},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert lineage.status_code == 200
        graph = lineage.json()
        assert graph["edges"] == [], (
            f"lineage was written for an object that does not exist: {graph}"
        )

    async def test_revised_artifact_records_on_the_newest_write(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """A save then an update are two real writes of one object.

        Both are genuine tool calls, so both stay in the graph — but the
        provenance must land on the write that produced the CURRENT content, and
        neither write may spawn an invocation keyed by the artifact id.
        """
        save_call_id = f"test-artrev-save-{unique_id}"
        update_call_id = f"test-artrev-upd-{unique_id}"
        execution_id = f"exec-artrev-{unique_id}"
        base = "<!DOCTYPE html><html><body><h1>v{}</h1></body></html>"

        saved = await authenticated_client.post(
            f"{xylem_url}/gateway/tools/roots-platform-artifacts/SaveArtifact/invoke",
            json={
                "arguments": {
                    "title": f"Revision Test {unique_id}",
                    "content": base.format(1),
                    "artifact_type": "html",
                },
                "tool_call_meta": {
                    "execution_id": execution_id,
                    "workspace_id": workspace_id,
                    "tool_call_id": save_call_id,
                    "tool_name": "roots-artifacts.SaveArtifact",
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=60.0,
        )
        assert saved.status_code == 200 and saved.json().get("persisted"), saved.text
        artifact_id = saved.json()["datastore_ref"]

        try:
            updated = await authenticated_client.post(
                f"{xylem_url}/gateway/tools/roots-platform-artifacts/UpdateArtifact/invoke",
                json={
                    "arguments": {
                        "artifact_id": artifact_id,
                        "content": base.format(2),
                    },
                    "tool_call_meta": {
                        "execution_id": execution_id,
                        "workspace_id": workspace_id,
                        "tool_call_id": update_call_id,
                        "tool_name": "roots-artifacts.UpdateArtifact",
                    },
                },
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=60.0,
            )
            assert updated.status_code == 200 and updated.json().get("persisted"), (
                updated.text
            )

            recorded = await authenticated_client.post(
                f"{xylem_url}/lineage/artifact",
                json={"artifact_id": artifact_id, "execution_ids": [execution_id]},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert recorded.status_code == 202, recorded.text

            lineage = await authenticated_client.get(
                f"{xylem_url}/lineage/{artifact_id}",
                params={"direction": "ancestors", "depth": 5},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert lineage.status_code == 200
            graph = lineage.json()

            producers = {
                e["source"] for e in graph["edges"] if e["target"] == artifact_id
            }
            assert producers == {f"inv-{save_call_id}", f"inv-{update_call_id}"}, (
                f"expected both real writes as producers, got {sorted(producers)}"
            )
            node_ids = {n["id"] for n in graph["nodes"]}
            assert f"inv-{artifact_id}" not in node_ids, (
                f"a phantom invocation was minted for the revision: {sorted(node_ids)}"
            )
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{artifact_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )


@pytest.mark.usefixtures("require_xylem")
class TestLineageWorkspaceIsolation:
    """Tests that lineage respects workspace boundaries."""

    async def test_lineage_not_visible_across_workspaces(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        xylem_url: str,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
    ) -> None:
        """Lineage in workspace 1 is not visible from workspace 2."""
        dataset_id = f"test-iso-{unique_id}"

        # Create dataset in ws1
        response = await ws1_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "title": "Isolation Test",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert response.status_code == 201

        try:
            # Query lineage from ws2 — should not see ws1's dataset
            lineage = await ws2_client.get(
                f"{xylem_url}/lineage/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws2_workspace_id},
            )
            assert lineage.status_code == 200
            graph = lineage.json()

            # Root node exists but has no metadata (not in ws2)
            root = next((n for n in graph["nodes"] if n["id"] == dataset_id), None)
            if root:
                assert root.get("source") is None  # No metadata from ws1 leaks
        finally:
            await ws1_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
