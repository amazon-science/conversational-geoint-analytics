"""Workspace object CRUD and search endpoints.

Unified API for all workspace objects — datasets, documents, plans,
alerts, artifacts. Object type is a query filter, not a separate endpoint.

Writing an object is a person's change and needs ``write``; searching needs
``read``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fangorn.heartwood.models.dataset import DatasetMetadata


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
from fangorn.heartwood.models.dimensions import Dimensions
from fangorn.warden.client.fastapi import require_scope
from fangorn.xylem.api.rest.dataset_grants import (
    require_dataset_grant,
    require_workspace_location,
    require_workspace_read_expr,
)
from fangorn.xylem.api.rest.dependencies import (
    DatastoreDep,
    DownloadServiceDep,
    DuckDBPoolDep,
    RequestContextDep,
    WardenClientDep,
)
from fangorn.xylem.api.rest.download import DownloadUrlResponse, build_download_url
from fangorn.xylem.api.rest.routes.datasets import (
    ProvenanceResponse,
    geom_parse_expr,
    reject_blob_content,
    rows_to_feature_collection,
)
from fangorn.xylem.api.rest.storage_errors import storage_unavailable
from fangorn.xylem.api.rest.tabular import merge_flat_tabular
from fangorn.xylem.utils.pagination import (
    decode_cursor,
    decode_keyset_cursor,
    encode_cursor,
    encode_keyset_cursor,
)
from fangorn.xylem.utils.serialization import to_json_serializable

router = APIRouter()


class ObjectCreateRequest(BaseModel):
    """Request model for creating a workspace object."""

    id: str = Field(..., description="Unique object identifier")
    source: str = Field(..., description="Source identifier")
    type: str | None = Field(
        None,
        description="Object type (dataset, document, plan, alert_rule, etc.)",
    )
    title: str | None = Field(None, description="Human-readable title")
    description: str | None = Field(None, description="Description")
    data: Any = Field(None, description="Object data (structured or content)")
    content: str | None = Field(None, description="Document content (for unstructured)")
    structure: DataStructure = Field(
        DataStructure.STRUCTURED, description="Data structure type"
    )
    mime_type: str | None = Field(None, description="MIME type for documents")
    language: str | None = Field(None, description="Programming language for code")
    metadata: dict[str, Any] | None = Field(
        None, description="Arbitrary metadata stored in annotations"
    )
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


class ObjectRegisterRequest(BaseModel):
    """Request for registering an object with an existing S3 location."""

    id: str = Field(..., description="Unique object identifier")
    source: str = Field(..., description="Source identifier")
    location: str = Field(..., description="S3 URI pointing to existing data")
    table_format: TableFormat = Field(
        ..., description="Table format (parquet, iceberg)"
    )
    structure: DataStructure = Field(
        DataStructure.STRUCTURED, description="Data structure type"
    )
    title: str | None = Field(None, description="Human-readable title")
    description: str | None = Field(None, description="Description")
    size: int | None = Field(None, description="Number of records")
    fill_pattern: FillPattern = Field(FillPattern.SNAPSHOT, description="Fill pattern")
    columns: list[dict[str, str]] | None = Field(None, description="Column schema")
    identity_column: str | None = Field(
        None,
        description="Column holding the stable per-row identity (UUID, OID, fid)",
    )
    dimensions: Dimensions | None = Field(None, description="Dimensional capabilities")
    annotations: list[Annotation] | None = Field(None, description="Annotations")

    @field_validator("location")
    @classmethod
    def validate_s3_uri(cls, v: str) -> str:
        if not v.startswith("s3://"):
            raise ValueError("Location must be an S3 URI (s3://bucket/path)")
        return v


class ObjectResponse(BaseModel):
    """Response model for workspace object metadata."""

    model_config = {"from_attributes": True}

    id: str
    workspace_id: str
    source: str
    location: str | None = None
    title: str | None = None
    description: str | None = None
    size: int | None = None
    status: DatasetStatus = DatasetStatus.PENDING
    progress: float = 0.0
    error_message: str | None = None
    structure: DataStructure | None = None
    mime_type: str | None = None
    language: str | None = None
    table_format: TableFormat | None = None
    dimensions: Dimensions | None = None
    table_name: str | None = None
    annotations: list[Annotation] | None = None
    fill_pattern: FillPattern | None = None
    parent_dataset_ids: list[str] = []
    provenance: ProvenanceResponse | None = None


class ObjectSearchResult(BaseModel):
    """Object with relevance score from search."""

    object: ObjectResponse
    relevance_score: float = Field(default=1.0, ge=0.0, le=1.0)


class ObjectSearchRequest(BaseModel):
    """Request model for object search."""

    query: str | None = Field(None, description="Full-text search query")
    structure: str | None = Field(None, description="Filter by structure type")
    source: str | None = Field(None, description="Filter by source")
    type: str | None = Field(None, description="Filter by object type annotation")
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(None, description="Pagination cursor")


class ObjectPatchRequest(BaseModel):
    """Request model for updating an object."""

    title: str | None = None
    description: str | None = None
    annotations: list[dict[str, str | None]] | None = Field(
        None,
        description="Annotations to upsert (key + value, null value removes)",
    )
    dimensions: Dimensions | None = Field(
        None, description="Dimension fields to patch (mutable only)"
    )
    status: DatasetStatus | None = None
    progress: float | None = None
    progress_message: str | None = None


def _to_response(ds: "DatasetMetadata") -> ObjectResponse:
    """Convert WorkspaceObjectMeta to ObjectResponse."""
    dims = getattr(ds, "dimensions", None)
    structure_val = getattr(ds, "structure", None)
    table_fmt = getattr(ds, "table_format", None)

    provenance = ProvenanceResponse(
        source=ds.source,
        parent_ids=ds.parent_dataset_ids,
        transformation=getattr(ds, "transformation", None),
        created_at=getattr(ds, "created_at", None),
        query_timestamp=getattr(ds, "query_timestamp", None),
    )

    return ObjectResponse(
        id=ds.id,
        workspace_id=ds.workspace_id,
        source=ds.source,
        structure=structure_val.value if structure_val else DataStructure.STRUCTURED,
        location=ds.location,
        title=ds.title,
        description=ds.description,
        size=ds.size,
        status=ds.status.value,
        progress=ds.progress,
        error_message=ds.error_message,
        fill_pattern=getattr(ds, "fill_pattern", None),
        mime_type=getattr(ds, "mime_type", None),
        language=getattr(ds, "language", None),
        table_format=table_fmt.value if table_fmt else None,
        table_name=getattr(ds, "table_name", None),
        dimensions=dims,
        annotations=getattr(ds, "annotations", None),
        parent_dataset_ids=ds.parent_dataset_ids,
        provenance=provenance,
    )


@router.get("/object")
async def list_objects(
    context: RequestContextDep,
    datastore: DatastoreDep,
    cursor: str | None = Query(None, description="Pagination cursor"),
    limit: int = Query(default=50, ge=1, le=100),
    source: str | None = Query(None, description="Filter by source"),
    structure: str | None = Query(None, description="Filter by structure type"),
) -> PaginatedResponse[ObjectResponse]:
    """List workspace objects, keyset-paginated newest first.

    Keyset rather than offset because clients scroll this list while agents
    write to it: an offset names a position, so datasets created between two
    page reads shift every later page and the reader silently skips exactly as
    many rows as were created. It also lets a client refresh the newest page
    without re-reading the pages below it.
    """
    workspace_id = context.workspace_id
    try:
        after = decode_keyset_cursor(cursor)
    except ValueError as exc:
        # Refusing beats serving the first page for a request for the fifth,
        # which would append duplicates to whatever the client already holds.
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        # SQL-paginated with source/structure pushed into the query. Filtering in
        # SQL keeps pagination correct — filtering in Python after a paged fetch
        # would yield fewer than `limit` rows per page.
        page, next_key = await datastore.list_keyset(
            workspace_id,
            limit=limit,
            after=after,
            source=source,
            structure=structure,
        )

        return PaginatedResponse[ObjectResponse](
            items=[_to_response(ds) for ds in page],
            next_cursor=encode_keyset_cursor(next_key) if next_key else None,
            has_more=next_key is not None,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception(f"Error listing objects for workspace {workspace_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list objects",
        )


@router.post(
    "/object",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def create_object(
    context: RequestContextDep,
    request: ObjectCreateRequest,
    datastore: DatastoreDep,
    warden: WardenClientDep,
) -> ObjectResponse:
    """Create a new workspace object."""
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, request.id, "write")

    try:
        if (
            request.content is not None
            or request.structure == DataStructure.UNSTRUCTURED
        ):
            meta = await datastore.put_document(
                workspace_id=workspace_id,
                document_id=request.id,
                source=request.source,
                content=request.content or "",
                title=request.title or request.id,
                description=request.description or "",
                mime_type=request.mime_type,
                language=request.language,
            )
            return _to_response(meta)

        obj = await datastore.put(
            workspace_id=workspace_id,
            dataset_id=request.id,
            source=request.source,
            data=request.data,
            title=request.title,
            description=request.description,
            dimensions=request.dimensions,
        )
        return _to_response(obj.meta)
    except HTTPException:
        raise
    except Exception:
        logger.exception(f"Error creating object {request.id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create object",
        )


@router.post(
    "/object/register",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("write"))],
)
async def register_object(
    context: RequestContextDep,
    request: ObjectRegisterRequest,
    datastore: DatastoreDep,
    warden: WardenClientDep,
) -> ObjectResponse:
    """Register an object that already exists in S3."""
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, request.id, "write")
    require_workspace_location(
        request.location,
        expected_bucket=datastore.handler.bucket,
        data_prefix=datastore.handler.prefix,
        workspace_id=workspace_id,
    )

    try:
        dimensions = merge_flat_tabular(
            request.dimensions, request.columns, request.identity_column
        )

        meta = await datastore.register_external(
            workspace_id=workspace_id,
            dataset_id=request.id,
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
        logger.exception("Error registering object")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to register object",
        )


@router.get("/object/{object_id}")
async def get_object(
    context: RequestContextDep,
    datastore: DatastoreDep,
    warden: WardenClientDep,
    object_id: str = Path(..., description="Object identifier"),
) -> ObjectResponse:
    """Get metadata for a specific workspace object."""
    workspace_id = context.workspace_id

    try:
        meta = await datastore.get_meta_hydrated(workspace_id, object_id)

        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Object {object_id} not found",
            )

        await require_dataset_grant(warden, context, object_id, "read")

        return _to_response(meta)
    except HTTPException:
        raise
    except Exception:
        logger.exception(f"Error getting object {object_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get object",
        )


@router.get("/object/{object_id}/data")
async def get_object_data(
    context: RequestContextDep,
    datastore: DatastoreDep,
    duckdb_pool: DuckDBPoolDep,
    warden: WardenClientDep,
    object_id: str = Path(..., description="Object identifier"),
    limit: int = Query(default=10_000, ge=1, le=10_000),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Get the data content of a workspace object."""
    workspace_id = context.workspace_id

    try:
        meta = await datastore.get_meta(workspace_id, object_id)

        if not meta:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Object {object_id} not found",
            )

        await require_dataset_grant(warden, context, object_id, "read")

        if meta.data_expired:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Object {object_id} has expired",
            )

        reject_blob_content(object_id, meta)

        if meta.structure == DataStructure.UNSTRUCTURED:
            content = await datastore.get_document_content(workspace_id, object_id)
            return {
                "object_id": object_id,
                "structure": meta.structure.value,
                "data": {"content": content},
            }

        if not meta.location:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Object {object_id} has no location",
            )

        read_expr = require_workspace_read_expr(
            meta,
            expected_bucket=datastore.handler.bucket,
            data_prefix=datastore.handler.prefix,
        )

        # ``is_spatial`` is also true for an object whose coordinates are plain
        # numeric columns, and for one that only records the bounds it queried.
        # Reading geometry from those binder-errors, which reaches the caller as
        # a 500 — so within the spatial branch, what the SQL selects follows the
        # live schema rather than the claim. A non-spatial object skips the probe
        # entirely, as the sibling dataset route does.
        geom_expr = (
            await geom_parse_expr(
                duckdb_pool, read_expr, workspace_id=meta.workspace_id
            )
            if meta.is_spatial
            else None
        )
        if geom_expr is not None:
            query = (
                f"SELECT * EXCLUDE (geometry), "
                f"ST_AsGeoJSON({geom_expr}) as geometry "
                f"FROM {read_expr} LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, geom_expr from geom_parse_expr wraps the hardcoded "geometry", limit/offset are validated ints
            )
        else:
            query = (
                f"SELECT * FROM {read_expr} "
                f"LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, limit/offset are validated ints
            )
        result = await duckdb_pool.query(
            sql=query,
            result_type=DuckDBResultTypes.PANDAS,
            workspace_id=meta.workspace_id,
        )

        if meta.is_spatial:
            # A spatial object without geometry carries its coordinates in
            # columns; the shared builder synthesizes a point per row from them,
            # so the response shape still matches the reported is_spatial.
            data = rows_to_feature_collection(
                result, meta, has_geom=geom_expr is not None, offset=offset
            )
        else:
            data = [
                {k: to_json_serializable(v) for k, v in row.items()}
                for row in result.to_dict(orient="records")
            ]

        row_count = len(result)
        return {
            "object_id": object_id,
            "structure": meta.structure.value,
            "is_spatial": meta.is_spatial,
            "data": data,
            "pagination": {
                "limit": limit,
                "offset": offset,
                "count": row_count,
                "has_more": row_count == limit,
            },
        }
    except HTTPException:
        raise
    except ScopedStorageUnavailableError as e:
        raise storage_unavailable(e) from e
    except Exception:
        logger.exception(f"Error getting data for object {object_id}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get object data",
        )


