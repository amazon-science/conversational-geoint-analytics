"""Integration tests for the Arrow endpoint geometry tagging (#620).

``GET /datasets/{id}/data/arrow`` tags every spatial row with its
normalized geometry kind as ``__geometry_type`` (next to the centroid
``__longitude``/``__latitude`` columns and the ``__geometry_json``
fallback) so the UI binary point path can reject non-point rows instead
of scatter-plotting polygon centroids as fake points.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/xylem/test_dataset_arrow_geometry.py -v
"""

import math
from collections.abc import AsyncGenerator

import httpx
import pyarrow as pa
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

# The UI binary point gate accepts exactly these normalized kinds
# (packages/ui/app/lib/map/arrow-to-binary.ts POINT_TYPES).
POINT_TYPES = {"POINT", "ST_POINT"}

POINT_FEATURES = [
    {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [-122.4, 37.8]},
        "properties": {"id": 1, "name": "sf"},
    },
    {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [2.35, 48.85]},
        "properties": {"id": 2, "name": "paris"},
    },
]

# A unit square around (10.5, 20.5) — its centroid is a valid coordinate
# pair, which is exactly how #620 leaked polygons into the point renderer.
POLYGON_FEATURES = [
    {
        "type": "Feature",
        "geometry": {
            "type": "Polygon",
            "coordinates": [[[10, 20], [11, 20], [11, 21], [10, 21], [10, 20]]],
        },
        "properties": {"id": 1, "name": "square"},
    },
]


async def _create_dataset(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    dataset_id: str,
    data: dict | list,
) -> None:
    response = await client.post(
        f"{xylem_url}/datasets",
        json={
            "dataset_id": dataset_id,
            "source": "integration-test",
            "title": f"Arrow geometry fixture {dataset_id}",
            "data": data,
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 201, (
        f"Fixture dataset create failed: {response.status_code} {response.text}"
    )


async def _fetch_arrow_table(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    dataset_id: str,
) -> tuple[pa.Table, httpx.Response]:
    response = await client.get(
        f"{xylem_url}/datasets/{dataset_id}/data/arrow",
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 200, (
        f"Arrow fetch failed: {response.status_code} {response.text}"
    )
    assert response.headers["content-type"].startswith(
        "application/vnd.apache.arrow.stream"
    )
    with pa.ipc.open_stream(response.content) as reader:
        table = reader.read_all()
    return table, response


def _dataset_fixture(features: list[dict], slug: str):
    """Build a create/teardown fixture for a GeoJSON dataset."""

    @pytest.fixture
    async def _fixture(
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> AsyncGenerator[str, None]:
        dataset_id = f"test-arrow-{slug}-{unique_id}"
        await _create_dataset(
            authenticated_client,
            xylem_url,
            workspace_id,
            dataset_id,
            {"type": "FeatureCollection", "features": features},
        )
        yield dataset_id
        await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

    return _fixture


point_dataset_id = _dataset_fixture(POINT_FEATURES, "points")
polygon_dataset_id = _dataset_fixture(POLYGON_FEATURES, "polygon")


@pytest.mark.usefixtures("require_xylem")
class TestArrowGeometryTyping:
    """Spatial Arrow responses carry per-row geometry kind and coordinates."""

    async def test_point_dataset_rows_are_tagged_point(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        point_dataset_id: str,
    ) -> None:
        """Point rows carry __geometry_type=POINT plus valid centroids.

        This is the contract the UI binary path admits: every row typed as
        a point kind with finite, in-range coordinates.
        """
        table, response = await _fetch_arrow_table(
            authenticated_client, xylem_url, workspace_id, point_dataset_id
        )
        assert response.headers["x-arrow-row-count"] == str(len(POINT_FEATURES))
        assert table.num_rows == len(POINT_FEATURES)

        for column in (
            "__geometry_type",
            "__longitude",
            "__latitude",
            "__geometry_json",
        ):
            assert column in table.column_names, (
                f"Spatial Arrow response missing {column}: {table.column_names}"
            )

        geometry_types = table.column("__geometry_type").to_pylist()
        assert all(
            isinstance(g, str) and g.upper() in POINT_TYPES for g in geometry_types
        ), f"Point rows must be tagged as a point kind, got {geometry_types}"

        # Centroid of a point is the point — coordinates must round-trip.
        rows = {
            name: (lon, lat)
            for name, lon, lat in zip(
                table.column("name").to_pylist(),
                table.column("__longitude").to_pylist(),
                table.column("__latitude").to_pylist(),
                strict=True,
            )
        }
        assert rows["sf"] == pytest.approx((-122.4, 37.8))
        assert rows["paris"] == pytest.approx((2.35, 48.85))

    async def test_polygon_dataset_rows_are_not_tagged_point(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        polygon_dataset_id: str,
    ) -> None:
        """Polygon rows are tagged with a non-point kind despite centroids.

        Regression for #620: polygons get valid centroid coordinates, so
        without __geometry_type the UI rendered them as scatter points.
        The tag is what lets arrowToBinaryPoints() reject the batch.
        """
        table, _ = await _fetch_arrow_table(
            authenticated_client, xylem_url, workspace_id, polygon_dataset_id
        )
        assert table.num_rows == len(POLYGON_FEATURES)
        assert "__geometry_type" in table.column_names

        geometry_types = table.column("__geometry_type").to_pylist()
        assert all(isinstance(g, str) and g for g in geometry_types), (
            f"Every spatial row must carry a geometry kind: {geometry_types}"
        )
        assert all(g.upper() not in POINT_TYPES for g in geometry_types), (
            f"Polygon rows tagged as point kind would re-open #620: {geometry_types}"
        )
        assert all("POLYGON" in g.upper() for g in geometry_types), (
            f"Expected a polygon kind, got {geometry_types}"
        )

        # The centroid columns are still present (valid coordinates — the
        # exact trap #620 fell into) and the GeoJSON fallback is intact, so
        # the UI can still render the polygons through the GeoJSON path.
        longitude = table.column("__longitude").to_pylist()[0]
        latitude = table.column("__latitude").to_pylist()[0]
        assert math.isfinite(longitude) and math.isfinite(latitude)
        assert longitude == pytest.approx(10.5)
        assert latitude == pytest.approx(20.5)
        geometry_json = table.column("__geometry_json").to_pylist()[0]
        assert '"Polygon"' in geometry_json, (
            f"__geometry_json fallback must carry the real geometry: "
            f"{geometry_json[:200]}"
        )

    async def test_tabular_dataset_has_no_geometry_columns(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
    ) -> None:
        """Non-spatial datasets stream plain columns without synthetic tags."""
        dataset_id = f"test-arrow-tabular-{unique_id}"
        await _create_dataset(
            authenticated_client,
            xylem_url,
            workspace_id,
            dataset_id,
            sample_tabular_data,
        )
        try:
            table, _ = await _fetch_arrow_table(
                authenticated_client, xylem_url, workspace_id, dataset_id
            )
            assert table.num_rows == len(sample_tabular_data)
            synthetic = {
                "__geometry_type",
                "__longitude",
                "__latitude",
                "__geometry_json",
            } & set(table.column_names)
            assert not synthetic, (
                f"Non-spatial dataset must not grow geometry columns: {synthetic}"
            )
            assert set(table.column("name").to_pylist()) == {
                row["name"] for row in sample_tabular_data
            }
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
