"""Dataset CRUD endpoints for workspace-based data management.

Workspace is derived from the authenticated request context, not from URL path.
This ensures workspace isolation is enforced at the authentication layer.

Registering, creating, deleting, expiring or editing a dataset is a person's
change and needs ``write``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fangorn.heartwood.duckdb import AsyncDuckDBPool
    from fangorn.heartwood.models.dataset import DatasetMetadata

import pandas as pd
import pyarrow as pa
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from fangorn.heartwood.duckdb import DuckDBResultTypes
from fangorn.heartwood.enums import (
    DatasetStatus,
    DataStructure,
    FillPattern,
    TableFormat,
)
from fangorn.heartwood.exceptions import ScopedStorageUnavailableError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import DatasetStatusUpdate, PaginatedResponse
from fangorn.heartwood.models.annotation import (
    Annotation,
    AnnotationNamespace,
    AnnotationPatch,
)
from fangorn.heartwood.models.dimensions import (
    Dimensions,
    SpatialInfo,
    TemporalInfo,
)
from fangorn.warden.client.fastapi import require_scope
from fangorn.xylem.api.rest.tabular import registration_dimensions
from fangorn.xylem.utils.pagination import (
    decode_cursor,
    decode_keyset_cursor,
    encode_cursor,
    encode_keyset_cursor,
)
from fangorn.xylem.utils.serialization import sanitize_row_dict, to_json_serializable

from ..dataset_grants import (
    require_dataset_grant,
    require_workspace_location,
    require_workspace_read_expr,
)
from ..dependencies import (
    DatastoreDep,
    DownloadServiceDep,
    DuckDBPoolDep,
    RequestContextDep,
    WardenClientDep,
)
from ..download import DownloadUrlResponse, build_download_url
from ..storage_errors import storage_unavailable


def reject_blob_content(object_id: str, meta: Any) -> None:
    """Raise 415 if the object is an opaque BLOB, else return.

    BLOBs are binary (imagery, archives) with no text content and no in-app
    viewer — they are feedstock for a processor tool, not human-readable.
    Refusing with 415 beats the alternatives: a 500 from ``get_document_content``
    doing ``raw.decode("utf-8")`` on a GeoTIFF, or a misleading empty 404.

    Shared by the dataset and object content routes so the 415 contract cannot
    drift between them; both are exercised by the same wording assertions.

    The detail names the ``/download`` route as well as the S3 location. The
    location alone is unactionable for a browser client — it has no credentials
    for the bucket — which is what made a catalogued BLOB undownloadable from
    the UI even though the bytes were right there.
    """
    if meta.structure != DataStructure.BLOB:
        return
    raise HTTPException(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        detail=(
            f"Object {object_id} is binary "
            f"({getattr(meta, 'mime_type', None) or 'unknown type'}) and cannot "
            "be served as content. It requires a processor tool to read, or "
            f"GET /datasets/{object_id}/download for a direct download; the "
            f"raw bytes are at {meta.location or 'its S3 location'}."
        ),
    )


router = APIRouter()


class DatasetCreateRequest(BaseModel):
    """Request model for creating a dataset."""

    dataset_id: str = Field(..., description="Unique identifier for the dataset")
    source: str = Field(..., description="Source identifier (e.g., tool name, API)")
    data: Any = Field(
        ..., description="Dataset data (DataFrame, GeoDataFrame, dict, etc.)"
    )
    title: str | None = Field(None, description="Human-readable title")
    description: str | None = Field(None, description="Dataset description")
    dimensions: Dimensions | None = Field(
        None,
        description=(
            "Dimensional capabilities. Rows whose coordinates are plain numeric "
            "columns are only mappable if this declares them: set "
            "spatial.latitude_column / spatial.longitude_column (and spatial.crs "
            "if not WGS 84). Nothing in the rows themselves can say which columns "
            "hold coordinates."
        ),
    )


class ProvenanceResponse(BaseModel):
    """Object provenance — creation context and lineage."""

    source: str | None = None
    parent_ids: list[str] = []
    transformation: str | None = None
    created_at: str | None = None
    query_timestamp: str | None = None


class DatasetRegisterRequest(BaseModel):
    """Request model for registering an external dataset by S3 location.

    Accepts the same shape as WorkspaceObject so external pipelines
    (Flink, Spark, registration scripts) can describe datasets with the
    same richness that roots servers produce: typed dimensions, column
    schemas, and annotations.

    Flat ``latitude_column`` / ``longitude_column`` / ``extent`` fields
    are kept for backwards compatibility — when ``dimensions`` is not
    provided, these are promoted into a ``SpatialInfo`` automatically by
    the datastore layer.
    """

    dataset_id: str = Field(..., description="Unique identifier for the dataset")
    source: str = Field(..., description="Source identifier (e.g., flink-ais-ingest)")
    structure: DataStructure = Field(
        DataStructure.STRUCTURED,
        description="Data structure (STRUCTURED, UNSTRUCTURED, BLOB)",
    )
    title: str | None = Field(None, description="Human-readable title")
    description: str | None = Field(None, description="Dataset description")
    location: str = Field(
        ...,
        description="S3 URI pointing to existing data (supports glob patterns)",
    )
    table_format: TableFormat = Field(
        ...,
        description="Table format: 'parquet' for Hive/S3 files, 'iceberg' for Iceberg tables",
    )
    fill_pattern: FillPattern = Field(
        FillPattern.SNAPSHOT,
        description="How data arrives: 'snapshot' (one-time), 'streaming' (continuous), or 'static' (immutable)",
    )
    size: int | None = Field(None, description="Number of records (optional)")

    columns: list[dict[str, str]] | None = Field(
        None,
        description="Column schema [{name, type}] from Arrow/DataFrame",
    )
    identity_column: str | None = Field(
        None,
        description="Column holding the stable per-row identity (UUID, OID, fid)",
    )
    dimensions: Dimensions | None = Field(
        None,
        description=(
            "Dimensional capabilities: tabular, spatial, temporal "
            "(same as WorkspaceObject)"
        ),
    )
    annotations: list[Annotation] | None = Field(
        None,
        description="Object-level metadata for filtering/faceting",
    )

    extent: list[float] | None = Field(
        None, description="Bounding box [minLon, minLat, maxLon, maxLat]"
    )
    latitude_column: str | None = Field(
        None,
        description="Column containing latitude values (for datasets without geometry)",
    )
    longitude_column: str | None = Field(
        None,
        description="Column containing longitude values (for datasets without geometry)",
    )

    @field_validator("location")
    @classmethod
    def validate_s3_uri(cls, v: str) -> str:
        """Validate location is an S3 URI."""
        if not v.startswith("s3://"):
            raise ValueError("Location must be an S3 URI (s3://bucket/path)")
        path_after_scheme = v[5:]
        if not path_after_scheme or path_after_scheme.startswith("/"):
            raise ValueError("S3 URI must include a bucket name")
        return v


class WorkspaceObjectResponse(BaseModel):
    """Response model for dataset metadata.

    All dimensional metadata (spatial, temporal) lives in the ``dimensions``
    field. Capabilities are DERIVED by consumers from structure, dimensions,
    and format — never shipped as denormalized booleans.
    """

    model_config = {"from_attributes": True}

    id: str
    workspace_id: str
    source: str
    location: str | None = None
    title: str | None = None
    description: str | None = None
    size: int | None = None
    data_expired: bool = False
    info: str | None = None
    status: DatasetStatus = DatasetStatus.PENDING
    progress: float = 0.0
    progress_message: str | None = None
    expected_count: int | None = None
    current_count: int = 0
    error_message: str | None = None
    execution_id: str | None = None
    agent_id: str | None = None
    parent_dataset_ids: list[str] = []
    fill_pattern: FillPattern | None = None
    structure: DataStructure | None = None
    mime_type: str | None = None
    language: str | None = None
    table_format: TableFormat | None = None
    dimensions: Dimensions | None = None
    table_name: str | None = None
    annotations: list[Annotation] | None = None
    provenance: ProvenanceResponse | None = None


def _to_response(ds: DatasetMetadata) -> WorkspaceObjectResponse:
    """Convert WorkspaceObjectMeta to WorkspaceObjectResponse."""
    dims = getattr(ds, "dimensions", None)
    structure_val = getattr(ds, "structure", None)
    table_fmt = getattr(ds, "table_format", None)

    provenance_resp = ProvenanceResponse(
        source=ds.source,
        parent_ids=ds.parent_dataset_ids,
        transformation=getattr(ds, "transformation", None),
        created_at=getattr(ds, "created_at", None),
        query_timestamp=getattr(ds, "query_timestamp", None),
    )

    return WorkspaceObjectResponse(
        id=ds.id,
        workspace_id=ds.workspace_id,
        source=ds.source,
        structure=structure_val.value if structure_val else DataStructure.STRUCTURED,
        location=ds.location,
        title=ds.title,
        description=ds.description,
        size=ds.size,
        data_expired=ds.data_expired,
        info=ds.info,
        status=ds.status.value,
        progress=ds.progress,
        progress_message=ds.progress_message,
        expected_count=ds.expected_count,
        current_count=ds.current_count,
        error_message=ds.error_message,
        execution_id=ds.execution_id,
        agent_id=ds.agent_id,
        parent_dataset_ids=ds.parent_dataset_ids,
        fill_pattern=getattr(ds, "fill_pattern", None),
        mime_type=getattr(ds, "mime_type", None),
        language=getattr(ds, "language", None),
        table_format=table_fmt.value if table_fmt else None,
        table_name=getattr(ds, "table_name", None),
        dimensions=dims,
        annotations=getattr(ds, "annotations", None),
        provenance=provenance_resp,
    )


@router.get("/datasets")
async def list_datasets(
    context: RequestContextDep,
    datastore: DatastoreDep = None,
    cursor: str | None = Query(
        default=None, description="Cursor for pagination (opaque string)"
    ),
    limit: int = Query(
        default=50, ge=1, le=100, description="Maximum items to return (1-100)"
    ),
) -> PaginatedResponse[WorkspaceObjectResponse]:
    """List datasets in the authenticated user's workspace, newest first.

    This is the list the Explorer scrolls, so it pages by keyset rather than by
    offset. An offset names a position: agents create datasets while the user is
    scrolling, and every insert shifts each later page down, so an offset reader
    silently skips exactly as many rows as were created. It also cannot refresh
    the newest page alone — a client wanting fresh data has to re-read every page
    it has loaded, which is what made a polluted workspace unloadable.

    Args:
        context: Authenticated request context (provides workspace_id)
        datastore: Injected datastore dependency
        cursor: Opaque cursor for fetching the next page
        limit: Maximum number of items to return (1-100)

    Returns:
        Paginated list of dataset metadata
    """
    workspace_id = context.workspace_id

    try:
        after = decode_keyset_cursor(cursor)
    except ValueError as exc:
        # Refusing beats serving the first page for a request for the fifth,
        # which would append duplicates to whatever the client already holds.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    try:
        page, next_key = await datastore.list_keyset(
            workspace_id,
            limit=limit,
            after=after,
        )

        return PaginatedResponse[WorkspaceObjectResponse](
            items=[_to_response(ds) for ds in page],
            next_cursor=encode_keyset_cursor(next_key) if next_key else None,
            has_more=next_key is not None,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception(f"Error listing datasets for workspace {workspace_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list datasets",
        )


class WorkspaceObjectSearchResult(BaseModel):
    """A dataset with relevance score from search."""

    dataset: WorkspaceObjectResponse
    relevance_score: float = Field(default=1.0, ge=0.0, le=1.0)


@router.get("/datasets/search")
async def search_datasets(
    context: RequestContextDep,
    datastore: DatastoreDep = None,
    query: str | None = Query(default=None, description="Full-text search query"),
    structure: str | None = Query(
        default=None,
        description="Filter by data structure (structured, unstructured, blob)",
    ),
    source: str | None = Query(default=None, description="Filter by data source"),
    cursor: str | None = Query(default=None, description="Cursor for pagination"),
    limit: int = Query(default=20, ge=1, le=100, description="Maximum results"),
) -> PaginatedResponse[WorkspaceObjectSearchResult]:
    """Search datasets in the caller's workspace.

    Uses full-text search with relevance ranking when query is provided.
    Without a query, returns all datasets sorted by creation date.
    """
    workspace_ids = [context.workspace_id]
    offset = decode_cursor(cursor)

    try:
        metadata_store = datastore.metadata
        results = await metadata_store.search_datasets(
            workspace_ids=workspace_ids,
            query=query,
            dataset_type=structure,
            source=source,
            limit=limit + 1,  # Fetch one extra for has_more
            offset=offset,
        )

        has_more = len(results) > limit
        paginated = results[:limit]
        next_cursor = encode_cursor(offset + limit) if has_more else None

        items = [
            WorkspaceObjectSearchResult(
                dataset=_to_response(meta),
                relevance_score=score,
            )
            for meta, score in paginated
        ]

        return PaginatedResponse[WorkspaceObjectSearchResult](
            items=items,
            next_cursor=next_cursor,
            has_more=has_more,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error searching datasets")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to search datasets",
        )


@router.post(
    "/datasets/register",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def register_external_dataset(
    context: RequestContextDep,
    request: DatasetRegisterRequest,
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> WorkspaceObjectResponse:
    """Register an external dataset that already exists in S3.

    Creates a COMPLETE dataset entry pointing to a pre-existing S3 location.
    Supports glob patterns for Hive-partitioned data. Upserts on conflict.

    Args:
        context: Authenticated request context (provides workspace_id)
        request: Dataset registration request with S3 location
        datastore: Injected datastore dependency
        warden: Injected warden client dependency

    Returns:
        Registered dataset metadata
    """
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, request.dataset_id, "write")

    require_workspace_location(
        request.location,
        expected_bucket=datastore.handler.bucket,
        data_prefix=datastore.handler.prefix,
        workspace_id=workspace_id,
    )

    try:
        dimensions = registration_dimensions(
            request.dimensions,
            extent=request.extent,
            latitude_column=request.latitude_column,
            longitude_column=request.longitude_column,
            columns=request.columns,
            identity_column=request.identity_column,
        )

        meta = await datastore.register_external(
            workspace_id=workspace_id,
            dataset_id=request.dataset_id,
            source=request.source,
            location=request.location,
            structure=request.structure,
            title=request.title,
            description=request.description,
            size=request.size,
            fill_pattern=request.fill_pattern,
            table_format=request.table_format,
            dimensions=dimensions,
            annotations=request.annotations,
        )

        return _to_response(meta)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error registering external dataset")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to register dataset",
        )


@router.get("/datasets/{dataset_id}")
async def get_dataset_metadata(
    context: RequestContextDep,
    dataset_id: str = Path(..., description="Dataset identifier"),
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> WorkspaceObjectResponse:
    """Get metadata for a specific dataset.

    Args:
        context: Authenticated request context (provides workspace_id)
        dataset_id: The dataset identifier
        datastore: Injected datastore dependency

    Returns:
        Dataset metadata
    """
    workspace_id = context.workspace_id

    try:
        meta = await datastore.get_meta_hydrated(workspace_id, dataset_id)

        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} not found",
            )

        await require_dataset_grant(
            warden,
            context,
            dataset_id,
            "read",
        )

        return _to_response(meta)
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            f"Error getting metadata for dataset {dataset_id} "
            f"in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get dataset metadata",
        )


_HEXWKB_CHARS = frozenset("0123456789abcdefABCDEF")

# Minimum length for a WKB hex string (simplest 2D point ≈ 42 hex chars)
_MIN_WKB_HEX_LEN = 10


async def geom_parse_expr(
    duckdb_pool: AsyncDuckDBPool, read_expr: str, *, workspace_id: str
) -> str | None:
    """Return the DuckDB expression to read the ``geometry`` column, or None.

    Checks whether ``geometry`` exists, then detects its encoding:
    - Native GEOMETRY (parquet) → returns bare column name
    - BLOB raw WKB (native GEOMETRY projected through Iceberg) → ST_GeomFromWKB()
    - VARCHAR WKT / GeoJSON / WKB hex (iceberg) → returns ST_GeomFrom*()
    - Column missing → returns None

    Args:
        duckdb_pool: Pool to run the probes on.
        read_expr: Scope-checked read expression for the object.
        workspace_id: The workspace that owns the object; its read
            credentials sign the probes.

    Returns:
        The geometry expression, or None when there is no geometry column.
    """
    col = "geometry"
    schema_df = await duckdb_pool.query(
        f"SELECT column_type FROM (DESCRIBE SELECT * FROM {read_expr} LIMIT 0) "  # nosec B608 -- read_expr from workspace_read_expr, col is hardcoded "geometry"
        f"WHERE column_name = '{col}'",
        result_type=DuckDBResultTypes.PANDAS,
        workspace_id=workspace_id,
    )
    if schema_df.empty:
        return None

    col_type = str(schema_df.iloc[0]["column_type"]).upper()
    if "GEOMETRY" in col_type:
        return f'"{col}"'

    # Raw WKB bytes land as BLOB — e.g. a dataset written by RunSQLQuery after
    # the write-path CAST(col AS GEOMETRY), which DuckDB serializes back to
    # WKB on projection. The caller wraps this in ST_AsGeoJSON(...), so a
    # bare column name would produce ST_AsGeoJSON(BLOB) → BinderException → 500
    # on GET /datasets/{id}/data. Decode it explicitly.
    if "BLOB" in col_type or "BYTEA" in col_type:
        return f'ST_GeomFromWKB("{col}")'

    if "VARCHAR" not in col_type and "TEXT" not in col_type:
        return f'"{col}"'

    # VARCHAR column — sample first non-null value to detect encoding
    sample_df = await duckdb_pool.query(
        f'SELECT "{col}" FROM {read_expr} WHERE "{col}" IS NOT NULL LIMIT 1',  # nosec B608 -- read_expr from workspace_read_expr, col is hardcoded
        result_type=DuckDBResultTypes.PANDAS,
        workspace_id=workspace_id,
    )
    if sample_df.empty:
        return f'ST_GeomFromText("{col}")'

    sample = str(sample_df.iloc[0][col])
    if sample.startswith("{"):
        return f'ST_GeomFromGeoJSON("{col}")'
    if len(sample) >= _MIN_WKB_HEX_LEN and all(c in _HEXWKB_CHARS for c in sample):
        return f'ST_GeomFromHEXWKB("{col}")'
    return f'ST_GeomFromText("{col}")'


def _synthesize_point(row: dict, meta: "DatasetMetadata") -> str | None:
    """Build a GeoJSON Point from a row's lat/lon columns, when declared.

    Used for spatial datasets that carry coordinates in columns rather than
    a geometry column. Returns a serialized Point, or None if unavailable.
    """
    spatial = (
        meta.dimensions.spatial if meta.dimensions and meta.dimensions.spatial else None
    )
    lat_col = spatial.latitude_column if spatial else None
    lon_col = spatial.longitude_column if spatial else None
    if not lat_col or not lon_col:
        return None

    lat, lon = row.get(lat_col), row.get(lon_col)
    if lat is None or lon is None or pd.isna(lat) or pd.isna(lon):
        return None
    return json.dumps({"type": "Point", "coordinates": [float(lon), float(lat)]})


def rows_to_feature_collection(
    result: pd.DataFrame,
    meta: "DatasetMetadata",
    has_geom: bool,
    offset: int = 0,
) -> dict[str, Any]:
    """Convert a DuckDB result frame into a GeoJSON FeatureCollection.

    Each row becomes a Feature with a guaranteed ``id`` field.
    If the data contains a recognized identity column,
    its value is promoted to Feature.id.
    Otherwise a deterministic index-based ID is synthesized.

    The ``geometry`` column (when present) or a point synthesized from
    lat/lon columns becomes the Feature geometry; remaining columns become
    JSON-safe properties.

    Every Feature carries an ``id``.  When the dataset declares an
    ``identity_column`` (``dimensions.tabular``), the row's value in that
    column is the id; otherwise — or for a null value — a deterministic
    ``__idx_{offset + i}`` is synthesized from the row's absolute offset,
    stable across paginated fetches of the same snapshot.
    """
    tabular = meta.dimensions.tabular if meta.dimensions else None
    identity = tabular.identity_column if tabular else None

    features = []
    for i, (_, row) in enumerate(result.iterrows()):
        geom_json = row.get("geometry") if has_geom else None
        if not has_geom:
            geom_json = _synthesize_point(row, meta)

        raw_id = row.get(identity) if identity else None
        feature_id = (
            to_json_serializable(raw_id)
            if raw_id is not None and not pd.isna(raw_id)
            else f"__idx_{offset + i}"
        )

        properties = {
            k: to_json_serializable(v)
            for k, v in row.items()
            if k != "geometry" and v is not None and not pd.isna(v)
        }
        features.append({
            "type": "Feature",
            "id": feature_id,
            "geometry": json.loads(geom_json) if geom_json else None,
            "properties": properties,
        })

    return {"type": "FeatureCollection", "features": features}


MAX_DATASET_ROWS = 10_000


@router.get("/datasets/{dataset_id}/data")
async def get_dataset_data(
    context: RequestContextDep,
    dataset_id: str = Path(..., description="Dataset identifier"),
    warden: WardenClientDep = None,
    limit: int = Query(
        default=MAX_DATASET_ROWS,
        ge=1,
        le=MAX_DATASET_ROWS,
        description="Maximum number of rows to return",
    ),
    offset: int = Query(
        default=0,
        ge=0,
        description="Number of rows to skip",
    ),
    datastore: DatastoreDep = None,
    duckdb_pool: DuckDBPoolDep = None,
) -> dict[str, Any]:
    """Get the actual data for a dataset.

    Uses DuckDB to read parquet directly from S3 and convert to GeoJSON.

    Args:
        context: Authenticated request context (provides workspace_id)
        dataset_id: The dataset identifier
        limit: Maximum number of rows to return (default 10000)
        offset: Number of rows to skip for pagination
        datastore: Injected datastore dependency
        duckdb_pool: Injected DuckDB pool dependency

    Returns:
        Dataset data (format depends on dataset type)
    """
    workspace_id = context.workspace_id

    try:
        meta = await datastore.get_meta(workspace_id, dataset_id)

        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} not found",
            )

        await require_dataset_grant(
            warden,
            context,
            dataset_id,
            "read",
        )

        if meta.data_expired:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} has expired",
            )

        if not meta.location:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Dataset {dataset_id} has no location",
            )

        read_expr = require_workspace_read_expr(
            meta,
            expected_bucket=datastore.handler.bucket,
            data_prefix=datastore.handler.prefix,
        )

        if meta.is_spatial:
            geom_expr = await geom_parse_expr(
                duckdb_pool, read_expr, workspace_id=meta.workspace_id
            )
            if geom_expr is None:
                query = f"SELECT * FROM {read_expr} LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, limit/offset are validated ints
            else:
                query = (
                    f"SELECT * EXCLUDE (geometry), "
                    f"ST_AsGeoJSON({geom_expr}) as geometry "
                    f"FROM {read_expr} LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, geom_expr from geom_parse_expr, limit/offset are validated ints
                )

            result = await duckdb_pool.query(
                sql=query,
                result_type=DuckDBResultTypes.PANDAS,
                workspace_id=meta.workspace_id,
            )
            data = rows_to_feature_collection(
                result, meta, has_geom=geom_expr is not None, offset=offset
            )
        else:
            query = f"SELECT * FROM {read_expr} LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, limit/offset are validated ints
            result = await duckdb_pool.query(
                sql=query,
                result_type=DuckDBResultTypes.PANDAS,
                workspace_id=meta.workspace_id,
            )
            data = [sanitize_row_dict(row) for row in result.to_dict(orient="records")]

        row_count = len(result)
        return {
            "dataset_id": dataset_id,
            "workspace_id": workspace_id,
            "structure": meta.structure.value,
            "is_spatial": meta.is_spatial,
            "data": data,
            "pagination": {
                "limit": limit,
                "offset": offset,
                "count": row_count,
                "has_more": row_count == limit,
            },
            "metadata": {
                "source": meta.source,
                "title": meta.title,
                "description": meta.description,
            },
        }
    except HTTPException:
        raise
    except ScopedStorageUnavailableError as e:
        raise storage_unavailable(e) from e
    except Exception:
        logger.exception(
            f"Error getting data for dataset {dataset_id} in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get dataset data",
        )


MAX_BINARY_ROWS = 500_000


@router.get("/datasets/{dataset_id}/data/arrow")
async def get_dataset_data_arrow(
    context: RequestContextDep,
    dataset_id: str = Path(..., description="Dataset identifier"),
    warden: WardenClientDep = None,
    limit: int = Query(
        default=MAX_BINARY_ROWS,
        ge=1,
        le=MAX_BINARY_ROWS,
        description="Maximum number of rows to return",
    ),
    offset: int = Query(
        default=0,
        ge=0,
        description="Number of rows to skip",
    ),
    datastore: DatastoreDep = None,
    duckdb_pool: DuckDBPoolDep = None,
) -> Any:
    """Get dataset data as Apache Arrow IPC stream format.

    Returns binary Arrow IPC for high-performance data transfer to the UI.
    For spatial datasets, extracts centroid coordinates as __longitude/__latitude
    columns, tags each row with its normalized geometry kind as __geometry_type
    (so the UI binary point path can reject non-point rows), and keeps full
    geometry as __geometry_json for polygon/line fallback.

    Supports up to 500k rows (vs 10k for JSON endpoint).
    """
    workspace_id = context.workspace_id

    try:
        meta = await datastore.get_meta(workspace_id, dataset_id)

        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} not found",
            )

        await require_dataset_grant(
            warden,
            context,
            dataset_id,
            "read",
        )

        if meta.data_expired:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} has expired",
            )

        if not meta.location:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Dataset {dataset_id} has no location",
            )

        read_expr = require_workspace_read_expr(
            meta,
            expected_bucket=datastore.handler.bucket,
            data_prefix=datastore.handler.prefix,
        )

        if meta.is_spatial:
            geom_expr = await geom_parse_expr(
                duckdb_pool, read_expr, workspace_id=meta.workspace_id
            )
            if geom_expr is None:
                query = f"SELECT * FROM {read_expr} LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, limit/offset are validated ints
            else:
                query = (
                    f"SELECT * EXCLUDE (geometry), "
                    f"ST_X(ST_Centroid({geom_expr})) as __longitude, "
                    f"ST_Y(ST_Centroid({geom_expr})) as __latitude, "
                    f"CAST(ST_GeometryType({geom_expr}) AS VARCHAR) "
                    f"as __geometry_type, "
                    f"ST_AsGeoJSON({geom_expr}) as __geometry_json "
                    f"FROM {read_expr} LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, geom_expr from geom_parse_expr, limit/offset are validated ints
                )
        else:
            query = f"SELECT * FROM {read_expr} LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, limit/offset are validated ints

        result = await duckdb_pool.query(
            sql=query,
            result_type=DuckDBResultTypes.ARROW,
            workspace_id=meta.workspace_id,
        )

        sink = pa.BufferOutputStream()
        writer = pa.ipc.new_stream(sink, result.schema)
        writer.write_table(result)
        writer.close()

        return Response(
            content=sink.getvalue().to_pybytes(),
            media_type="application/vnd.apache.arrow.stream",
            headers={
                "X-Arrow-Row-Count": str(result.num_rows),
                "X-Dataset-Structure": meta.structure.value,
            },
        )
    except HTTPException:
        raise
    except ScopedStorageUnavailableError as e:
        raise storage_unavailable(e) from e
    except Exception:
        logger.exception(
            f"Error getting Arrow data for dataset {dataset_id} "
            f"in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get dataset data",
        )


@router.post(
    "/datasets",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def create_dataset(
    context: RequestContextDep,
    request: DatasetCreateRequest = None,
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> WorkspaceObjectResponse:
    """Create a new dataset in the workspace.

    Args:
        context: Authenticated request context (provides workspace_id)
        request: Dataset creation request
        datastore: Injected datastore dependency

    Returns:
        Created dataset metadata
    """
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, request.dataset_id, "write")

    try:
        dataset_obj = await datastore.put(
            workspace_id=workspace_id,
            dataset_id=request.dataset_id,
            source=request.source,
            data=request.data,
            title=request.title,
            description=request.description,
            dimensions=request.dimensions,
        )

        logger.info(
            f"Created dataset {request.dataset_id} in workspace {workspace_id}",
            structure=dataset_obj.meta.structure.value,
        )

        return _to_response(dataset_obj.meta)
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            f"Error creating dataset {request.dataset_id} in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create dataset",
        )


@router.delete("/datasets/{dataset_id}", dependencies=[Depends(require_scope("write"))])
async def delete_dataset(
    context: RequestContextDep,
    dataset_id: str = Path(..., description="Dataset identifier"),
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> dict[str, str]:
    """Delete a dataset from the workspace.

    Args:
        context: Authenticated request context (provides workspace_id)
        dataset_id: The dataset identifier
        datastore: Injected datastore dependency

    Returns:
        Deletion confirmation
    """
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, dataset_id, "write")

    try:
        deleted = await datastore.delete(workspace_id, dataset_id)

        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} not found",
            )

        logger.info(f"Deleted dataset {dataset_id} from workspace {workspace_id}")

        return {
            "status": "deleted",
            "workspace_id": workspace_id,
            "dataset_id": dataset_id,
        }
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            f"Error deleting dataset {dataset_id} from workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete dataset",
        )


@router.post(
    "/datasets/{dataset_id}/expire", dependencies=[Depends(require_scope("write"))]
)
async def expire_dataset(
    context: RequestContextDep,
    dataset_id: str = Path(..., description="Dataset identifier"),
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> WorkspaceObjectResponse:
    """Mark a dataset as expired.

    Args:
        context: Authenticated request context (provides workspace_id)
        dataset_id: The dataset identifier
        datastore: Injected datastore dependency

    Returns:
        Updated dataset metadata
    """
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, dataset_id, "write")

    try:
        meta = await datastore.set_expired(workspace_id, dataset_id)

        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} not found",
            )

        logger.info(
            f"Marked dataset {dataset_id} as expired in workspace {workspace_id}"
        )

        return _to_response(meta)
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            f"Error expiring dataset {dataset_id} in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to expire dataset",
        )


class DatasetGCResponse(BaseModel):
    """Result of a stale-dataset GC sweep."""

    candidates: int = Field(description="Stale datasets found for this sweep")
    deleted: int = Field(description="Datasets deleted (metadata + S3 blob)")
    failed: int = Field(description="Datasets that could not be deleted")


@router.post("/datasets/gc", response_model=DatasetGCResponse)
async def gc_stale_datasets(
    context: RequestContextDep,
    older_than_days: int = Query(
        7, ge=1, description="Delete tool-result datasets older than this many days"
    ),
    limit: int = Query(
        1000, ge=1, le=10000, description="Max datasets to delete in one sweep"
    ),
    datastore: DatastoreDep = None,
) -> DatasetGCResponse:
    """Delete stale tool-result datasets platform-wide (metadata + S3 blob).

    Tool executions persist a dataset per output but nothing owns them, so they
    accumulate unbounded (workspace pollution, ListWorkspaceDatasets context
    overflow, RDS/S3 growth). This sweep reaps old ones through the catalogue's
    delete path so the S3 parquet blob is removed too — a raw SQL delete would
    orphan it.

    Service-principal only: this is a cross-workspace maintenance operation
    intended for a scheduled reaper (CronJob) using a service token, not an
    interactive user. Mirrors the mlops-reaper access model.
    """
    if context.principal_type != "service":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dataset GC is a service-principal maintenance operation",
        )
    try:
        result = await datastore.gc_stale_datasets(
            older_than_days=older_than_days, limit=limit
        )
        logger.info(
            f"Dataset GC sweep: {result.deleted} deleted, "
            f"{result.failed} failed of {result.candidates} candidates "
            f"(older_than_days={older_than_days}, limit={limit})"
        )
        return DatasetGCResponse(
            candidates=result.candidates,
            deleted=result.deleted,
            failed=result.failed,
        )
    except Exception:
        logger.exception("Dataset GC sweep failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Dataset GC sweep failed",
        )


@router.patch(
    "/datasets/{dataset_id}/status", dependencies=[Depends(require_scope("write"))]
)
async def update_dataset_status(
    context: RequestContextDep,
    request: DatasetStatusUpdate,
    dataset_id: str = Path(..., description="Dataset identifier"),
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> WorkspaceObjectResponse:
    """Update the status of a dataset.

    Requires a ``write`` grant on the dataset, like every other dataset write.

    Args:
        context: Authenticated request context (provides workspace_id)
        request: Status update request
        dataset_id: The dataset identifier
        datastore: Injected datastore dependency
        warden: Injected warden client dependency

    Returns:
        Updated dataset metadata
    """
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, dataset_id, "write")

    try:
        meta = await datastore.update_status(workspace_id, dataset_id, request)

        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} not found",
            )

        logger.info(
            f"Updated status for dataset {dataset_id} in workspace {workspace_id}",
            status=request.status.value,
            progress=request.progress,
        )

        return _to_response(meta)
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            f"Error updating status for dataset {dataset_id} "
            f"in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update dataset status",
        )


class AnnotationUpdateRequest(BaseModel):
    """Request model for updating annotations on a dataset."""

    annotations: list[AnnotationPatch] = Field(
        ...,
        description=(
            "Annotations to upsert. "
            "Only mutable namespaces are accepted (tag, label, user:*). "
            "Send null value to remove. Immutable annotations are preserved."
        ),
    )


@router.patch(
    "/datasets/{dataset_id}/annotations", dependencies=[Depends(require_scope("write"))]
)
async def update_dataset_annotations(
    context: RequestContextDep,
    request: AnnotationUpdateRequest,
    dataset_id: str = Path(..., description="Dataset identifier"),
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> WorkspaceObjectResponse:
    """Update annotations on a dataset.

    Upserts by key — annotations you send are added or updated,
    annotations you don't send are preserved. Send null value to remove.
    Only mutable namespaces (tag, label, user) are accepted.

    Args:
        context: Authenticated request context (provides workspace_id)
        request: Annotation update request
        dataset_id: The dataset identifier
        datastore: Injected datastore dependency
        warden: Injected warden client dependency

    Returns:
        Updated dataset metadata
    """
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, dataset_id, "write")

    mutable_names = ", ".join(sorted(ns.value for ns in AnnotationNamespace.mutable()))
    for ann in request.annotations:
        if not AnnotationNamespace.is_mutable(ann.key):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Annotation key '{ann.key}' is in an immutable namespace. "
                    f"Mutable namespaces: {mutable_names}"
                ),
            )

    try:
        meta = await datastore.merge_annotations(
            workspace_id, dataset_id, request.annotations
        )

        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} not found",
            )

        logger.info(
            f"Updated annotations for dataset {dataset_id} in workspace {workspace_id}",
            count=len(request.annotations),
        )

        return _to_response(meta)
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            f"Error updating annotations for dataset {dataset_id} "
            f"in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update annotations",
        )


class DimensionUpdateRequest(BaseModel):
    """Request model for updating dimensions on a dataset.

    Only populated axes are patched.  Within each axis, only
    ``Mutable``-annotated fields are applied — immutable fields
    that differ from the current values are rejected with 422.
    """

    spatial: SpatialInfo | None = Field(
        default=None, description="Spatial dimension update"
    )
    temporal: TemporalInfo | None = Field(
        default=None, description="Temporal dimension update"
    )


@router.patch(
    "/datasets/{dataset_id}/dimensions", dependencies=[Depends(require_scope("write"))]
)
async def update_dataset_dimensions(
    context: RequestContextDep,
    request: DimensionUpdateRequest,
    dataset_id: str = Path(..., description="Dataset identifier"),
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> WorkspaceObjectResponse:
    """Update mutable dimension fields on a dataset.

    Only Mutable-annotated fields within each dimension are applied.
    Attempting to change immutable fields returns 422 listing the
    offending field names.
    """
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, dataset_id, "write")

    patch = Dimensions(
        spatial=request.spatial,
        temporal=request.temporal,
    )

    try:
        meta = await datastore.update_dimensions(workspace_id, dataset_id, patch)
        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} not found",
            )

        logger.info(
            f"Updated dimensions for dataset {dataset_id} in workspace {workspace_id}",
        )
        return _to_response(meta)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(e),
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            f"Error updating dimensions for dataset {dataset_id} "
            f"in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update dimensions",
        )


class DocumentCreateRequest(BaseModel):
    """Request model for creating a DOCUMENT workspace object."""

    document_id: str = Field(..., description="Unique document identifier")
    source: str = Field(
        ..., description="Source identifier (e.g., roots-platform-artifacts)"
    )
    title: str = Field(..., description="Human-readable title")
    content: str = Field(..., description="Document content")
    description: str = Field(default="", description="Document description")
    mime_type: str | None = Field(default=None, description="MIME type")
    language: str | None = Field(default=None, description="Programming language")
    version: int = Field(default=1, description="Version number")


@router.post(
    "/datasets/documents",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def create_document(
    context: RequestContextDep,
    request: DocumentCreateRequest,
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> WorkspaceObjectResponse:
    """Create a DOCUMENT workspace object with content.

    Stores the content in S3 and registers metadata. Used by agents
    and tools that produce documents (reports, code, charts). Requires a
    ``write`` grant on the document id, since an existing id is overwritten.

    Args:
        context: Authenticated request context (provides workspace_id)
        request: Document creation request with content
        datastore: Injected datastore dependency
        warden: Injected warden client dependency

    Returns:
        Created document metadata
    """
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, request.document_id, "write")

    try:
        meta = await datastore.put_document(
            workspace_id=workspace_id,
            document_id=request.document_id,
            source=request.source,
            content=request.content,
            title=request.title,
            description=request.description,
            mime_type=request.mime_type,
            language=request.language,
            version=request.version,
        )

        logger.info(
            f"Created document {request.document_id} in workspace {workspace_id}",
            mime_type=request.mime_type,
        )

        return _to_response(meta)
    except Exception:
        logger.exception(
            f"Error creating document {request.document_id} in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create document",
        )


@router.get("/datasets/{dataset_id}/content")
async def get_document_content(
    context: RequestContextDep,
    dataset_id: str = Path(..., description="Document identifier"),
    datastore: DatastoreDep = None,
    warden: WardenClientDep = None,
) -> dict[str, Any]:
    """Get the raw content of a DOCUMENT workspace object.

    Args:
        context: Authenticated request context (provides workspace_id)
        dataset_id: The document identifier
        datastore: Injected datastore dependency
        warden: Injected warden client dependency

    Returns:
        Document content and metadata
    """
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, dataset_id, "read")

    meta = await datastore.get_meta(workspace_id, dataset_id)
    if meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {dataset_id} not found",
        )

    reject_blob_content(dataset_id, meta)

    content = await datastore.get_document_content(workspace_id, dataset_id)
    if content is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Document {dataset_id} not found or not a DOCUMENT type",
        )

    return {
        "id": dataset_id,
        "workspace_id": workspace_id,
        "title": meta.title if meta else dataset_id,
        "content": content,
        "mime_type": getattr(meta, "mime_type", None) if meta else None,
        "language": getattr(meta, "language", None) if meta else None,
    }


@router.get("/datasets/{dataset_id}/download")
async def get_dataset_download_url(
    context: RequestContextDep,
    dataset_id: str = Path(..., description="Object identifier"),
    datastore: DatastoreDep = None,
    downloads: DownloadServiceDep = None,
    warden: WardenClientDep = None,
) -> DownloadUrlResponse:
    """Mint a presigned URL for downloading an object's raw bytes.

    This is the only way to get a BLOB out of the platform: ``/content`` refuses
    binary with 415 because there is no text to decode and no in-app viewer, and
    ``/data`` cannot parse it. The bytes travel storage → browser directly, so
    imagery and archives are never buffered through the API.

    Args:
        context: Authenticated request context (provides workspace_id)
        dataset_id: The object identifier
        datastore: Injected datastore dependency
        downloads: Injected presigned-download service
        warden: Injected warden client dependency

    Returns:
        A short-lived download URL and the name to save it under
    """
    meta = await datastore.get_meta(context.workspace_id, dataset_id)
    if meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Object {dataset_id} not found",
        )

    await require_dataset_grant(warden, context, dataset_id, "read")

    return await build_download_url(dataset_id, meta, downloads)


@router.get("/datasets/{dataset_id}/schema")
async def get_dataset_schema(
    context: RequestContextDep,
    dataset_id: str = Path(..., description="Dataset identifier"),
    datastore: DatastoreDep = None,
    duckdb_pool: DuckDBPoolDep = None,
    warden: WardenClientDep = None,
) -> dict[str, Any]:
    """Get the schema (columns and types) for a dataset.

    Uses DuckDB to introspect the parquet file directly from S3.

    Args:
        context: Authenticated request context (provides workspace_id)
        dataset_id: The dataset identifier
        datastore: Injected datastore dependency
        duckdb_pool: Injected DuckDB pool dependency

    Returns:
        Schema information including column names and types
    """
    workspace_id = context.workspace_id

    try:
        meta = await datastore.get_meta(workspace_id, dataset_id)
        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} not found",
            )

        await require_dataset_grant(
            warden,
            context,
            dataset_id,
            "read",
        )

        if meta.data_expired:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Dataset {dataset_id} has expired",
            )

        if not meta.location:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Dataset {dataset_id} has no location (might be expired)",
            )

        # Query schema using DuckDB
        read_expr = require_workspace_read_expr(
            meta,
            expected_bucket=datastore.handler.bucket,
            data_prefix=datastore.handler.prefix,
        )
        schema_query = f"DESCRIBE SELECT * FROM {read_expr}"  # nosec B608 -- read_expr from workspace_read_expr (scope-checked, sql_quote()d)
        result = await duckdb_pool.query(
            sql=schema_query,
            result_type=DuckDBResultTypes.PANDAS,
            workspace_id=meta.workspace_id,
        )

        # Detect geometry column for spatial datasets
        geometry_column = None
        columns = []
        for _, row in result.iterrows():
            col_name = str(row["column_name"])
            col_type = str(row["column_type"])
            # DuckDB spatial extension uses GEOMETRY type
            if "GEOMETRY" in col_type.upper() or col_name.lower() == "geometry":
                geometry_column = col_name
            null_val = row.get("null", "YES")
            columns.append({
                "name": col_name,
                "type": col_type,
                "nullable": str(null_val) == "YES",
            })

        return {
            "dataset_id": dataset_id,
            "workspace_id": workspace_id,
            "columns": columns,
            "geometry_column": geometry_column,
        }

    except HTTPException:
        raise
    except ScopedStorageUnavailableError as e:
        raise storage_unavailable(e) from e
    except Exception:
        logger.exception(
            f"Error getting schema for dataset {dataset_id} in workspace {workspace_id}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get dataset schema",
        )
