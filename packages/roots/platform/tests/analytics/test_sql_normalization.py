"""Tests for SQL table reference normalization in RunSQLQuery."""

import os

os.environ.setdefault("ROOTS_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_ANALYTICS_WARDEN_URL", "http://localhost:8010")

from fangorn.roots.platform.analytics.models import DatasetInfo
from fangorn.roots.platform.analytics.services.sql_normalization import (
    normalize_sql_table_references,
)


def _make_datasets(*table_names: str) -> list[DatasetInfo]:
    return [
        DatasetInfo(
            id=f"ds-{i}",
            table_name=name,
            location=f"s3://bucket/{name}/data.parquet",
            table_format=None,
        )
        for i, name in enumerate(table_names)
    ]


class TestNormalizeSqlTableReferences:
    def test_exact_match_unchanged(self):
        """SQL with correct case passes through unchanged."""
        datasets = _make_datasets("CurrentCitiBikeStationStatus")
        sql = "SELECT * FROM CurrentCitiBikeStationStatus WHERE bikes = 0"
        result = normalize_sql_table_references(sql, datasets)
        assert result == sql

    def test_fixes_snake_case_to_pascal(self):
        """snake_case reference is normalized to the registered PascalCase name."""
        datasets = _make_datasets("CurrentCitiBikeStationStatus")
        sql = "SELECT * FROM current_citibike_station_status WHERE bikes = 0"
        result = normalize_sql_table_references(sql, datasets)
        assert "FROM CurrentCitiBikeStationStatus" in result

    def test_fixes_lowercase_to_pascal(self):
        """All-lowercase reference is normalized."""
        datasets = _make_datasets("FireData2024")
        sql = "SELECT COUNT(*) FROM firedata2024 WHERE severity > 3"
        result = normalize_sql_table_references(sql, datasets)
        assert "FROM FireData2024" in result

    def test_fixes_join_references(self):
        """JOIN table references are also normalized."""
        datasets = _make_datasets("TableA", "TableB")
        sql = "SELECT * FROM tablea a JOIN tableb b ON a.id = b.id"
        result = normalize_sql_table_references(sql, datasets)
        assert "FROM TableA" in result
        assert "JOIN TableB" in result

    def test_unknown_tables_unchanged(self):
        """Table names that don't match any dataset are left alone."""
        datasets = _make_datasets("MyData")
        sql = "SELECT * FROM unknown_table WHERE x > 0"
        result = normalize_sql_table_references(sql, datasets)
        assert result == sql

    def test_multiple_datasets(self):
        """Works with multiple registered datasets."""
        datasets = _make_datasets("StationStatus", "WeatherForecast")
        sql = "SELECT a.*, b.temp FROM stationstatus a JOIN weatherforecast b ON a.id = b.station_id"
        result = normalize_sql_table_references(sql, datasets)
        assert "FROM StationStatus" in result
        assert "JOIN WeatherForecast" in result

    def test_preserves_sql_structure(self):
        """Only table names are changed, not SQL keywords or other identifiers."""
        datasets = _make_datasets("Events")
        sql = "SELECT event_id, event_type FROM events WHERE event_type = 'fire' ORDER BY event_id"
        result = normalize_sql_table_references(sql, datasets)
        assert "FROM Events" in result
        assert "event_id" in result
        assert "event_type" in result

    def test_subquery_tables_normalized(self):
        """Table references in subqueries are also normalized."""
        datasets = _make_datasets("BikeStations")
        sql = (
            "SELECT COUNT(*) as total, "
            "(SELECT COUNT(*) FROM bikestations WHERE available = 0) as empty "
            "FROM bikestations"
        )
        result = normalize_sql_table_references(sql, datasets)
        assert result.count("BikeStations") == 2
        assert "bikestations" not in result

    def test_empty_datasets_no_change(self):
        """With no datasets registered, SQL passes through unchanged."""
        sql = "SELECT * FROM some_table"
        result = normalize_sql_table_references(sql, [])
        assert result == sql