@router.get("/object/{object_id}/data/arrow")
async def get_object_data_arrow(
    context: RequestContextDep,
    datastore: DatastoreDep,
    duckdb_pool: DuckDBPoolDep,
    warden: WardenClientDep,
    object_id: str = Path(..., description="Object identifier"),
    limit: int = Query(default=500_000, ge=1, le=500_000),
    offset: int = Query(default=0, ge=0),
) -> Response:
    """Get object data as Apache Arrow IPC stream."""
    workspace_id = context.workspace_id

    meta = await datastore.get_meta(workspace_id, object_id)

    if not meta:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Object {object_id} not found",
        )

    await require_dataset_grant(warden, context, object_id, "read")

    if meta.data_expired:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Object {object_id} has expired",
        )

    if not meta.location:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Object {object_id} has no data location",
        )

    read_expr = require_workspace_read_expr(
        meta,
        expected_bucket=datastore.handler.bucket,
        data_prefix=datastore.handler.prefix,
    )

    # Same live-schema gate as the JSON path: a spatial object whose coordinates
    # are columns has no geometry for ST_Centroid to read.
    geom_expr = (
        await geom_parse_expr(duckdb_pool, read_expr, workspace_id=meta.workspace_id)
        if meta.is_spatial
        else None
    )
    if geom_expr is not None:
        query = (
            f"SELECT * EXCLUDE (geometry), "
            f"ST_X(ST_Centroid({geom_expr})) as __longitude, "
            f"ST_Y(ST_Centroid({geom_expr})) as __latitude, "
            f"ST_AsGeoJSON({geom_expr}) as __geometry_json "
            f"FROM {read_expr} LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, geom_expr from geom_parse_expr wraps the hardcoded "geometry", limit/offset are validated ints
        )
    else:
        query = (
            f"SELECT * FROM {read_expr} "
            f"LIMIT {limit} OFFSET {offset}"  # nosec B608 -- read_expr from workspace_read_expr, limit/offset are validated ints
        )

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
            "X-Dataset-Structure": (meta.structure.value if meta.structure else ""),
        },
    )


