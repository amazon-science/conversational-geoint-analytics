"""
Shared test fixtures for xylem-analytics-mcp-server tests.

This conftest.py provides common test data and fixtures that can be used
across analytics test modules.

Note: Correlation tests have been migrated to roots-geospatial-geoprocessing.
See packages/roots/geospatial/tests/geoprocessing/ for correlation-related tests.
"""

import duckdb
import geopandas as gpd
import pytest

from fangorn.heartwood.duckdb import extension_connect_config


def create_gpd_df_from_features(features):
    """Helper function to create GeoDataFrame from GeoJSON features."""
    gdf = gpd.GeoDataFrame.from_features(features)
    gdf["geometry_wkt"] = gdf["geometry"].to_wkt()
    gdf.drop(columns=["geometry"], inplace=True)
    return gdf


@pytest.fixture
def duckdb_conn():
    """DuckDB connection with spatial extension loaded."""
    conn = duckdb.connect(config=extension_connect_config())
    conn.sql("LOAD spatial;")
    conn.sql("LOAD h3;")

    return conn
