"""Tests for the SaveDataset tool — persist an in-memory DataFrame (#684).

SaveDataset is the ingest counterpart to RunSQLQuery: it decodes a
base64-parquet payload (produced by the SDK's workspace.save) and hands it to
the SAME storage.persist_and_respond machinery, so a notebook-built table lands
in S3 with a real location the training Job can read — killing the /mnt/ thrash.

These exercise the handler against a real DatasetStorage (S3 mocked), so the
base64 → parquet → persist → WorkspaceObject round-trip is covered end to end.
"""

import base64
import io
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from fangorn.roots.core.storage import DatasetStorage

# Config reads env at import time (matches test_train.py).
os.environ.setdefault("ROOTS_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_ANALYTICS_WARDEN_URL", "http://localhost:8010")


def _raise(message, error_code):  # mimic tc.raise_error → raises
    raise RuntimeError(f"{error_code}: {message}")


def _parquet_b64(df: pd.DataFrame) -> str:
    """Serialize a DataFrame the way the SDK's workspace.save does."""
    buffer = io.BytesIO()
    df.to_parquet(buffer, index=False)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


@pytest.fixture(autouse=True)
def _mock_aws_client():
    """Mock the S3 client seam — no test here asserts on the client."""
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    client_cm.__aexit__ = AsyncMock(return_value=False)
    with patch("fangorn.roots.core.storage.parquet.aws_client", return_value=client_cm):
        yield


def _storage():
    """A real DatasetStorage (Parquet backend) with S3 writes mocked out."""
    return DatasetStorage(
        bucket="test-bucket", prefix="xylem", source_name="roots-test"
    )


def _tc(*, storage=None, tool_call_id="cedar-abc123"):
    """Build a mock tool context + a patched tool_scope/read_client_ctx pair."""
    mock_tc = AsyncMock()
    mock_tc.workspace_id = "ws-1"
    mock_tc.storage = storage or _storage()
    mock_tc.raise_error = MagicMock(side_effect=_raise)
    scope = MagicMock()
    scope.return_value.__aenter__ = AsyncMock(return_value=mock_tc)
    scope.return_value.__aexit__ = AsyncMock(return_value=False)
    client_meta = {"tool_call": {"tool_call_id": tool_call_id}} if tool_call_id else {}
    return mock_tc, scope, client_meta


class TestSaveDatasetHappyPath:
    @pytest.mark.asyncio
    async def test_persists_frame_and_returns_dataset_receipt(self):
        """A base64-parquet payload is decoded and persisted; the response
        carries a DATASET-labeled WorkspaceObject with the caller's row count
        and workspace — the handle the agent then trains on."""
        from fangorn.roots.platform.analytics.tools.save_dataset import save_dataset

        df = pd.DataFrame({
            "wind": [10, 20, 30],
            "precip": [1.5, 2.5, 3.5],
            "severity": ["minor", "moderate", "severe"],
        })
        mock_tc, scope, client_meta = _tc()

        with (
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.tool_scope", scope
            ),
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.read_client_ctx",
                return_value=client_meta,
            ),
        ):
            result = await save_dataset(
                MagicMock(),
                data=_parquet_b64(df),
                result_name="Synthetic weather events",
            )

        assert len(result) == 2
        dataset_block = result[1]
        assert dataset_block.annotations.label == "dataset"
        parsed = json.loads(dataset_block.text)
        assert parsed["id"] == "cedar-abc123"
        assert parsed["size"] == 3
        assert parsed["workspace_id"] == "ws-1"
        assert parsed["title"] == "Synthetic weather events"
        # A real persisted dataset carries a non-empty location the Job can read.
        assert parsed["location"]

    @pytest.mark.asyncio
    async def test_default_title_when_name_omitted(self):
        from fangorn.roots.platform.analytics.tools.save_dataset import save_dataset

        mock_tc, scope, client_meta = _tc()
        with (
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.tool_scope", scope
            ),
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.read_client_ctx",
                return_value=client_meta,
            ),
        ):
            result = await save_dataset(
                MagicMock(),
                data=_parquet_b64(pd.DataFrame({"x": [1]})),
                result_name=None,
            )
        parsed = json.loads(result[1].text)
        assert parsed["title"] == "Saved Dataset"


class TestSaveDatasetValidation:
    @pytest.mark.asyncio
    async def test_missing_tool_call_id_fails_fast(self):
        from fangorn.roots.platform.analytics.tools.save_dataset import save_dataset

        mock_tc, scope, client_meta = _tc(tool_call_id=None)
        with (
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.tool_scope", scope
            ),
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.read_client_ctx",
                return_value=client_meta,
            ),
            pytest.raises(RuntimeError, match="tool_call_id"),
        ):
            await save_dataset(MagicMock(), data=_parquet_b64(pd.DataFrame({"x": [1]})))

    @pytest.mark.asyncio
    async def test_invalid_base64_fails_fast(self):
        from fangorn.roots.platform.analytics.tools.save_dataset import save_dataset

        mock_tc, scope, client_meta = _tc()
        with (
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.tool_scope", scope
            ),
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.read_client_ctx",
                return_value=client_meta,
            ),
            pytest.raises(RuntimeError, match="base64"),
        ):
            await save_dataset(MagicMock(), data="not-valid-base64!!!")

    @pytest.mark.asyncio
    async def test_non_parquet_payload_fails_fast(self):
        """Valid base64 that isn't parquet must surface a clear decode error,
        not an opaque crash."""
        from fangorn.roots.platform.analytics.tools.save_dataset import save_dataset

        mock_tc, scope, client_meta = _tc()
        junk = base64.b64encode(b"this is not parquet").decode("ascii")
        with (
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.tool_scope", scope
            ),
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.read_client_ctx",
                return_value=client_meta,
            ),
            pytest.raises(RuntimeError, match="parquet"),
        ):
            await save_dataset(MagicMock(), data=junk)

    @pytest.mark.asyncio
    async def test_reserved_geometry_column_rejected(self):
        """A tabular column literally named 'geometry' collides with the
        storage layer's reserved spatial column (schema_from_dataframe treats
        it as THE geometry column by name) — it would be dropped from the saved
        schema and the dataset mislabeled spatial. Reject with guidance instead
        of silently corrupting a training feature."""
        from fangorn.roots.platform.analytics.tools.save_dataset import save_dataset

        df = pd.DataFrame({"wind": [10, 20], "geometry": ["minor", "severe"]})
        spy_storage = MagicMock()
        spy_storage.persist_and_respond = AsyncMock()
        mock_tc, scope, client_meta = _tc(storage=spy_storage)
        with (
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.tool_scope", scope
            ),
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.read_client_ctx",
                return_value=client_meta,
            ),
            pytest.raises(RuntimeError, match="reserves for"),
        ):
            await save_dataset(MagicMock(), data=_parquet_b64(df), result_name="x")
        # Rejected before any write.
        spy_storage.persist_and_respond.assert_not_called()
        # Both cases are named: a real geometry must not be renamed (it would
        # silently drop the spatial dimension), a namesake column may be.
        message = mock_tc.raise_error.call_args.args[0]
        assert "do not rename it" in message
        assert "geo/spatial verb" in message
        assert "rename it (e.g. 'geom_label')" in message

    @pytest.mark.asyncio
    async def test_oversize_payload_fails_fast(self):
        """A payload over the save cap is rejected with an actionable message —
        workspace.save is for notebook tables, not bulk ingest."""
        from fangorn.roots.platform.analytics.tools import save_dataset as sd

        mock_tc, scope, client_meta = _tc()
        oversize = base64.b64encode(b"x" * (sd._MAX_PARQUET_BYTES + 1)).decode("ascii")
        with (
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.tool_scope", scope
            ),
            patch(
                "fangorn.roots.platform.analytics.tools.save_dataset.read_client_ctx",
                return_value=client_meta,
            ),
            pytest.raises(RuntimeError, match="save limit"),
        ):
            await sd.save_dataset(MagicMock(), data=oversize)


async def _save(payload: str, **kwargs):
    """Run SaveDataset against a real (S3-mocked) storage; return the object."""
    from fangorn.roots.platform.analytics.tools.save_dataset import save_dataset

    mock_tc, scope, client_meta = _tc()
    with (
        patch("fangorn.roots.platform.analytics.tools.save_dataset.tool_scope", scope),
        patch(
            "fangorn.roots.platform.analytics.tools.save_dataset.read_client_ctx",
            return_value=client_meta,
        ),
    ):
        result = await save_dataset(
            MagicMock(), data=payload, result_name="Predictions", **kwargs
        )
    return json.loads(result[1].text), result[0].text


