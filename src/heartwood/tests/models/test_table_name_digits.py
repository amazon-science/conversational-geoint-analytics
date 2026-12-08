"""Table names derived from digit-leading titles must be valid SQL identifiers."""

import re

import pytest

from fangorn.heartwood.models.dataset import DatasetMetadata
from fangorn.heartwood.models.workspace_object import _title_to_table_name

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("01-geojson-polygons", "t_01_geojson_polygons"),
        ("2024 Parcels", "t_2024_parcels"),
        ("Buffer Result", "buffer_result"),
        ("", "data"),
    ],
)
def test_snake_name(title, expected):
    assert _title_to_table_name(title) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("01-geojson-polygons", "T01GeojsonPolygons"),
        ("17-raster-tif (vector-fixtures)", "T17RasterTifVectorFixtures"),
        ("Buffer Result", "BufferResult"),
    ],
)
def test_pascal_name(title, expected):
    meta = DatasetMetadata.model_construct(title=title, id="ds-1")
    assert DatasetMetadata.table_name.fget(meta) == expected
    assert _IDENT.match(expected)


def test_snake_and_pascal_normalize_to_same_key():
    """sql_normalization pairs names by lowercasing and dropping _ / -."""
    title = "01-geojson-polygons"
    snake = _title_to_table_name(title)
    pascal = DatasetMetadata.table_name.fget(
        DatasetMetadata.model_construct(title=title, id="ds-1")
    )
    key = lambda s: re.sub(r"[_\-]", "", s).lower()  # noqa: E731
    assert key(snake) == key(pascal)