@router.get("/object/{object_id}/download")
async def get_object_download_url(
    context: RequestContextDep,
    datastore: DatastoreDep,
    downloads: DownloadServiceDep,
    warden: WardenClientDep,
    object_id: str = Path(..., description="Object identifier"),
) -> DownloadUrlResponse:
    """Mint a presigned URL for downloading an object's raw bytes.

    Sibling of ``GET /datasets/{id}/download``; both delegate to the same
    builder so the refusal contract cannot drift between them.
    """
    meta = await datastore.get_meta(context.workspace_id, object_id)

    if not meta:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Object {object_id} not found",
        )

    await require_dataset_grant(warden, context, object_id, "read")

    return await build_download_url(object_id, meta, downloads)


@router.get("/object/{object_id}/schema")
async def get_object_schema(
    context: RequestContextDep,
    datastore: DatastoreDep,
    duckdb_pool: DuckDBPoolDep,
    warden: WardenClientDep,
    object_id: str = Path(..., description="Object identifier"),
) -> dict[str, Any]:
    """Get the schema (columns and types) for an object."""
    workspace_id = context.workspace_id

    meta = await datastore.get_meta(workspace_id, object_id)

    if not meta:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Object {object_id} not found",
        )

    await require_dataset_grant(warden, context, object_id, "read")

    if meta.data_expired:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Object {object_id} has expired",
        )

    if not meta.location:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Object {object_id} has no data location",
        )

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

    columns = []
    geometry_column = None
    for _, row in result.iterrows():
        col_name = str(row["column_name"])
        col_type = str(row["column_type"])
        if "GEOMETRY" in col_type.upper() or col_name.lower() == "geometry":
            geometry_column = col_name
        columns.append({
            "name": col_name,
            "type": col_type,
            "nullable": str(row.get("null", "YES")) == "YES",
        })

    return {
        "object_id": object_id,
        "workspace_id": workspace_id,
        "columns": columns,
        "geometry_column": geometry_column,
    }


