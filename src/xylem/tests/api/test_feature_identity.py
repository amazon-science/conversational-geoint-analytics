"""Tests for feature identity in rows_to_feature_collection.

Feature identity is producer-declared in dimensions.tabular.identity_column
"""

from unittest.mock import MagicMock

import pandas as pd
import pytest

from fangorn.xylem.api.rest.routes.datasets import rows_to_feature_collection


def _meta(identity_column: str | None = None) -> MagicMock:
    """Build dataset metadata with a declared identity column (or none).

    Spatial axis carries no lat/lon columns by default, so features are
    expected to use their ``geometry`` column.
    """
    meta = MagicMock()
    meta.dimensions = MagicMock()
    meta.dimensions.spatial = MagicMock()
    meta.dimensions.spatial.latitude_column = None
    meta.dimensions.spatial.longitude_column = None
    meta.dimensions.tabular = MagicMock()
    meta.dimensions.tabular.identity_column = identity_column
    return meta


@pytest.fixture
def mock_spatial_meta():
    """Spatial dataset metadata with no declared identity column."""
    return _meta(identity_column=None)


class TestDeclaredIdentity:
    """Feature.id comes from the producer-declared identity_column."""

    def test_promotes_declared_string_identity(self):
        """A declared identity column's value becomes Feature.id."""
        meta = _meta(identity_column="id")
        df = pd.DataFrame({
            "id": ["us7000st41", "us6000tjcz"],
            "geometry": [
                '{"type":"Point","coordinates":[-76.3,39.6]}',
                '{"type":"Point","coordinates":[-81.2,41.8]}',
            ],
            "mag": [2.4, 2.0],
        })

        result = rows_to_feature_collection(df, meta, has_geom=True)

        assert result["type"] == "FeatureCollection"
        assert len(result["features"]) == 2
        assert result["features"][0]["id"] == "us7000st41"
        assert result["features"][1]["id"] == "us6000tjcz"

    def test_promotes_declared_objectid_identity(self):
        """ESRI-style OBJECTID declared as identity is promoted to Feature.id."""
        meta = _meta(identity_column="OBJECTID")
        df = pd.DataFrame({
            "OBJECTID": [70540, 70541, 70543],
            "geometry": [
                '{"type":"Point","coordinates":[-91.0,35.2]}',
                '{"type":"Point","coordinates":[-94.4,29.9]}',
                '{"type":"Point","coordinates":[-92.4,44.5]}',
            ],
            "NAME": ["Penrose Airport", "Griffith Ranch", "Frontenac"],
        })

        result = rows_to_feature_collection(df, meta, has_geom=True)

        assert result["features"][0]["id"] == 70540
        assert result["features"][1]["id"] == 70541
        assert result["features"][2]["id"] == 70543

    def test_declared_identity_kept_in_properties(self):
        """The identity value is promoted to Feature.id AND kept in properties."""
        meta = _meta(identity_column="OBJECTID")
        df = pd.DataFrame({
            "OBJECTID": [123],
            "geometry": ['{"type":"Point","coordinates":[0,0]}'],
            "name": ["test"],
        })

        result = rows_to_feature_collection(df, meta, has_geom=True)

        assert result["features"][0]["id"] == 123
        assert result["features"][0]["properties"]["OBJECTID"] == 123


