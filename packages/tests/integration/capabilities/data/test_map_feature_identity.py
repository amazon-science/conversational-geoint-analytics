"""A connector-produced spatial dataset is identifiable on the map.

The invariant, walked end to end with a REAL ESRI query through the
gateway: the connector's OID field reaches the catalogue as
``dimensions.tabular.identity_column``, and the map data endpoint emits
``Feature.id`` from that column's values — never synthesized indexes.
This is the contract map hover/selection depends on.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/data/test_map_feature_identity.py -v
"""

import httpx
import pytest
from conftest import timed_step

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

ESRI_SERVER_ID = "roots-geospatial-esri-1"
ESRI_TOOL = "ASAMeventsV1"
ESRI_ARGUMENTS = {
    "layer": 0,
    "location": "POLYGON((-180 -60, -180 60, 180 60, 180 -60, -180 -60))",
    "where_clause": "1=1",
}


@pytest.mark.usefixtures("require_roots_geospatial_esri_1")
class TestMapFeatureIdentityEndToEnd:
    async def test_connector_features_are_identifiable_on_the_map(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        headers = {"X-Fangorn-Workspace": workspace_id}
        tool_call_id = f"test-map-identity-{unique_id}"
        target = {"server": ESRI_SERVER_ID, "tool": ESRI_TOOL}

        async with timed_step(
            f"gateway invoke (tool_call_id={tool_call_id})", **target
        ):
            response = await authenticated_client.post(
                f"{xylem_url}/gateway/tools/{ESRI_SERVER_ID}/{ESRI_TOOL}/invoke",
                json={
                    "arguments": ESRI_ARGUMENTS,
                    "tool_call_meta": {
                        "execution_id": "integ-test-map-identity",
                        "workspace_id": workspace_id,
                        "tool_call_id": tool_call_id,
                        "tool_name": f"{ESRI_SERVER_ID}_{ESRI_TOOL}",
                    },
                },
                headers=headers,
                timeout=90.0,
            )
        assert response.status_code == 200, response.text
        result = response.json()
        assert not result.get("is_error"), f"ESRI invocation failed: {result}"
        artifact = result.get("artifact")
        assert artifact, "gateway produced no artifact for the ESRI query"
        dataset_id = artifact["id"]

        try:
            # The connector's declaration reached the catalogue: ESRI layers
            # carry an esriFieldTypeOID field, resolved at discovery — never
            # guessed from the data.
            async with timed_step(f"read catalogue entry {dataset_id}", **target):
                meta_response = await authenticated_client.get(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers=headers,
                    timeout=30.0,
                )
            assert meta_response.status_code == 200, meta_response.text
            meta = meta_response.json()
            tabular = (meta.get("dimensions") or {}).get("tabular") or {}
            identity_column = tabular.get("identity_column")
            assert identity_column, (
                f"ESRI dataset declared no identity_column — the OID "
                f"declaration was lost between connector and catalogue. "
                f"dimensions: {meta.get('dimensions')}"
            )

            # The map endpoint identifies every feature by that column's
            # values — the exact contract hover/selection needs.
            async with timed_step(f"read map data {dataset_id}", **target):
                data_response = await authenticated_client.get(
                    f"{xylem_url}/datasets/{dataset_id}/data",
                    params={"limit": 25},
                    headers=headers,
                    timeout=60.0,
                )
            assert data_response.status_code == 200, data_response.text
            features = data_response.json()["data"]["features"]
            assert features, "ESRI query returned no features to identify"

            for feature in features:
                fid = feature.get("id")
                assert fid is not None, f"feature without id: {feature}"
                assert not str(fid).startswith("__idx_"), (
                    f"feature fell back to a synthesized id ({fid}) despite "
                    f"the dataset declaring identity_column={identity_column}"
                )
                assert fid == feature["properties"][identity_column], (
                    f"Feature.id ({fid}) is not the row's "
                    f"{identity_column} value "
                    f"({feature['properties'].get(identity_column)})"
                )
        finally:
            async with timed_step(f"delete dataset {dataset_id}", **target):
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers=headers,
                    timeout=30.0,
                )