def _predictions() -> pd.DataFrame:
    return pd.DataFrame({
        "mmsi": ["111", "222", "333"],
        "longitude": [115.1, 116.4, 117.9],
        "latitude": [-20.6, -20.2, -19.8],
        "predicted_type": ["Cargo", "Tanker", "Cargo"],
    })


def _geo_parquet_b64(gdf) -> str:
    buffer = io.BytesIO()
    gdf.to_parquet(buffer, index=False)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


class TestSaveDatasetDeclaredCoordinates:
    """A notebook frame becomes mappable only when its coordinates are
    declared — and a bad declaration fails at save time, naming the column."""

    @pytest.mark.asyncio
    async def test_declared_pair_gives_a_spatial_dimension(self):
        parsed, summary = await _save(
            _parquet_b64(_predictions()),
            latitude_column="latitude",
            longitude_column="longitude",
        )

        spatial = parsed["dimensions"]["spatial"]
        assert spatial["geometry_column"] == "geometry"
        assert spatial["crs"] == "EPSG:4326"
        assert spatial["extent"] == pytest.approx([115.1, -20.6, 117.9, -19.8])
        # The coordinate columns and the colour column survive as columns.
        names = {c["name"] for c in parsed["dimensions"]["tabular"]["columns"]}
        assert {"longitude", "latitude", "predicted_type", "mmsi"} <= names
        assert "shown on the map" in summary

    @pytest.mark.asyncio
    async def test_undeclared_frame_stays_tabular(self):
        """Columns named longitude/latitude are NOT read as coordinates."""
        parsed, summary = await _save(_parquet_b64(_predictions()))

        assert parsed["dimensions"].get("spatial") is None
        assert "shown on the map" not in summary

    @pytest.mark.asyncio
    async def test_projected_crs_is_reprojected_to_wgs84(self):
        df = pd.DataFrame({"e": [500000.0], "n": [0.0], "v": [1]})  # UTM 31N
        parsed, _ = await _save(
            _parquet_b64(df),
            latitude_column="n",
            longitude_column="e",
            crs="EPSG:32631",
        )

        minx, miny, _, _ = parsed["dimensions"]["spatial"]["extent"]
        assert minx == pytest.approx(3.0)
        assert miny == pytest.approx(0.0, abs=1e-6)
        assert parsed["dimensions"]["spatial"]["crs"] == "EPSG:4326"

    @pytest.mark.asyncio
    async def test_a_null_coordinate_row_is_kept(self):
        df = _predictions()
        df.loc[1, "latitude"] = None
        parsed, _ = await _save(
            _parquet_b64(df), latitude_column="latitude", longitude_column="longitude"
        )
        assert parsed["size"] == 3
        # The null row has no geometry, so it does not stretch the extent.
        spatial = parsed["dimensions"]["spatial"]
        assert spatial["geometry_column"] == "geometry"
        assert spatial["extent"] == pytest.approx([115.1, -20.6, 117.9, -19.8])

    @pytest.mark.parametrize(
        ("kwargs", "frame_update", "message"),
        [
            (
                {"latitude_column": "lat", "longitude_column": "longitude"},
                None,
                "latitude_column 'lat' is not a column",
            ),
            (
                {"latitude_column": "latitude", "longitude_column": "mmsi"},
                None,
                "longitude_column 'mmsi' has dtype",
            ),
            (
                {"latitude_column": "latitude", "longitude_column": "longitude"},
                {"latitude": [-20.6, 95.0, -19.8]},
                "latitude_column 'latitude' holds values outside -90..90",
            ),
            (
                {"latitude_column": "latitude", "longitude_column": "longitude"},
                {"longitude": [115.1, 216.4, 117.9]},
                "longitude_column 'longitude' holds values outside -180..180",
            ),
            (
                {"latitude_column": "latitude", "longitude_column": "longitude"},
                {"latitude": [float("nan")] * 3},
                "hold no coordinates",
            ),
            ({"latitude_column": "latitude"}, None, "both latitude_column"),
            (
                {"latitude_column": "latitude", "longitude_column": "latitude"},
                None,
                "must name two different columns",
            ),
            ({"crs": "EPSG:32631"}, None, "none were declared"),
            (
                {
                    "latitude_column": "latitude",
                    "longitude_column": "longitude",
                    "crs": "EPSG:nope",
                },
                None,
                "not a recognised coordinate reference system",
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_bad_declaration_fails_at_save_naming_the_problem(
        self, kwargs, frame_update, message
    ):
        df = _predictions()
        for column, values in (frame_update or {}).items():
            df[column] = values
        with pytest.raises(RuntimeError, match=message):
            await _save(_parquet_b64(df), **kwargs)


class TestSaveDatasetGeoDataFrame:
    """A GeoDataFrame keeps its geometry instead of being flattened or
    refused for its reserved 'geometry' column."""

    @pytest.mark.asyncio
    async def test_geometry_and_crs_are_kept(self):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(
            {"name": ["a", "b"]},
            geometry=gpd.points_from_xy([10.0, 11.0], [50.0, 51.0]),
            crs="EPSG:4326",
        )
        parsed, _ = await _save(_geo_parquet_b64(gdf))

        spatial = parsed["dimensions"]["spatial"]
        assert spatial["geometry_column"] == "geometry"
        assert spatial["extent"] == pytest.approx([10.0, 50.0, 11.0, 51.0])

    @pytest.mark.asyncio
    async def test_a_differently_named_geometry_is_kept_and_reprojected(self):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(
            {"name": ["a"]},
            geometry=gpd.GeoSeries.from_xy([500000.0], [0.0]),
            crs="EPSG:32631",
        ).rename_geometry("geom")
        parsed, _ = await _save(_geo_parquet_b64(gdf))

        spatial = parsed["dimensions"]["spatial"]
        assert spatial["geometry_column"] == "geometry"
        assert spatial["crs"] == "EPSG:4326"
        assert spatial["extent"][0] == pytest.approx(3.0)

    @pytest.mark.asyncio
    async def test_coordinates_declared_on_a_geodataframe_are_refused(self):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(
            {"lat": [50.0], "lon": [10.0]},
            geometry=gpd.points_from_xy([10.0], [50.0]),
            crs="EPSG:4326",
        )
        with pytest.raises(RuntimeError, match="already has geometry"):
            await _save(
                _geo_parquet_b64(gdf), latitude_column="lat", longitude_column="lon"
            )

    @pytest.mark.asyncio
    async def test_a_contradicting_crs_is_refused(self):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(
            geometry=gpd.points_from_xy([10.0], [50.0]), crs="EPSG:4326"
        )
        with pytest.raises(RuntimeError, match="contradicts"):
            await _save(_geo_parquet_b64(gdf), crs="EPSG:3857")

    @pytest.mark.asyncio
    async def test_no_crs_and_not_lonlat_is_refused(self):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(geometry=gpd.points_from_xy([500000.0], [4e6]))
        with pytest.raises(RuntimeError, match="has no CRS"):
            await _save(_geo_parquet_b64(gdf))

    @pytest.mark.asyncio
    async def test_a_second_geometry_column_is_refused(self):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(
            {"other": gpd.GeoSeries.from_xy([1.0], [2.0])},
            geometry=gpd.points_from_xy([10.0], [50.0]),
            crs="EPSG:4326",
        )
        with pytest.raises(RuntimeError, match="more than one geometry column"):
            await _save(_geo_parquet_b64(gdf))

    @pytest.mark.asyncio
    async def test_a_plain_column_named_geometry_beside_the_geometry_is_refused(
        self,
    ):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(
            {"geom": gpd.GeoSeries.from_xy([10.0], [50.0]), "geometry": ["label"]},
            geometry="geom",
            crs="EPSG:4326",
        )
        with pytest.raises(RuntimeError, match="non-geometry column named"):
            await _save(_geo_parquet_b64(gdf))

    @pytest.mark.asyncio
    async def test_crs_is_applied_to_a_geodataframe_without_one(self):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(geometry=gpd.points_from_xy([500000.0], [0.0]))
        parsed, _ = await _save(_geo_parquet_b64(gdf), crs="EPSG:32631")

        assert parsed["dimensions"]["spatial"]["extent"][0] == pytest.approx(3.0)

    @pytest.mark.asyncio
    async def test_declared_wgs84_out_of_range_is_refused(self):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(
            geometry=gpd.points_from_xy([10.0], [95.0]), crs="EPSG:4326"
        )
        with pytest.raises(RuntimeError, match="outside ±180/±90"):
            await _save(_geo_parquet_b64(gdf))

    @pytest.mark.asyncio
    async def test_all_null_geometry_without_crs_saves(self):
        import geopandas as gpd

        gdf = gpd.GeoDataFrame({"v": [1]}, geometry=gpd.GeoSeries([None]), crs=None)
        parsed, _ = await _save(_geo_parquet_b64(gdf))
        assert parsed["size"] == 1