@router.patch("/object/{object_id}", dependencies=[Depends(require_scope("write"))])
async def patch_object(
    context: RequestContextDep,
    request: ObjectPatchRequest,
    datastore: DatastoreDep,
    warden: WardenClientDep,
    object_id: str = Path(..., description="Object identifier"),
) -> ObjectResponse:
    """Update a workspace object (annotations, dimensions, status)."""
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, object_id, "write")

    meta = await datastore.get_meta(workspace_id, object_id)
    if not meta:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Object {object_id} not found",
        )

    if request.annotations is not None:
        mutable_names = ", ".join(
            sorted(ns.value for ns in AnnotationNamespace.mutable())
        )
        patches = []
        for ann in request.annotations:
            key = ann.get("key", "")
            value = ann.get("value")
            if not AnnotationNamespace.is_mutable(key):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=(
                        f"Annotation key '{key}' is in an immutable "
                        f"namespace. Mutable namespaces: {mutable_names}"
                    ),
                )
            patches.append(AnnotationPatch(key=key, value=value))
        meta = await datastore.merge_annotations(workspace_id, object_id, patches)

    if request.dimensions is not None:
        try:
            meta = await datastore.update_dimensions(
                workspace_id, object_id, request.dimensions
            )
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(e),
            )

    if request.status is not None:
        update = DatasetStatusUpdate(
            status=request.status,
            progress=request.progress or 0.0,
            progress_message=request.progress_message,
        )
        await datastore.update_status(workspace_id, object_id, update)
        meta = await datastore.get_meta(workspace_id, object_id)

    if not meta:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Object {object_id} not found after update",
        )

    return _to_response(meta)


