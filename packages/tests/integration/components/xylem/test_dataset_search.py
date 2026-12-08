"""Integration tests for dataset search and registration endpoints.

Tests the GET /datasets/search and POST /datasets/register endpoints
against real Xylem service.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_dataset_search.py -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


@pytest.mark.usefixtures("require_xylem")
class TestDatasetSearch:
    """Tests for dataset search endpoint."""

    async def test_search_returns_200(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Search endpoint returns 200 with paginated response."""
        response = await authenticated_client.get(
            f"{xylem_url}/datasets/search",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert "has_more" in data

    async def test_search_with_query(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
    ) -> None:
        """Search with query term finds matching datasets."""
        dataset_id = f"search-test-{unique_id}"

        # Create a dataset with a specific title
        create_resp = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "title": f"Searchable Population Data {unique_id}",
                "description": "Population baseline for testing search",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_resp.status_code == 201, f"Create failed: {create_resp.text}"

        try:
            # Search for the dataset
            response = await authenticated_client.get(
                f"{xylem_url}/datasets/search",
                params={"query": "population baseline"},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert response.status_code == 200
            data = response.json()
            assert "items" in data

            # Should find our dataset
            found_ids = [item["dataset"]["id"] for item in data["items"]]
            assert dataset_id in found_ids

            # Results should have relevance scores
            for item in data["items"]:
                assert "relevance_score" in item
                assert 0.0 <= item["relevance_score"] <= 1.0
        finally:
            # Cleanup
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    @pytest.mark.parametrize(
        ("title", "query"),
        [("quarterly report.pdf", "report"), ("IR-2026-0417.pdf", "0417")],
    )
    async def test_an_upload_is_found_by_a_word_of_its_file_name(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        isolated_workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        title: str,
        query: str,
    ) -> None:
        """PostgreSQL alone reads "report.pdf" and "IR-2026-0417.pdf" as single
        tokens; the deployed search splits them, so each word finds the file."""
        headers = {"X-Fangorn-Workspace": isolated_workspace_id}
        dataset_id = f"filename-{unique_id}"
        created = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "title": title,
                "data": sample_tabular_data,
            },
            headers=headers,
        )
        assert created.status_code == 201, created.text

        response = await authenticated_client.get(
            f"{xylem_url}/datasets/search",
            params={"query": query},
            headers=headers,
        )

        assert response.status_code == 200, response.text
        assert dataset_id in [
            item["dataset"]["id"] for item in response.json()["items"]
        ]

    async def test_search_with_structure_filter(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Search with structure filter returns only matching structure."""
        response = await authenticated_client.get(
            f"{xylem_url}/datasets/search",
            params={"structure": "structured"},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200
        data = response.json()

        for item in data["items"]:
            assert item["dataset"]["structure"] == "structured"

    async def test_search_pagination(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Search respects limit parameter."""
        response = await authenticated_client.get(
            f"{xylem_url}/datasets/search",
            params={"limit": 1},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) <= 1


@pytest.mark.usefixtures("require_xylem")
class TestRegisterExternalDataset:
    """Tests for POST /datasets/register (external S3 location)."""

    async def test_register_external_dataset(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        xylem_s3_bucket: str,
        xylem_s3_prefix: str,
    ) -> None:
        """Register an external S3 location as a dataset."""
        dataset_id = f"register-test-{unique_id}"
        location = f"s3://{xylem_s3_bucket}/{xylem_s3_prefix}/{workspace_id}/integration-test/{unique_id}/**/*.parquet"

        response = await authenticated_client.post(
            f"{xylem_url}/datasets/register",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "type": "TABULAR",
                "title": f"Registered Dataset {unique_id}",
                "description": "External S3 dataset for testing",
                "location": location,
                "table_format": "parquet",
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["id"] == dataset_id
        assert data["status"] == "complete"
        assert data["location"] == location

        try:
            # Verify via GET metadata
            meta_resp = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert meta_resp.status_code == 200
            meta = meta_resp.json()
            assert meta["location"] == location
            assert meta["source"] == "integration-test"
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_register_external_dataset_searchable(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        xylem_s3_bucket: str,
        xylem_s3_prefix: str,
    ) -> None:
        """Registered external dataset is discoverable via search."""
        dataset_id = f"searchable-ext-{unique_id}"

        response = await authenticated_client.post(
            f"{xylem_url}/datasets/register",
            json={
                "dataset_id": dataset_id,
                "source": "test-ingest",
                "type": "SPATIAL",
                "title": f"AIS Vessel Positions {unique_id}",
                "description": "Hive-partitioned AIS data from streaming ingest",
                "location": f"s3://{xylem_s3_bucket}/{xylem_s3_prefix}/{workspace_id}/test-ingest/ais/{unique_id}/**/*.parquet",
                "table_format": "parquet",
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 201

        try:
            # Search for the registered dataset
            search_resp = await authenticated_client.get(
                f"{xylem_url}/datasets/search",
                params={"query": "vessel positions"},
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert search_resp.status_code == 200
            found_ids = [item["dataset"]["id"] for item in search_resp.json()["items"]]
            assert dataset_id in found_ids
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_register_upserts_on_conflict(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        xylem_s3_bucket: str,
        xylem_s3_prefix: str,
    ) -> None:
        """Re-registering an existing dataset updates its metadata."""
        dataset_id = f"upsert-test-{unique_id}"
        headers = {"X-Fangorn-Workspace": workspace_id}
        loc_v1 = (
            f"s3://{xylem_s3_bucket}/{xylem_s3_prefix}/{workspace_id}/test/v1.parquet"
        )
        loc_v2 = (
            f"s3://{xylem_s3_bucket}/{xylem_s3_prefix}/{workspace_id}/test/v2.parquet"
        )

        # First registration
        resp1 = await authenticated_client.post(
            f"{xylem_url}/datasets/register",
            json={
                "dataset_id": dataset_id,
                "source": "test",
                "type": "TABULAR",
                "title": "Original Title",
                "location": loc_v1,
                "table_format": "parquet",
            },
            headers=headers,
        )
        assert resp1.status_code == 201

        try:
            # Re-register with updated location
            resp2 = await authenticated_client.post(
                f"{xylem_url}/datasets/register",
                json={
                    "dataset_id": dataset_id,
                    "source": "test",
                    "type": "TABULAR",
                    "title": "Updated Title",
                    "location": loc_v2,
                    "table_format": "parquet",
                },
                headers=headers,
            )
            assert resp2.status_code == 201

            # Verify updated metadata
            meta = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )
            assert meta.status_code == 200
            assert meta.json()["location"] == loc_v2
            assert meta.json()["title"] == "Updated Title"
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )
