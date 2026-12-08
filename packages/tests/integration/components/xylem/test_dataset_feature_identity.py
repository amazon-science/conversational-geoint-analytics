"""``GET /datasets/{id}/data`` gives every spatial feature a stable id.

The map UI's hover/selection contract requires ``Feature.id`` on every
feature. Datasets with a declared ``dimensions.tabular.identity_column``
use the row's value; datasets without one get deterministic offset-based
synthetic ids, stable across paginated fetches of the same snapshot.
"""

from collections.abc import AsyncGenerator

import httpx
import pytest

pytestmark = [pytest.mark.component]

FEATURES = [
    {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [-122.4 + i * 0.01, 37.8]},
        "properties": {"name": f"site-{i}", "value": i},
    }
    for i in range(6)
]


@pytest.fixture
async def feature_dataset_id(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
) -> AsyncGenerator[str, None]:
    dataset_id = f"test-feature-identity-{unique_id}"
    response = await authenticated_client.post(
        f"{xylem_url}/datasets",
        json={
            "dataset_id": dataset_id,
            "source": "integration-test",
            "title": "Feature identity fixture",
            "data": {"type": "FeatureCollection", "features": FEATURES},
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 201, (
        f"Fixture dataset create failed: {response.status_code} {response.text}"
    )
    yield dataset_id
    await authenticated_client.delete(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


@pytest.mark.usefixtures("require_xylem")
class TestFeatureIdentity:
    async def _fetch_features(
        self,
        client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        dataset_id: str,
        **params: int,
    ) -> list[dict]:
        response = await client.get(
            f"{xylem_url}/datasets/{dataset_id}/data",
            params=params,
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["type"] == "FeatureCollection"
        return data["features"]

    async def test_every_feature_has_an_id(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        feature_dataset_id: str,
    ) -> None:
        features = await self._fetch_features(
            authenticated_client, xylem_url, workspace_id, feature_dataset_id
        )
        assert len(features) == len(FEATURES)
        ids = [f.get("id") for f in features]
        assert all(fid is not None for fid in ids), f"features missing ids: {ids}"
        assert len(set(ids)) == len(ids), f"feature ids not unique: {ids}"

    async def test_ids_are_stable_across_paginated_fetches(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        feature_dataset_id: str,
    ) -> None:
        """Page 2 of a snapshot names the same rows as a full fetch."""
        full = await self._fetch_features(
            authenticated_client, xylem_url, workspace_id, feature_dataset_id
        )
        page = await self._fetch_features(
            authenticated_client,
            xylem_url,
            workspace_id,
            feature_dataset_id,
            limit=2,
            offset=2,
        )
        assert [f["id"] for f in page] == [f["id"] for f in full[2:4]]
