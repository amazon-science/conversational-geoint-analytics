"""Integration tests for the gateway invocation response contract.

Validates that tool invocations through the Xylem gateway return a
ToolInvocationResult whose ``artifact`` field conforms to the WorkspaceRef
schema — not the full WorkspaceObject.

The structural guarantee:
  - Roots servers produce a full WorkspaceObject (with location, workspace_id,
    provenance, status, fill_pattern).
  - The gateway registers the object, then returns ``output.ref`` — a
    WorkspaceRef projection that carries enough metadata for agents (id, title,
    table_name, structure, columns, dimensions, annotations, size) WITHOUT
    transport-layer details (no S3 location, no workspace_id).

These tests drive a DETERMINISTIC, in-cluster dataset-producing tool
(``roots-geospatial-geoprocessing/Buffer`` around a fixed point, the same producer used by
``test_lineage.py``) so the artifact contract is actually exercised and a public
upstream outage (ArcGIS) can't turn it red. The earlier version invoked
arbitrary tools with empty arguments and skipped at three layers (no tools /
non-200 / no artifact), meaning the contract was never verified on a healthy
stack. Because the tests are gated on ``require_roots_geospatial_geoprocessing``, a tool that
fails to produce an artifact is a real regression, not a skip.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_invocation_response_contract.py -v
"""

import httpx
import pytest
from conftest import (
    GEOSPATIAL_BUFFER_TOOL,
    GEOSPATIAL_SERVER_ID,
    assert_invocation_success,
    buffer_point_args,
)

from fangorn.heartwood.models.dimensions.spatial import SpatialInfo
from fangorn.heartwood.models.dimensions.temporal import TemporalInfo

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

# A stable in-cluster tool that always persists a spatial dataset.
_PRODUCER_SERVER = GEOSPATIAL_SERVER_ID
_PRODUCER_TOOL = GEOSPATIAL_BUFFER_TOOL
_PRODUCER_ARGS = buffer_point_args("Invocation contract test")

# Fields that MUST be present in a WorkspaceRef artifact
WORKSPACE_REF_REQUIRED_FIELDS = {"id", "structure", "mime_type", "table_name"}

# Fields that MUST NOT leak from WorkspaceObject into the artifact
WORKSPACE_OBJECT_ONLY_FIELDS = {
    "location",
    "workspace_id",
    "provenance",
    "status",
    "fill_pattern",
    "language",
    "description",
}


async def _invoke_producer(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
) -> dict:
    """Invoke the deterministic producer tool and return the parsed result.

    Asserts the invocation succeeds (200) — the component is require_*-gated, so
    a non-2xx *response* or an error result is a real regression, never a
    reason to skip. The producer is in-cluster, so there is no external
    upstream to excuse a timeout either.
    """
    response = await client.post(
        f"{xylem_url}/gateway/tools/{_PRODUCER_SERVER}/{_PRODUCER_TOOL}/invoke",
        json={
            "arguments": _PRODUCER_ARGS,
            "tool_call_meta": {
                "execution_id": f"exec-contract-{unique_id}",
                "workspace_id": workspace_id,
                "tool_call_id": f"test-contract-{unique_id}",
                "tool_name": f"{_PRODUCER_SERVER}.{_PRODUCER_TOOL}",
            },
        },
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=60.0,
    )
    assert response.status_code == 200, (
        f"Producer tool invocation failed ({response.status_code}): {response.text}"
    )
    data = response.json()
    assert_invocation_success(data, f"{_PRODUCER_SERVER}/{_PRODUCER_TOOL}")
    return data


