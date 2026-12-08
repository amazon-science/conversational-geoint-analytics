"""Integration tests for the gateway's two tool-call surfaces across roots servers.

An agent reaches a roots tool either through Xylem's gateway MCP (the
``xylem-passthrough://`` session) or through the gateway's REST invoke. Both
must register the same thing for the same call. This validates:

1. **Surface parity**: the same tool and arguments through each surface yield
   catalogue entries with the same structure, MIME type, columns and dimensions.
2. **Projection correctness**: the REST artifact (WorkspaceRef) is a faithful
   subset of its catalogue entry, with no transport fields leaked.

Tested with REAL arguments against every registered roots server that produces
data. Every registered output is reaped at teardown.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/data/test_response_contract.py -v
"""

import uuid

import httpx
import pytest
from conftest import (
    DatasetTracker,
    catalogue_table_name,
    create_mcp_session,
    fetch_persisted_object,
    roots_passthrough_url,
    timed_step,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

# Fields that MUST be present in a WorkspaceRef artifact from the gateway
WORKSPACE_REF_REQUIRED_FIELDS = {"id", "structure", "mime_type", "table_name"}

# Fields that MUST NOT leak from WorkspaceObject into the gateway artifact
WORKSPACE_OBJECT_ONLY_FIELDS = {
    "location",
    "workspace_id",
    "provenance",
    "status",
    "fill_pattern",
    "language",
    "description",
}

# Known data-producing invocations per server with real arguments.
# Each entry must produce a dataset when called with these args.
SERVER_INVOCATIONS = {
    "roots-platform-analytics": {
        "tool_name": "RunSQLQuery",
        "needs_dataset": True,
    },
    "roots-geospatial-esri-1": {
        "tool_name": "ASAMeventsV1",
        "arguments": {
            "layer": 0,
            "location": "POLYGON((-180 -60, -180 60, 180 60, 180 -60, -180 -60))",
            "where_clause": "1=1",
        },
    },
}

# Dimension fields that legitimately differ between two calls of a live source
# (the data can change between them); everything else must match exactly.
VOLATILE_DIMENSION_FIELDS = {
    "spatial": {"extent"},
    "temporal": {"time_range"},
}


def _stable_dimensions(dims: dict | None) -> dict:
    """``dims`` without the fields two calls of a live source may disagree on."""
    return {
        name: {
            k: v
            for k, v in (info or {}).items()
            if k not in VOLATILE_DIMENSION_FIELDS.get(name, set())
        }
        for name, info in (dims or {}).items()
    }


def _without_column_types(dims: dict) -> dict:
    """``dims`` with ``tabular.columns`` reduced to the non-geometry column names.

    A producer leaves its geometry column out of ``tabular.columns`` and names
    it in ``spatial.geometry_column``; the catalogue reads every column of the
    stored file, geometry included. Dropping the declared geometry column puts
    both on the producer's convention, so any other column difference fails.
    """
    trimmed = dict(dims)
    tabular = dims.get("tabular")
    if tabular:
        geometry = (dims.get("spatial") or {}).get("geometry_column")
        trimmed["tabular"] = {
            **tabular,
            "columns": [
                c["name"] for c in tabular.get("columns") or [] if c["name"] != geometry
            ],
        }
    return trimmed


@pytest.mark.usefixtures("require_xylem")
class TestGatewaySurfaceParity:
    """The gateway MCP and REST invoke register the same output for one call.

    For each registered server:
    1. Call the tool through the ``xylem-passthrough://`` MCP session
    2. Call the SAME tool through the gateway REST invoke
    3. Fetch both catalogue entries
    4. Assert: the entries match
    5. Assert: the REST artifact is a faithful projection (no leak, no mutation)
    """

    async def _get_registered_servers(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> set[str]:
        """Get the set of registered server IDs from the gateway."""
        async with timed_step("list gateway servers"):
            response = await authenticated_client.get(
                f"{xylem_url}/gateway/servers",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=30.0,
            )
        assert response.status_code == 200
        data = response.json()
        server_list = data.get("items", data.get("servers", data))
        return {s.get("server_id") or s.get("id") for s in server_list}

    async def _invoke_via_rest(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        server_id: str,
        tool_name: str,
        arguments: dict,
    ) -> dict:
        """Invoke via gateway REST. Returns the ToolInvocationResult dict."""
        tool_call_id = f"test-parity-{uuid.uuid4().hex[:8]}"
        async with timed_step(
            f"REST invoke (tool_call_id={tool_call_id})",
            server=server_id,
            tool=tool_name,
        ):
            response = await authenticated_client.post(
                f"{xylem_url}/gateway/tools/{server_id}/{tool_name}/invoke",
                json={
                    "arguments": arguments,
                    "tool_call_meta": {
                        "execution_id": "integ-test-surface-parity",
                        "workspace_id": workspace_id,
                        "tool_call_id": tool_call_id,
                        "tool_name": f"{server_id}_{tool_name}",
                    },
                },
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=90.0,
            )
        assert response.status_code == 200, (
            f"REST {server_id}/{tool_name}: {response.status_code} {response.text}"
        )
        return response.json()

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_mcp_and_rest_register_the_same_output(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        test_dataset: dict,
        mcp_timeout_external: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """For each registered server: both surfaces register matching entries."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }
        registered = await self._get_registered_servers(
            authenticated_client, xylem_url, workspace_id
        )

        validated = []
        skipped = []

        for server_id, spec in SERVER_INVOCATIONS.items():
            if server_id not in registered:
                skipped.append(f"{server_id} (not registered)")
                continue

            tool_name = spec["tool_name"]
            context = f"{server_id}/{tool_name}"
            target = {"server": server_id, "tool": tool_name}

            if spec.get("needs_dataset"):
                table_name = catalogue_table_name(test_dataset)
                arguments = {
                    "datasets": [test_dataset["id"]],
                    "sql_query": f'SELECT * FROM "{table_name}" LIMIT 5',
                }
            else:
                arguments = spec["arguments"]

            # === Surface 1: gateway MCP (passthrough session) ===
            async with (
                timed_step("gateway MCP call", **target),
                create_mcp_session(
                    roots_passthrough_url(server_id) + "/mcp",
                    auth_headers,
                    mcp_timeout_external,
                ) as session,
            ):
                result = await session.call_tool(name=tool_name, arguments=arguments)
            tracked_datasets.track_output(workspace_id, result)
            assert not result.isError, f"MCP {context}: {result.content}"
            async with timed_step("read MCP output's catalogue entry", **target):
                mcp_entry = await fetch_persisted_object(
                    authenticated_client, xylem_url, workspace_id, result
                )

            # === Surface 2: gateway REST invoke ===
            rest_result = await self._invoke_via_rest(
                authenticated_client,
                xylem_url,
                workspace_id,
                server_id,
                tool_name,
                arguments,
            )
            artifact = rest_result.get("artifact")
            if artifact:
                tracked_datasets.track(workspace_id, artifact["id"])
            assert not rest_result.get("is_error"), f"REST {context}: {rest_result}"
            assert artifact, f"REST {context}: produced no artifact: {rest_result}"

            # === Artifact shape is WorkspaceRef (no leaks) ===
            ref_missing = WORKSPACE_REF_REQUIRED_FIELDS - set(artifact.keys())
            assert not ref_missing, (
                f"REST {context}: artifact missing WorkspaceRef fields: "
                f"{ref_missing}. Got: {sorted(artifact.keys())}"
            )
            leaked = WORKSPACE_OBJECT_ONLY_FIELDS & set(artifact.keys())
            assert not leaked, (
                f"REST {context}: artifact leaks internal fields: {leaked}. "
                "The gateway must return output.ref, not the full WorkspaceObject."
            )

            async with timed_step("read REST output's catalogue entry", **target):
                response = await authenticated_client.get(
                    f"{xylem_url}/datasets/{artifact['id']}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                    timeout=30.0,
                )
            assert response.status_code == 200, (
                f"REST {context}: catalogue entry {artifact['id']} not readable: "
                f"{response.status_code} {response.text}"
            )
            rest_entry = response.json()

            # === Both surfaces registered the same output ===
            for entry in (mcp_entry, rest_entry):
                assert entry.get("workspace_id") == workspace_id, context
                assert entry.get("location"), f"{context}: entry has no location"
            for field in ("structure", "mime_type"):
                assert mcp_entry.get(field) == rest_entry.get(field), (
                    f"{context}: {field} differs — MCP={mcp_entry.get(field)!r}, "
                    f"REST={rest_entry.get(field)!r}"
                )
            mcp_dims = _stable_dimensions(mcp_entry.get("dimensions"))
            rest_dims = _stable_dimensions(rest_entry.get("dimensions"))
            assert mcp_dims == rest_dims, (
                f"{context}: dimensions differ between surfaces.\n"
                f"  MCP:  {mcp_dims}\n  REST: {rest_dims}"
            )

            # === Artifact projection matches its catalogue entry ===
            assert artifact["structure"].lower() == rest_entry["structure"].lower(), (
                f"{context}: artifact.structure doesn't match catalogue"
            )
            assert artifact["mime_type"] == rest_entry.get("mime_type"), (
                f"{context}: artifact.mime_type doesn't match catalogue"
            )
            # The artifact carries the tool's column types (pandas dtypes) and
            # the catalogue the Parquet file's (Arrow), so compare columns by
            # name and every other dimension field exactly.
            if artifact.get("dimensions") and rest_entry.get("dimensions"):
                assert _without_column_types(
                    artifact["dimensions"]
                ) == _without_column_types(rest_entry["dimensions"]), (
                    f"{context}: artifact.dimensions doesn't match catalogue"
                )

            validated.append(context)

        assert validated, f"No servers produced data for validation. Skipped: {skipped}"
        print(f"\n  Validated ({len(validated)}): {validated}")
        if skipped:
            print(f"  Skipped ({len(skipped)}): {skipped}")
