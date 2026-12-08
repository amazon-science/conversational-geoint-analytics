"""Tests for WorkspaceObject schema extraction features."""

import json

import pandas as pd
import pytest

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import Dimensions, TabularInfo, WorkspaceObject


@pytest.fixture
def sample_dataframe():
    """Provide a pandas DataFrame for schema extraction."""
    return pd.DataFrame({
        "name": ["Seattle", "Portland"],
        "population": [750000, 650000],
        "area_km2": [217.0, 376.5],
    })


@pytest.fixture
def sample_geodataframe(sample_dataframe):
    """Provide a GeoDataFrame-like DataFrame with geometry column."""
    import geopandas as gpd
    from shapely.geometry import Point

    gdf = gpd.GeoDataFrame(
        sample_dataframe,
        geometry=[Point(-122.3, 47.6), Point(-122.7, 45.5)],
        crs="EPSG:4326",
    )
    return gdf


class TestWorkspaceObjectColumns:
    def test_no_dimensions_means_no_schema(self):
        output = WorkspaceObject(
            id="tc-1",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/test.parquet",
            title="Test",
            description="Test dataset",
            size=10,
        )
        assert output.dimensions is None

    def test_columns_live_on_tabular_dimension(self):
        columns = [
            {"name": "city", "type": "object"},
            {"name": "pop", "type": "int64"},
        ]
        output = WorkspaceObject(
            id="tc-1",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/test.parquet",
            title="Test",
            description="Test dataset",
            size=10,
            dimensions=Dimensions(
                tabular=TabularInfo(columns=columns, identity_column="city")
            ),
        )
        assert output.dimensions.tabular.columns == columns

    def test_top_level_columns_kwarg_is_rejected_silently(self):
        """The top-level field is gone — a stray kwarg must not resurface it.

        Guards against a writer still passing ``columns=`` and believing
        it persisted schema. Pydantic's default extra=ignore drops it.
        """
        output = WorkspaceObject(
            id="tc-1",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/test.parquet",
            title="Test",
            description="Test dataset",
            size=10,
            columns=[{"name": "city", "type": "object"}],
        )
        assert not hasattr(output, "columns")
        assert "columns" not in output.model_dump()

    def test_tabular_serialized_in_mcp_response(self):
        columns = [{"name": "city", "type": "object"}]
        output = WorkspaceObject(
            id="tc-1",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/test.parquet",
            title="Test",
            description="Test dataset",
            size=10,
            dimensions=Dimensions(
                tabular=TabularInfo(columns=columns, identity_column="city")
            ),
        )
        response = output.to_mcp_response("Summary")
        parsed = json.loads(response[1].text)
        assert parsed["dimensions"]["tabular"]["columns"] == columns
        assert "columns" not in parsed


class TestSchemaFromDataframe:
    def test_basic_dataframe(self, sample_dataframe):
        columns, geom_col = WorkspaceObject.schema_from_dataframe(sample_dataframe)
        assert len(columns) == 3
        assert columns[0]["name"] == "name"
        assert columns[1]["name"] == "population"
        assert columns[2]["name"] == "area_km2"
        assert geom_col is None

    def test_geodataframe_excludes_geometry(self, sample_geodataframe):
        columns, geom_col = WorkspaceObject.schema_from_dataframe(sample_geodataframe)
        # geometry column should be excluded from columns list
        col_names = [c["name"] for c in columns]
        assert "geometry" not in col_names
        assert "name" in col_names
        assert "population" in col_names
        assert geom_col == "geometry"

    def test_empty_dataframe(self):
        df = pd.DataFrame()
        columns, geom_col = WorkspaceObject.schema_from_dataframe(df)
        assert columns == []
        assert geom_col is None

    def test_type_strings(self, sample_dataframe):
        columns, _ = WorkspaceObject.schema_from_dataframe(sample_dataframe)
        type_map = {c["name"]: c["type"] for c in columns}
        assert type_map["population"] == "int64"
        assert type_map["area_km2"] == "float64"