@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_geoprocessing")
class TestInvocationArtifactShape:
    """Gateway invocation returns WorkspaceRef-shaped artifacts, not WorkspaceObject."""

    async def test_successful_invocation_artifact_is_workspace_ref(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """A dataset-producing invocation returns an artifact matching WorkspaceRef."""
        data = await _invoke_producer(
            authenticated_client, xylem_url, workspace_id, unique_id
        )
        output_id = data.get("datastore_ref")
        try:
            assert data.get("persisted"), (
                f"Producer tool did not persist a dataset: {data}"
            )
            artifact = data.get("artifact")
            assert artifact is not None, (
                f"Persisted invocation returned no artifact: {data}"
            )

            # --- Core contract assertions ---

            # WorkspaceRef required fields must be present
            missing = WORKSPACE_REF_REQUIRED_FIELDS - set(artifact.keys())
            assert not missing, (
                f"Artifact missing WorkspaceRef fields: {missing}. "
                f"Got keys: {sorted(artifact.keys())}"
            )

            # WorkspaceObject-only fields must NOT be present
            leaked = WORKSPACE_OBJECT_ONLY_FIELDS & set(artifact.keys())
            assert not leaked, (
                f"Artifact contains WorkspaceObject-only fields that should not "
                f"cross the gateway boundary: {leaked}. The gateway should return "
                f"output.ref (WorkspaceRef), not the full object."
            )

            # Type assertions on required fields
            assert isinstance(artifact["id"], str) and artifact["id"]
            assert isinstance(artifact["structure"], str)
            assert artifact["structure"].lower() in (
                "structured",
                "unstructured",
                "blob",
            )
            assert isinstance(artifact["mime_type"], str)
            assert isinstance(artifact["table_name"], str) and artifact["table_name"]
        finally:
            if output_id:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{output_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )

    async def test_invocation_result_structure(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """ToolInvocationResult has the expected typed top-level fields."""
        data = await _invoke_producer(
            authenticated_client, xylem_url, workspace_id, unique_id
        )
        output_id = data.get("datastore_ref")
        try:
            # ToolInvocationResult required top-level fields
            assert "content" in data
            assert "is_error" in data
            assert isinstance(data["content"], list)
            assert isinstance(data["is_error"], bool)
            # This is a successful producer call — it must NOT be an error.
            assert data["is_error"] is False, f"Producer call errored: {data}"

            # Optional but typed fields
            if "persisted" in data:
                assert isinstance(data["persisted"], bool)
            if "artifact" in data and data["artifact"] is not None:
                assert isinstance(data["artifact"], dict)
            if "datastore_ref" in data and data["datastore_ref"] is not None:
                assert isinstance(data["datastore_ref"], str)
        finally:
            if output_id:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{output_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )


@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_geoprocessing")
class TestArtifactDimensionsContract:
    """The dataset-producing artifact carries well-formed WorkspaceRef dimensions."""

    # Allowed keys per dimension sub-model are derived from the REAL heartwood
    # models, not hand-transcribed — so the contract check tracks the schema as
    # it evolves (a hardcoded list silently drifts and either misses new keys or
    # falsely rejects them).
    _SPATIAL_KEYS = set(SpatialInfo.model_fields.keys())
    _TEMPORAL_KEYS = set(TemporalInfo.model_fields.keys())

    async def test_artifact_dimensions_are_well_formed(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """The spatial producer yields an artifact with well-formed dimensions.

        Buffer writes polygon geometry, so its artifact MUST carry a
        dimensions object with a spatial sub-model. We assert that rather than
        looping over arbitrary tools and skipping when none happens to produce
        dimensions (the old behaviour, which never actually checked the
        contract).
        """
        data = await _invoke_producer(
            authenticated_client, xylem_url, workspace_id, unique_id
        )
        output_id = data.get("datastore_ref")
        try:
            artifact = data.get("artifact")
            assert artifact is not None, f"No artifact produced: {data}"

            dims = artifact.get("dimensions")
            assert isinstance(dims, dict) and dims, (
                f"Spatial producer artifact has no dimensions: {artifact}"
            )

            # A spatial feature query must surface a spatial dimension.
            assert dims.get("spatial"), (
                f"Buffer is spatial but artifact has no spatial dimension: {dims}"
            )
            spatial = dims["spatial"]
            assert isinstance(spatial, dict)
            unexpected = set(spatial) - self._SPATIAL_KEYS
            assert not unexpected, f"Unexpected spatial dimension keys: {unexpected}"

            # Temporal is optional, but if present must be well-formed.
            if dims.get("temporal"):
                temporal = dims["temporal"]
                assert isinstance(temporal, dict)
                unexpected = set(temporal) - self._TEMPORAL_KEYS
                assert not unexpected, (
                    f"Unexpected temporal dimension keys: {unexpected}"
                )
        finally:
            if output_id:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{output_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
