"""Roots contracts: what every Roots domain package builds on.

Roots servers live in one package per domain under ``packages/roots/<domain>/``
(``fangorn.roots.<domain>.<server>``). This package holds only what two or more domains
share — the storage layer and the modules it is built on, the dataset and
workspace location helpers, the S3 URI helpers and the JSON Schema field mapper —
and imports no domain package. See
``docs/adrs/2026/q4/roots-domain-packages.md``.
"""

from fangorn.roots.core.arrow import (
    classify_external_error,
    describe_external_error,
    geojson_features_to_arrow,
    merge_bounds,
    reconcile_schema,
    sanitize_null_columns,
    stream_pages_to_storage,
)
from fangorn.roots.core.geometry import (
    WEB_MERCATOR,
    WGS84,
    bbox_to_wkt,
    bounds_to_polygon,
    buffer_meters,
    geometry_bounds,
    point_radius_to_wkt,
    resolve_feature_id,
    run_cpu_bound,
    safe_geoseries_from_wkt,
    transform_crs,
    transform_crs_batch_async,
    validate_coordinates,
)
from fangorn.roots.core.paging import (
    PagingStats,
    ResponseTooLargeError,
    count_vertices,
    fetch_page_capped,
    next_page_size,
    read_capped,
)
from fangorn.roots.core.s3 import parse_s3_uri
from fangorn.roots.core.storage import (
    BaseStorage,
    DatasetStorage,
    DocumentStorage,
    IcebergStorage,
    StorageFactory,
)
from fangorn.roots.core.truncation import CAP_TRUNCATION_NOTICE, cap_notice

__all__ = [
    "BaseStorage",
    "bbox_to_wkt",
    "bounds_to_polygon",
    "buffer_meters",
    "cap_notice",
    "CAP_TRUNCATION_NOTICE",
    "classify_external_error",
    "count_vertices",
    "DatasetStorage",
    "describe_external_error",
    "DocumentStorage",
    "fetch_page_capped",
    "geojson_features_to_arrow",
    "geometry_bounds",
    "IcebergStorage",
    "merge_bounds",
    "next_page_size",
    "PagingStats",
    "parse_s3_uri",
    "point_radius_to_wkt",
    "read_capped",
    "reconcile_schema",
    "resolve_feature_id",
    "ResponseTooLargeError",
    "run_cpu_bound",
    "safe_geoseries_from_wkt",
    "sanitize_null_columns",
    "StorageFactory",
    "stream_pages_to_storage",
    "transform_crs",
    "transform_crs_batch_async",
    "validate_coordinates",
    "WEB_MERCATOR",
    "WGS84",
]