@router.delete("/object/{object_id}", dependencies=[Depends(require_scope("write"))])
async def delete_object(
    context: RequestContextDep,
    datastore: DatastoreDep,
    warden: WardenClientDep,
    object_id: str = Path(..., description="Object identifier"),
) -> dict[str, str]:
    """Soft delete a workspace object."""
    workspace_id = context.workspace_id
    await require_dataset_grant(warden, context, object_id, "write")

    deleted = await datastore.delete(workspace_id, object_id)

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Object {object_id} not found",
        )

    return {"status": "deleted", "object_id": object_id}


@router.post("/object/search", dependencies=[Depends(require_scope("read"))])
async def search_objects(
    context: RequestContextDep,
    request: ObjectSearchRequest,
    datastore: DatastoreDep,
) -> PaginatedResponse[ObjectSearchResult]:
    """Full-text search across workspace objects."""
    workspace_ids = [context.workspace_id]
    offset = decode_cursor(request.cursor)

    try:
        metadata_store = datastore.metadata
        results = await metadata_store.search_datasets(
            workspace_ids=workspace_ids,
            query=request.query,
            dataset_type=request.structure,
            source=request.source,
            limit=request.limit + 1,
            offset=offset,
        )

        has_more = len(results) > request.limit
        paginated = results[: request.limit]
        next_cursor = encode_cursor(offset + request.limit) if has_more else None

        items = [
            ObjectSearchResult(
                object=_to_response(meta),
                relevance_score=score,
            )
            for meta, score in paginated
        ]

        return PaginatedResponse[ObjectSearchResult](
            items=items,
            next_cursor=next_cursor,
            has_more=has_more,
        )
    except Exception:
        logger.exception("Error searching objects")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to search objects",
        )