class TestSynthesizedIdentity:
    """Legacy datasets with no declared identity fall back to __idx_N."""

    def test_synthesizes_index_id_when_no_identity_declared(self, mock_spatial_meta):
        """No declared identity_column → deterministic __idx_N."""
        df = pd.DataFrame({
            "geometry": [
                '{"type":"Point","coordinates":[-122.4,37.8]}',
                '{"type":"Point","coordinates":[-73.9,40.7]}',
            ],
            "airport_name": ["SFO", "JFK"],
            "faa_code": ["SFO", "JFK"],
        })

        result = rows_to_feature_collection(df, mock_spatial_meta, has_geom=True)

        assert result["features"][0]["id"] == "__idx_0"
        assert result["features"][1]["id"] == "__idx_1"

    def test_synthesized_id_respects_offset(self, mock_spatial_meta):
        """Offset produces stable IDs across paginated fetches."""
        df = pd.DataFrame({
            "geometry": [
                '{"type":"Point","coordinates":[-122.4,37.8]}',
                '{"type":"Point","coordinates":[-73.9,40.7]}',
            ],
            "name": ["Page 2 Row 1", "Page 2 Row 2"],
        })

        result = rows_to_feature_collection(
            df, mock_spatial_meta, has_geom=True, offset=100
        )

        assert result["features"][0]["id"] == "__idx_100"
        assert result["features"][1]["id"] == "__idx_101"

    def test_null_value_in_declared_identity_falls_back(self):
        """A null value in the declared identity column falls back to __idx_N."""
        meta = _meta(identity_column="id")
        df = pd.DataFrame({
            "id": ["valid-id", None, "another-id"],
            "geometry": [
                '{"type":"Point","coordinates":[1,2]}',
                '{"type":"Point","coordinates":[3,4]}',
                '{"type":"Point","coordinates":[5,6]}',
            ],
        })

        result = rows_to_feature_collection(df, meta, has_geom=True)

        assert result["features"][0]["id"] == "valid-id"
        assert result["features"][1]["id"] == "__idx_1"
        assert result["features"][2]["id"] == "another-id"

    def test_missing_tabular_axis_falls_back(self):
        """A dataset with no tabular axis at all still gets synthesized IDs."""
        meta = MagicMock()
        meta.dimensions = MagicMock()
        meta.dimensions.spatial = MagicMock()
        meta.dimensions.spatial.latitude_column = None
        meta.dimensions.spatial.longitude_column = None
        meta.dimensions.tabular = None

        df = pd.DataFrame({
            "geometry": ['{"type":"Point","coordinates":[0,0]}'],
            "value": [1],
        })

        result = rows_to_feature_collection(df, meta, has_geom=True)

        assert result["features"][0]["id"] == "__idx_0"


class TestFeatureCollectionInvariants:
    """Shape guarantees that hold regardless of identity resolution."""

    def test_every_feature_has_id_field(self, mock_spatial_meta):
        """Regression: no Feature should ever lack a non-empty 'id' key."""
        df = pd.DataFrame({
            "geometry": ['{"type":"Point","coordinates":[0,0]}'] * 5,
            "value": range(5),
        })

        result = rows_to_feature_collection(df, mock_spatial_meta, has_geom=True)

        for i, feature in enumerate(result["features"]):
            assert "id" in feature, f"Feature at index {i} has no 'id' field"
            assert feature["id"] is not None
            assert feature["id"] != ""

    def test_without_geometry_synthesizes_point(self):
        """Features without a geometry column use lat/lon synthesis."""
        meta = _meta(identity_column=None)
        meta.dimensions.spatial.latitude_column = "lat"
        meta.dimensions.spatial.longitude_column = "lon"

        df = pd.DataFrame({
            "lat": [35.0, 40.0],
            "lon": [-91.0, -74.0],
            "name": ["Place A", "Place B"],
        })

        result = rows_to_feature_collection(df, meta, has_geom=False)

        assert result["features"][0]["id"] == "__idx_0"
        assert result["features"][0]["geometry"]["type"] == "Point"
        assert result["features"][0]["geometry"]["coordinates"] == [-91.0, 35.0]

    def test_cedar_airports_shape_regression(self):
        """Regression: the no-bare-'id' airports dataset that triggered the bug.

        The cedar-bb2818e3f49d dataset has GmlID / OBJECTID /
        PERMANENT_IDENTIFIER but no bare ``id``. Under the producer-declared
        model the connector records which of these is the identity — here
        OBJECTID (ESRI's OID field) — and it is promoted verbatim. No column
        sniffing is involved.
        """
        meta = _meta(identity_column="OBJECTID")
        df = pd.DataFrame({
            "GmlID": ["Airport.70540", "Airport.70541"],
            "OBJECTID": [70540, 70541],
            "PERMANENT_IDENTIFIER": [
                "9a58ea9c-a42a-4fca-ba25-8f775216ef92",
                "f4fdb414-dc4a-44d9-93fa-9785a45670d4",
            ],
            "geometry": [
                '{"type":"Point","coordinates":[-91.05,35.19]}',
                '{"type":"Point","coordinates":[-94.35,29.86]}',
            ],
            "NAME": ["Penrose Airport", "Griffith Ranch Airport"],
            "FAA_AIRPORT_CODE": ["AR46", "TE73"],
        })

        result = rows_to_feature_collection(df, meta, has_geom=True)

        assert result["features"][0]["id"] == 70540
        assert result["features"][1]["id"] == 70541
        assert result["features"][0]["properties"]["NAME"] == "Penrose Airport"
        assert result["features"][0]["properties"]["FAA_AIRPORT_CODE"] == "AR46"
