"""Integration tests for Xylem dataset operations.

Tests dataset CRUD operations against real Xylem service with PostgreSQL
and S3 storage backends.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_datasets.py -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


@pytest.mark.usefixtures("require_xylem")
class TestDatasetCreate:
    """Tests for dataset creation via REST API."""

    async def test_create_tabular_dataset(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
    ) -> None:
        """Create a tabular dataset via REST API."""
        dataset_id = f"test-tabular-{unique_id}"

        response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "title": "Test Tabular Dataset",
                "description": "Integration test dataset",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 201, (
            f"Expected 201 Created, got {response.status_code}: {response.text}"
        )

        # The created dataset must carry the id we asked for. The old
        # `== dataset_id or "id" in created` was a tautology — the second
        # clause is always true once the response is a dict with an id.
        created = response.json()
        assert created["id"] == dataset_id, f"Created id mismatch: {created}"

        try:
            # Round-trip: read the data back and verify the rows actually
            # persisted, not just that an id came back. A create that drops
            # or corrupts rows should fail here.
            data_response = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}/data",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert data_response.status_code == 200, (
                f"Data read-back failed: {data_response.text}"
            )
            rows = data_response.json()["data"]
            assert len(rows) == len(sample_tabular_data), (
                f"Expected {len(sample_tabular_data)} rows, got {len(rows)}"
            )
            # Names round-trip intact (order-independent).
            assert {r["name"] for r in rows} == {
                r["name"] for r in sample_tabular_data
            }, f"Row values did not round-trip: {rows}"
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_create_geojson_dataset(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        sample_geojson: dict,
    ) -> None:
        """Create a GeoJSON dataset via REST API."""
        dataset_id = f"test-geojson-{unique_id}"

        response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "title": "Test GeoJSON Dataset",
                "data": sample_geojson,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 201, (
            f"Expected 201 Created, got {response.status_code}: {response.text}"
        )

        # Cleanup
        await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

    async def test_create_dataset_without_auth_fails(
        self,
        http_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Creating dataset without authentication fails."""
        response = await http_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": f"test-noauth-{unique_id}",
                "source": "integration-test",
                "data": [{"id": 1}],
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code in [401, 403]

    async def test_create_duplicate_dataset_upserts(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Creating a dataset with existing ID performs upsert (updates data)."""
        dataset_id = f"test-upsert-{unique_id}"
        headers = {"X-Fangorn-Workspace": workspace_id}

        # Create first dataset
        response1 = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "title": "Original Title",
                "data": [{"id": 1, "value": "original"}],
            },
            headers=headers,
        )
        assert response1.status_code == 201

        try:
            # Upsert with same ID updates the dataset
            response2 = await authenticated_client.post(
                f"{xylem_url}/datasets",
                json={
                    "dataset_id": dataset_id,
                    "source": "integration-test",
                    "title": "Updated Title",
                    "data": [{"id": 2, "value": "updated"}],
                },
                headers=headers,
            )
            # Xylem uses upsert semantics - duplicate ID updates existing dataset
            assert response2.status_code == 201

            # Verify the dataset was updated
            get_response = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )
            assert get_response.status_code == 200
            meta = get_response.json()
            assert meta["title"] == "Updated Title"
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )


@pytest.mark.usefixtures("require_xylem")
class TestDatasetRead:
    """Tests for dataset retrieval via REST API."""

    async def test_list_datasets(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """List datasets in workspace includes created datasets."""
        dataset_id = f"test-list-{unique_id}"
        headers = {"X-Fangorn-Workspace": workspace_id}

        # Create a dataset first
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "data": [{"id": 1}],
            },
            headers=headers,
        )
        assert create_response.status_code == 201

        try:
            # List datasets
            response = await authenticated_client.get(
                f"{xylem_url}/datasets",
                headers=headers,
            )

            assert response.status_code == 200
            data = response.json()

            # GET /datasets is a PaginatedResponse; rows live under items
            datasets = data["items"]
            assert isinstance(datasets, list)

            # Verify our created dataset appears in the list
            dataset_ids = [d.get("id") for d in datasets]
            assert dataset_id in dataset_ids, (
                f"Created dataset {dataset_id} not found in list: {dataset_ids}"
            )
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )

    async def test_get_dataset_metadata(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
    ) -> None:
        """Get metadata for a specific dataset."""
        dataset_id = f"test-meta-{unique_id}"
        headers = {"X-Fangorn-Workspace": workspace_id}

        # Create dataset first
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "title": "Metadata Test",
                "data": sample_tabular_data,
            },
            headers=headers,
        )

        assert create_response.status_code == 201, (
            f"Dataset creation failed: {create_response.text}"
        )

        try:
            # Get metadata
            response = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )

            assert response.status_code == 200
            meta = response.json()
            assert meta["id"] == dataset_id
            assert "source" in meta
            assert "location" in meta or "created_at" in meta
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )


@pytest.mark.usefixtures("require_xylem")
class TestDatasetDelete:
    """Tests for dataset deletion via REST API."""

    async def test_delete_dataset(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Delete a dataset."""
        dataset_id = f"test-delete-{unique_id}"

        # Create dataset — must succeed (201), else the delete below would hit a
        # nonexistent dataset and the old permissive ``in [200, 204, 404]`` would
        # green a delete that never actually removed anything.
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "data": [{"id": 1}],
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code == 201, (
            f"Setup create failed ({create_response.status_code}): "
            f"{create_response.text}"
        )

        # Delete must report success (200 with status=deleted) — a 404 here would
        # mean the delete found nothing to remove, which is a real bug given we
        # just created it (delete_dataset returns 404 only when datastore.delete
        # reports nothing deleted; see api/rest/routes/datasets.py).
        response = await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200, (
            f"Delete of an existing dataset did not succeed: "
            f"{response.status_code} {response.text}"
        )
        assert response.json()["status"] == "deleted"

        # Verify the dataset is actually gone.
        get_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert get_response.status_code == 404

    async def test_delete_nonexistent_dataset(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Deleting nonexistent dataset returns 404."""
        response = await authenticated_client.delete(
            f"{xylem_url}/datasets/nonexistent-{unique_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 404
