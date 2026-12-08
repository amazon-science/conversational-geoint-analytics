"""Xylem Gateway MCP Server.

This module provides the primary MCP interface for the Xylem platform.

MCP is the primary interface for LLM agents and tool invocation. REST API
endpoints (in fangorn.xylem.api.routes.gateway) serve as a secondary interface for
non-MCP clients such as UIs and external integrations.

Built-in Metadata Tools:
- ListWorkspaceDatasets: List available datasets in a workspace
- GetDatasetSchema: Inspect dataset structure
- SearchDatasets: Full-text search in the current workspace
- ResolveCitations: Validate block ids against a chunk dataset for citation

Discovery Tools:
- SearchTools: Search for tools across registered MCP servers
- ListRegisteredServers: List all registered MCP servers

Passthrough Tools:
- Dynamically registered from external MCP servers (Roots ESRI, OGC, etc.)
- Clients call passthrough tools directly by their qualified name

The server is created via create_mcp_app() and mounted in FastAPI,
sharing resources managed by XylemResources.

"""

import json
from textwrap import dedent
from traceback import format_exception
from typing import Annotated

from mcp import types
from mcp.server.fastmcp import Context
from pydantic import Field

from fangorn.heartwood.aws import workspace_s3_client
from fangorn.heartwood.duckdb import (
    CTEQueryService,
    get_hive_partition_keys,
    sql_quote,
)
from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.heartwood.exceptions import ErrorCode, ScopedStorageUnavailableError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import (
    LAYER_ACTION_PARAMETERS,
    MAP_LAYER_STYLES,
    FangornMCP,
    MCPServerSettings,
    color_field_rejection,
    label_field_rejection,
    layer_action_rejection,
    layer_style_rejection,
    require_request_context,
)
from fangorn.heartwood.mcp.server import (
    get_logging_context,
)
from fangorn.heartwood.models.dimensions import Dimensions, TabularInfo
from fangorn.heartwood.models.workspace_object import WorkspaceRef
from fangorn.heartwood.utils.constants import INTROSPECTION_SERVER_ID
from fangorn.heartwood.utils.context import RequestContext
from fangorn.warden.client import WardenClient
from fangorn.xylem.api.mcp.presenter import DatasetPresenter
from fangorn.xylem.application.use_cases.citations import resolve_citations
from fangorn.xylem.application.use_cases.ui_actions import (
    OPEN_DOCUMENT_ACTION,
    validate_open_document,
)
from fangorn.xylem.domain.exceptions import (
    CitationResolutionError,
    ObjectLocationDeniedException,
)
from fangorn.xylem.domain.interfaces import WorkspaceMetadataStore
from fangorn.xylem.domain.models import CitationLimits
from fangorn.xylem.domain.services import (
    GatewayService,
    ObjectCatalogueService,
    workspace_read_expr,
)
from fangorn.xylem.infrastructure.mcp import PassthroughToolManager

_READ = types.ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
_UI_WRITE = types.ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
)


async def _find_sample_file(
    location: str,
    expected_bucket: str | None = None,
    *,
    workspace_id: str,
) -> str | None:
    """Find one sample parquet file from a hive-partitioned S3 location.

    Parses the S3 URI to extract bucket and prefix, then uses S3 ListObjectsV2
    with MaxKeys to find a single parquet file without listing the entire tree.

    Args:
        location: The dataset's scope-checked stored location.
        expected_bucket: Refuse a location in any other bucket.
        workspace_id: The workspace that owns the dataset; the listing signs
            with its read credentials.

    Returns:
        The full ``s3://`` URI of a sample file, or None.

    Raises:
        ScopedStorageUnavailableError: If scoped credentials are on and the
            workspace's cannot be issued.
    """
    if not location.startswith("s3://"):
        return None
    path = location[5:]  # strip s3://
    bucket, _, key_pattern = path.partition("/")
    if not bucket or not key_pattern:
        return None

    if expected_bucket and bucket != expected_bucket:
        logger.warning(
            "Sample file lookup denied: bucket mismatch",
            location=location,
            expected_bucket=expected_bucket,
        )
        return None

    # Get the static prefix before the first wildcard
    prefix_parts = []
    for part in key_pattern.split("/"):
        if "*" in part:
            break
        prefix_parts.append(part)
    prefix = "/".join(prefix_parts) + "/" if prefix_parts else ""

    try:
        async with workspace_s3_client(workspace_id) as s3:
            resp = await s3.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=20)
            for obj in resp.get("Contents", []):
                if obj["Key"].endswith(".parquet"):
                    return f"s3://{bucket}/{obj['Key']}"
    except ScopedStorageUnavailableError:
        raise
    except Exception:
        logger.debug(f"S3 sample file lookup failed for {location}", exc_info=True)

    return None


# Load configuration from environment variables (used for standalone mode)
mcp_config = MCPServerSettings()


def _register_analytic_tools(mcp_app: FangornMCP) -> None:
    """Register the workspace metadata tools on the provided app instance.

    Note: RunSQLQuery lives in the roots-platform-analytics worker, for compute isolation.

    Args:
        mcp_app: The FangornMCP app instance to register tools on
    """
    presenter = DatasetPresenter()

    @mcp_app.tool(
        name="ListWorkspaceDatasets",
        annotations=_READ,
        description=dedent(
            """
            List datasets and plans available in the current workspace.
            Use this tool to discover what data is available before running queries,
            or to find saved plans created by Aspen.

            By default returns the 20 most recent datasets as compact summaries
            (id, title, type, size) suitable for discovery. Use GetDatasetSchema
            for full column/type details.

            Set compact=False for full metadata including columns and dimensions.
            Use limit/offset to paginate through large workspaces, or
            SearchDatasets to find specific datasets by keyword.

            Plans are workspace objects with a plan dimension. Use this tool to list
            and retrieve plans — Aspen handles creation, xylem handles the catalogue.
            """
        ),
    )
    async def list_workspace_datasets(
        ctx: Context,
        compact: Annotated[
            bool,
            Field(
                default=True,
                description="Return compact summaries (id, title, type, size). Set False for full metadata including columns and dimensions.",
            ),
        ] = True,
        limit: Annotated[
            int,
            Field(
                default=20,
                ge=1,
                le=100,
                description="Maximum number of datasets to return. Defaults to 20.",
            ),
        ] = 20,
        offset: Annotated[
            int,
            Field(
                default=0,
                ge=0,
                description="Number of datasets to skip (for pagination). Datasets are sorted by most recent first.",
            ),
        ] = 0,
    ):
        try:
            with logger.contextualize(**get_logging_context(ctx)):
                try:
                    request_context = require_request_context()
                    workspace_id = request_context.workspace_id
                except Exception:
                    mcp_app.raise_tool_error(
                        "No workspace context available. Authentication required.",
                        ErrorCode.AUTH_REQUIRED,
                    )

                logger.trace(f"Listing datasets in workspace {workspace_id}")
                datastore: ObjectCatalogueService = mcp_app.state.datastore

                # Paginate in SQL (ORDER BY created_at DESC in the store) with a
                # separate count query. Slicing in Python here would fetch and
                # deserialize every dataset in the workspace on every call.
                total = await datastore.count(workspace_id)
                datasets = await datastore.list(
                    workspace_id, limit=limit, offset=offset
                )

                if total == 0:
                    return [
                        types.TextContent(
                            type="text",
                            text="No datasets found in the current workspace",
                            annotations=types.Annotations(audience=["assistant"]),
                        )
                    ]

                if compact:
                    text = presenter.to_json(datasets, total=total, offset=offset)
                    return [
                        types.TextContent(
                            type="text",
                            text=text,
                            annotations=types.Annotations(audience=["assistant"]),
                        )
                    ]

                streaming_schemas = await datastore.get_streaming_schemas(datasets)
                result = presenter.to_string(
                    datasets, streaming_schemas, total=total, offset=offset
                )

                return [
                    types.TextContent(
                        type="text",
                        text=result,
                        annotations=types.Annotations(audience=["assistant"]),
                    )
                ]
        except Exception as e:
            logger.exception(format_exception(e))
            raise e

    @mcp_app.tool(
        name="GetDatasetSchema",
        annotations=_READ,
        description=dedent(
            """
            Get the schema (column names and types) of a dataset.

            Use this to inspect dataset structure before writing SQL queries.
            Returns the column names, types, and the SQL table_name to use.

            Workflow:
            1. Call xylem-workspace_ListWorkspaceDatasets to get dataset IDs
            2. Call xylem-workspace_GetDatasetSchema for each dataset you need to query
            3. Pass the dataset id(s) to roots-platform-analytics_RunSQLQuery and use the
               table_name in your SQL FROM clause

            Note: Some datasets may be empty (no data returned from source).
            These will return metadata but no schema. Check the status field.
            """
        ),
    )
    async def get_dataset_schema(
        ctx: Context,
        dataset_id: str = Field(
            description="The dataset ID from ListWorkspaceDatasets."
        ),
    ):
        with logger.contextualize(**get_logging_context(ctx)):
            try:
                request_context = require_request_context()
                workspace_id = request_context.workspace_id
            except Exception:
                mcp_app.raise_tool_error(
                    "No workspace context available. Authentication required.",
                    ErrorCode.AUTH_REQUIRED,
                )

            logger.trace(
                f"Getting schema for dataset {dataset_id} in workspace {workspace_id}"
            )
            datastore: ObjectCatalogueService = mcp_app.state.datastore

            try:
                ds_meta = await datastore.get_meta_hydrated(workspace_id, dataset_id)
            except Exception as e:
                logger.warning(f"Failed to fetch dataset metadata: {e}")
                mcp_app.raise_tool_error(
                    f"Failed to retrieve dataset '{dataset_id}': {e}",
                    ErrorCode.SERVICE_UNAVAILABLE,
                )

            if ds_meta is None:
                mcp_app.raise_tool_error(
                    f"Dataset '{dataset_id}' not found in workspace. "
                    "Use ListWorkspaceDatasets to see available datasets.",
                    ErrorCode.DATASET_NOT_FOUND,
                )

            if not ds_meta.is_queryable:
                mcp_app.raise_tool_error(
                    f"Dataset '{dataset_id}' is type '{ds_meta.structure.value}' "
                    "which is not tabular and has no schema. "
                    "Only tabular and spatial datasets have schemas.",
                    ErrorCode.VALIDATION_ERROR,
                )

            if ds_meta.status == DatasetStatus.PENDING:
                return [
                    types.TextContent(
                        type="text",
                        text=f"Dataset '{dataset_id}' is still being processed "
                        f"(status: {ds_meta.status.value}, progress: {ds_meta.progress:.0%}). "
                        "Please wait for processing to complete.",
                        annotations=types.Annotations(audience=["assistant"]),
                    )
                ]

            if ds_meta.status == DatasetStatus.FAILED:
                error_msg = ds_meta.error_message or "Unknown error"
                return [
                    types.TextContent(
                        type="text",
                        text=f"Dataset '{dataset_id}' failed to process: {error_msg}. "
                        "This dataset cannot be queried.",
                        annotations=types.Annotations(audience=["assistant"]),
                    )
                ]

            if not ds_meta.location:
                # Registered but no data written (e.g. empty query result).
                table_name = getattr(ds_meta, "table_name", dataset_id)
                return [
                    types.TextContent(
                        type="text",
                        text=f"Dataset '{dataset_id}' exists but contains no data "
                        f"(size: {ds_meta.size or 0} records). "
                        "The source query returned empty results. "
                        "This dataset cannot be used in SQL queries.\n\n"
                        f"Dataset: {ds_meta.title or dataset_id}\n"
                        f"Status: {ds_meta.status.value}\n"
                        f"Source: {ds_meta.source or 'unknown'}",
                        annotations=types.Annotations(audience=["assistant"]),
                    ),
                    # Structured output too, so the shape stays consistent.
                    types.TextContent(
                        type="text",
                        text=json.dumps({
                            "dataset_id": dataset_id,
                            "table_name": table_name,
                            "title": ds_meta.title or dataset_id,
                            "status": ds_meta.status.value,
                            "size": ds_meta.size or 0,
                            "error": "empty_dataset",
                        }),
                        annotations=types.Annotations(audience=["user"]),
                    ),
                ]

            # Validate location is a valid path (not "None" string or empty)
            location = ds_meta.location.strip() if ds_meta.location else ""
            if not location or location.lower() == "none":
                logger.warning(
                    f"Dataset {dataset_id} has invalid location: '{ds_meta.location}'"
                )
                return [
                    types.TextContent(
                        type="text",
                        text=f"Dataset '{dataset_id}' has an invalid storage location. "
                        "This may indicate a data ingestion error. "
                        "Please try re-fetching the data from the source.",
                        annotations=types.Annotations(audience=["assistant"]),
                    )
                ]

            # Query schema from DuckDB. For hive-partitioned datasets with
            # many files, we sample ONE file via S3 list to avoid a full glob
            # that would time out (e.g., 140K files in large AIS datasets).
            table_name = getattr(ds_meta, "table_name", dataset_id)
            try:
                # Scope-check the stored location before anything reads it,
                # including the S3 listing that picks a hive sample file.
                rp = workspace_read_expr(
                    ds_meta,
                    expected_bucket=datastore.handler.bucket,
                    data_prefix=datastore.handler.prefix,
                )
                hive_keys = get_hive_partition_keys(location)
                if hive_keys:
                    sample_path = await _find_sample_file(
                        location,
                        expected_bucket=datastore.handler.bucket,
                        workspace_id=ds_meta.workspace_id,
                    )
                    if sample_path:
                        rp = f"read_parquet('{sql_quote(sample_path)}')"

                df = await datastore.query_service.pool.query(
                    f"DESCRIBE SELECT * FROM {rp}",  # nosec B608 -- rp from workspace_read_expr or S3 API
                    workspace_id=ds_meta.workspace_id,
                )

                # Append hive partition columns that aren't in the parquet file
                if hive_keys:
                    import pandas as pd  # noqa: PLC0415

                    existing_cols = set(df["column_name"].str.lower())
                    extra_rows = []
                    for key in hive_keys:
                        if key.lower() not in existing_cols:
                            extra_rows.append({
                                "column_name": key,
                                "column_type": "VARCHAR",
                                "null": "YES",
                                "key": None,
                                "default": None,
                                "extra": "hive partition",
                            })
                    if extra_rows:
                        df = pd.concat(
                            [df, pd.DataFrame(extra_rows)], ignore_index=True
                        )

                schema_table = df.to_string() if hasattr(df, "to_string") else str(df)
            except ScopedStorageUnavailableError as e:
                mcp_app.raise_tool_error(str(e), e.error_code)
            except ObjectLocationDeniedException as e:
                logger.warning(f"Refused schema read for {dataset_id}: {e}")
                mcp_app.raise_tool_error(
                    f"Dataset '{dataset_id}' cannot be read: {e}",
                    ErrorCode.PERMISSION_DENIED,
                )
            except Exception as e:
                logger.error(f"Failed to query schema for {dataset_id}: {e}")
                code, message = presenter.classify_schema_error(dataset_id, e)
                mcp_app.raise_tool_error(message, code)

            columns = []
            if hasattr(df, "iterrows"):
                for _, row in df.iterrows():
                    columns.append({
                        "name": str(row.get("column_name", "")),
                        "type": str(row.get("column_type", "")),
                    })

            # Only DECLARED coordinate columns are surfaced. The hint tells the
            # agent to build ST_Point(lon, lat) from them, so a guess off the
            # column names would send it plotting whatever happened to be called
            # ``lat`` — the dataset's own dimension is the only authority.
            _sp_dim = (
                ds_meta.dimensions.spatial
                if ds_meta.dimensions and ds_meta.dimensions.spatial
                else None
            )
            lat_col = _sp_dim.latitude_column if _sp_dim else None
            lon_col = _sp_dim.longitude_column if _sp_dim else None

            # Re-form the tabular axis against the live DESCRIBE — schema
            # always wins; identity survives only when its column is present.
            ref_dims = (
                ds_meta.dimensions.model_copy(deep=True)
                if ds_meta.dimensions
                else Dimensions()
            )
            if columns:
                live_names = {c["name"] for c in columns}
                identity = (
                    ref_dims.tabular.surviving_identity(live_names)
                    if ref_dims.tabular
                    else None
                )
                ref_dims.tabular = TabularInfo(
                    columns=columns, identity_column=identity
                )

            ref = WorkspaceRef.from_metadata(
                dataset_id=dataset_id,
                structure=(
                    getattr(ds_meta, "structure", None) or DataStructure.STRUCTURED
                ),
                mime_type=(
                    getattr(ds_meta, "mime_type", None)
                    or "application/vnd.apache.parquet"
                ),
                table_format=getattr(ds_meta, "table_format", None),
                title=ds_meta.title or dataset_id,
                table_name=table_name,
                dimensions=ref_dims,
                annotations=getattr(ds_meta, "annotations", None),
            )

            result = presenter.schema_to_string(
                ds_meta=ds_meta,
                dataset_id=dataset_id,
                table_name=table_name,
                schema_table=schema_table,
                lat_col=lat_col,
                lon_col=lon_col,
            )

            return [
                types.TextContent(
                    type="text",
                    text=result,
                    annotations=types.Annotations(audience=["assistant"]),
                ),
                types.TextContent(
                    type="text",
                    text=ref.model_dump_json(),
                    annotations=types.Annotations(audience=["user"]),
                ),
            ]

    @mcp_app.tool(
        name="SearchDatasets",
        annotations=_READ,
        description=dedent(
            """
            Search for datasets by keyword in the current workspace.
            Use this to discover relevant data before querying or analyzing it.
            Returns matching datasets with relevance scores.

            Without a query, lists all available datasets sorted by recency.
            With a query, uses full-text search to find matching datasets.

            Examples:
            - Find conflict data: query="conflict events"
            - Find population data: query="population baseline"
            - List all spatial data: type="SPATIAL"
            - Browse all datasets: (no query)
            """
        ),
    )
    async def search_datasets(
        ctx: Context,
        query: Annotated[
            str | None,
            Field(description="Search keywords to find relevant datasets."),
        ] = None,
        type: Annotated[
            str | None,
            Field(description="Filter by type: SPATIAL or TABULAR."),
        ] = None,
        source: Annotated[
            str | None,
            Field(description="Filter by data source."),
        ] = None,
        limit: int = Field(default=10, ge=1, le=50, description="Maximum results"),
        compact: Annotated[
            bool,
            Field(
                default=True,
                description="Return structured JSON matches (id, title, "
                "relevance) a caller can index directly. Set False for a "
                "human-readable markdown listing.",
            ),
        ] = True,
    ) -> list[types.TextContent]:
        """Search for datasets in the current workspace."""
        with logger.contextualize(**get_logging_context(ctx)):
            try:
                request_context = require_request_context()
            except Exception:
                mcp_app.raise_tool_error(
                    "No workspace context available. Authentication required.",
                    ErrorCode.AUTH_REQUIRED,
                )

            # The caller's own workspace only: data crosses workspaces only by
            # copy.
            workspace_ids = [request_context.workspace_id]

            metadata_store: WorkspaceMetadataStore = mcp_app.state.metadata_store

            try:
                results = await metadata_store.search_datasets(
                    workspace_ids=workspace_ids,
                    query=query,
                    dataset_type=type,
                    source=source,
                    limit=limit + 1,
                )
                # One extra row says whether the page is everything, without a
                # second count query.
                has_more = len(results) > limit
                results = results[:limit]

            except Exception as e:
                logger.exception(f"Error searching datasets: {e}")
                mcp_app.raise_tool_error(
                    f"Error searching datasets: {e}",
                    ErrorCode.SERVICE_UNAVAILABLE,
                )

            try:
                if not results:
                    # Structured empty result when compact, so a caller gets an
                    # empty list (results["datasets"] == []) rather than prose
                    # it has to string-match to detect "none".
                    empty = (
                        presenter.search_to_json(
                            [], query, request_context.workspace_id
                        )
                        if compact
                        else f"No datasets found matching: {query or '(all)'}"
                    )
                    return [
                        types.TextContent(
                            type="text",
                            text=empty,
                            annotations=types.Annotations(audience=["assistant"]),
                        )
                    ]

                # Default to structured JSON so a programmatic caller (the
                # code-native SDK's workspace.find, CEDAR) can index matches
                # directly; prose only when a human/UI asks (compact=False).
                # Mirrors ListWorkspaceDatasets.
                if compact:
                    result_text = presenter.search_to_json(
                        results,
                        query,
                        request_context.workspace_id,
                        has_more=has_more,
                    )
                else:
                    result_text = presenter.search_to_string(
                        results,
                        query,
                        request_context.workspace_id,
                        has_more=has_more,
                    )

                return [
                    types.TextContent(
                        type="text",
                        text=result_text,
                        annotations=types.Annotations(audience=["assistant"]),
                    )
                ]

            except Exception as e:
                logger.exception(f"Error searching datasets: {e}")
                mcp_app.raise_tool_error(
                    f"Error searching datasets: {e}",
                    ErrorCode.INVOCATION_ERROR,
                )


def _register_discovery_tools(mcp_app: FangornMCP) -> None:
    """Register the SearchTools and ListRegisteredServers discovery tools.

    Args:
        mcp_app: The FangornMCP app instance to register tools on
    """

    @mcp_app.tool(
        name="SearchTools",
        annotations=_READ,
        description=dedent(
            """
            Search for available tools across all registered MCP servers.
            Use this to discover tools that can help accomplish analytical tasks.
            Returns tool names, descriptions, and which server provides them.

            Uses full-text search with relevance ranking. Results are ordered by
            how well they match the query.

            By default, all tools are globally accessible. Use server_id to filter
            to a specific server, or tool_group for access control filtering.

            Examples:
            - Search for hurricane tools: query="hurricane"
            - Search within a server: query="earthquake", server_id="roots-geospatial-esri-1"
            - List all tools from a server: server_id="roots-geospatial-ogc-noaa"
            - Filter by tool group: tool_group="data-layers"
            """
        ),
    )
    async def search_tools(
        ctx: Context,
        query: Annotated[
            str | None, Field(description="Search keywords to find relevant tools.")
        ] = None,
        server_id: Annotated[
            str | None, Field(description="Filter to a specific server ID.")
        ] = None,
        tool_group: Annotated[
            str | None, Field(description="Optional tool group filter.")
        ] = None,
        limit: int = Field(
            default=10, ge=1, le=50, description="Maximum results to return"
        ),
    ) -> list[types.TextContent]:
        """Search for tools by capability."""
        with logger.contextualize(**get_logging_context(ctx)):
            logger.debug(
                f"SearchTools called with query={query}, server_id={server_id}, "
                f"tool_group={tool_group}"
            )

            # Workspace-scope the search so a caller only discovers globally
            # visible tools (workspace_id IS NULL) plus tools scoped to their
            # own workspace. Without this, workspace-scoped capability tools
            # every workspace's discovery — the same isolation the ListTools
            # middleware and ListWorkspaceDatasets/SearchDatasets already
            # enforce. Fail CLOSED on a missing context, exactly like those
            # sibling handlers: passing workspace_id=None means "admin view =
            # all workspaces" to the registry, which would reintroduce the very
            # leak this scoping exists to prevent. require_request_context()'s
            # contract is to fail explicitly rather than proceed with defaults.
            try:
                workspace_id = require_request_context().workspace_id
            except Exception:
                mcp_app.raise_tool_error(
                    "No workspace context available. Authentication required.",
                    ErrorCode.AUTH_REQUIRED,
                )

            gateway_service: GatewayService = mcp_app.state.registry_service

            try:
                results = await gateway_service.search_tools(
                    query=query,
                    server_id=server_id,
                    tool_group=tool_group,
                    workspace_id=workspace_id,
                    limit=limit + 1,
                )
                # One extra row says whether the page is everything.
                has_more = len(results) > limit
                results = results[:limit]

            except Exception as e:
                logger.exception(f"Error searching tools: {e}")
                mcp_app.raise_tool_error(
                    f"Error searching tools: {e}",
                    ErrorCode.SERVICE_UNAVAILABLE,
                )

            try:
                if not results:
                    return [
                        types.TextContent(
                            type="text",
                            text=f"No tools found matching query: {query or '(all)'}",
                            annotations=types.Annotations(audience=["assistant"]),
                        )
                    ]

                formatted_results = []
                for r in results:
                    # Qualified name is already MCP-compliant: server_id.tool_name
                    mcp_tool_name = r.tool.qualified_name
                    parts = [
                        f"- **{mcp_tool_name}**",
                        f"  Description: {r.tool.description or 'No description'}",
                        f"  Server: {r.server.name} ({r.server.health_status.value})",
                    ]
                    if r.tool.input_schema and r.tool.input_schema.get("properties"):
                        props = r.tool.input_schema["properties"]
                        param_strs = []
                        for pname, pdef in props.items():
                            ptype = pdef.get("type", "any")
                            pdesc = pdef.get("description", "")
                            required = pname in r.tool.input_schema.get("required", [])
                            req_marker = " (required)" if required else ""
                            param_strs.append(
                                f"    - {pname}: {ptype}{req_marker}"
                                + (f" — {pdesc}" if pdesc else "")
                            )
                        parts.append("  Parameters:\n" + "\n".join(param_strs))
                    if r.tool.output_schema:
                        parts.append(
                            f"  Output schema: {json.dumps(r.tool.output_schema, indent=None)}"
                        )
                    if r.tool.capabilities:
                        parts.append(
                            f"  Capabilities: {', '.join(r.tool.capabilities)}"
                        )
                    formatted_results.append("\n".join(parts))

                query_display = query or "(all)"
                result_text = (
                    f"Found {len(results)} tool(s) matching '{query_display}':\n\n"
                    + "\n\n".join(formatted_results)
                )
                if has_more:
                    result_text += (
                        f"\n\nShowing the first {len(results)}; more tools match. "
                        "Narrow the query or raise limit."
                    )

                return [
                    types.TextContent(
                        type="text",
                        text=result_text,
                        annotations=types.Annotations(audience=["assistant"]),
                    )
                ]

            except Exception as e:
                logger.exception(f"Error searching tools: {e}")
                mcp_app.raise_tool_error(
                    f"Error searching tools: {e}",
                    ErrorCode.INVOCATION_ERROR,
                )

    @mcp_app.tool(
        name="ListRegisteredServers",
        annotations=_READ,
        description=dedent(
            """
            List all MCP servers registered with the registry.
            Shows server names, endpoints, health status, tool group, and available tool counts.

            By default, all servers are globally accessible. Use tool_group to filter
            servers by their assigned group for access control.

            Use this to see what MCP servers are available and their current status.
            """
        ),
    )
    async def list_registered_servers(
        ctx: Context,
        tool_group: Annotated[
            str | None, Field(description="Optional tool group filter.")
        ] = None,
    ) -> list[types.TextContent]:
        """List registered MCP servers."""
        with logger.contextualize(**get_logging_context(ctx)):
            logger.debug(f"ListRegisteredServers called with tool_group={tool_group}")

            gateway_service: GatewayService = mcp_app.state.registry_service

            try:
                servers = await gateway_service.list_servers(tool_group=tool_group)

            except Exception as e:
                logger.exception(f"Error listing servers: {e}")
                mcp_app.raise_tool_error(
                    f"Error listing servers: {e}",
                    ErrorCode.SERVICE_UNAVAILABLE,
                )

            try:
                if not servers:
                    return [
                        types.TextContent(
                            type="text",
                            text="No MCP servers registered.",
                            annotations=types.Annotations(audience=["assistant"]),
                        )
                    ]

                formatted_servers = []
                for server in servers:
                    tools = await gateway_service.list_tools(server_id=server.id)
                    tool_count = len(tools)

                    status_emoji = {
                        "healthy": "✅",
                        "degraded": "⚠️",
                        "unreachable": "❌",
                        "unknown": "❓",
                    }.get(server.health_status.value, "❓")

                    last_seen = (
                        server.last_seen.strftime("%Y-%m-%d %H:%M:%S UTC")
                        if server.last_seen
                        else "Never"
                    )

                    tool_group_display = server.tool_group or "global"
                    server_info = (
                        f"- **{server.name}** (id: {server.id})\n"
                        f"  Status: {status_emoji} {server.health_status.value}\n"
                        f"  Endpoint: {server.endpoint}\n"
                        f"  Transport: {server.transport.value}\n"
                        f"  Tool Group: {tool_group_display}\n"
                        f"  Tools: {tool_count}\n"
                        f"  Last seen: {last_seen}"
                    )
                    formatted_servers.append(server_info)

                result_text = (
                    f"Registered MCP Servers ({len(servers)}):\n\n"
                    + "\n\n".join(formatted_servers)
                )

                return [
                    types.TextContent(
                        type="text",
                        text=result_text,
                        annotations=types.Annotations(audience=["assistant"]),
                    )
                ]

            except Exception as e:
                logger.exception(f"Error listing servers: {e}")
                mcp_app.raise_tool_error(
                    f"Error listing servers: {e}",
                    ErrorCode.INVOCATION_ERROR,
                )


# Dataset-bearing map actions: action name → what the action would do to the
# map, used to build an action-specific rejection reason the agent can act on.
try:
    # Preferred: the canonical report format, shared with Entmoot's parser in
    # ``sdk/ui.py`` so a wording change here cannot silently stop that parser
    # from matching (which would disarm UI emission entirely).
    from fangorn.heartwood.mcp import accepted_action_line, rejected_action_line
except ImportError:  # pragma: no cover - only on a heartwood predating the move
    # Xylem must import even against an older heartwood: the CI dev image bakes
    # a `src/` snapshot and re-syncs the venv from THAT copy, so a heartwood
    # module added in the same change may be missing at import time. A hard
    # import fails collection for the whole xylem test suite. These fallbacks
    # are byte-identical to the shared builders.
    def accepted_action_line(index: int, action: str) -> str:
        """Build the report line marking one action as accepted."""
        return f"{index}. {action} — UI action requested."

    def rejected_action_line(index: int, action: str, reason: str) -> str:
        """Build the report line marking one action as rejected."""
        return f"{index}. {action} — REJECTED: {reason}"


_DATASET_MAP_ACTIONS: dict[str, str] = {
    "set_active_dataset": "be shown as the active map dataset",
    "filter_dataset": "be filtered and focused on the map",
    "set_layer_style": "have its map layer style changed",
    "set_layer_visibility": "be shown or hidden on the map",
    "remove_layer": "be removed from the map",
    "hide_other_layers": "be kept as the only visible map layer",
    "clear_layers": "be kept on the map",
}

#: Actions whose dataset is named by a key other than ``dataset_id``, and may
#: be omitted (``clear_layers`` with no ``keep_dataset_id`` clears every layer).
_OPTIONAL_DATASET_KEYS: dict[str, str] = {"clear_layers": "keep_dataset_id"}


def _ui_tool_text(text: str) -> list[types.TextContent]:
    """Wrap tool output text for the assistant audience."""
    return [
        types.TextContent(
            type="text",
            text=text,
            annotations=types.Annotations(audience=["assistant"]),
        )
    ]


def _register_ui_tools(mcp_app: FangornMCP) -> None:
    """Register UI control tools accessible by all agent types.

    The actual UI effects happen when the frontend processes the
    UIActionEvents emitted from the SSE stream — Xylem cannot observe browser
    state. This tool validates the request (shape, dataset existence, spatial
    capability) so the agent learns which actions were accepted or rejected.
    """

    @mcp_app.tool(
        name="UIAction",
        annotations=_UI_WRITE,
        description=dedent(
            """
            Control the workspace UI by requesting one or more actions in sequence.
            Pass a JSON array of action objects. Each action has an "action" field
            and type-specific parameters.

            Available actions:
            - set_active_dataset: Switch active dataset. {dataset_id}
            - select_features: Highlight features. {feature_ids: "id1,id2,id3"}
            - filter_dataset: Column filter. {dataset_id, column, value}
            - set_temporal_range: Time filter. {start, end} (ISO format)
            - set_map_view: Navigate map. {longitude, latitude, zoom}
            - fit_to_data: Zoom to fit active dataset bounds. {}
            - fit_to_bounds: Frame an explicit extent. {bbox: [minLon, minLat, maxLon, maxLat]}
            - set_layer_style: Change rendering and appearance.
              {dataset_id, style?, weight_field?, color_field?, color?,
              opacity?, width?, label_field?}
              styles: {styles}
              weight_field (a numeric column) applies to "heatmap" only.
              color_field (any column, e.g. a category, cluster or entity id)
              applies to "points" and "boundaries" only: each feature is
              colored by its value, the most common values get distinct colors,
              the rest share "Other", and the map shows a legend. Omit
              color_field to draw the layer in one color again. weight_field
              and color_field need style.
              color ("#rrggbb" or a name such as "red", "grey"; "" = automatic),
              opacity (0-1), width (1-20 px line width and point radius) and
              label_field (a column drawn as a text label; "" = no labels) are
              patches: only the ones given change, so style may be omitted to
              just recolor, dim or relabel a layer. Other parameters are
              rejected.
            - set_layer_visibility: Hide or re-show a layer without removing
              it. {dataset_id, visible}
            - remove_layer: Remove a dataset's layer from the map. {dataset_id}
            - hide_other_layers: Hide every map layer except this one.
              {dataset_id}
            - clear_layers: Remove every map layer, or every layer except one.
              {keep_dataset_id?}
            - open_viewport: Open a viewport. {viewport_type}
              types: "data-table", "map", "timeline", "artifacts", "plan", "alerts", "capabilities"
            - clear_selection: Clear all selections. {}
            - open_document: Show a source PDF/PNG/JPEG in the artifacts viewport,
              optionally on a page with extracted text blocks outlined.
              {document_id, page?, dataset_id?, block_ids?} — dataset_id is the
              extracted-text table AnalyzeDocument wrote for this document (or a
              query over it that kept block_id, page and the bbox_* columns), not
              a summary, a spatial layer or another document's extraction.
              block_ids are block_id values from a query you ran, never
              coordinates.

            Dataset-bearing map actions (set_active_dataset, filter_dataset,
            set_layer_style, set_layer_visibility, remove_layer,
            hide_other_layers, and clear_layers with keep_dataset_id) are
            validated: the dataset must exist in the workspace and have a
            spatial dimension, set_layer_style must name a style above, and
            its color_field and label_field must be the dataset's columns when
            Xylem has the column schema. open_document is validated
            too: the document must exist and be a viewable PDF/PNG/JPEG, and a
            named table must carry block_id, page and the bbox_* columns and not
            be another document's extraction. Rejected actions are
            reported with a reason; accepted actions are requested from the
            UI (the browser applies them independently).
            """
        ).replace("{styles}", ", ".join(f'"{s}"' for s in MAP_LAYER_STYLES)),
    )
    async def ui_action(
        ctx: Context,
        actions: Annotated[
            str,
            "JSON array of action objects",
        ],
    ) -> list[types.TextContent]:
        """Validate a UI action batch and report accepted/rejected items.

        Args:
            ctx: MCP request context
            actions: JSON array of action objects

        Returns:
            Per-action accepted/rejected report in input order
        """
        with logger.contextualize(**get_logging_context(ctx)):
            try:
                parsed = json.loads(actions)
            except (json.JSONDecodeError, TypeError) as e:
                return _ui_tool_text(
                    "Error: 'actions' must be a JSON array of action objects "
                    f"(failed to parse: {e}). Example: "
                    '[{"action": "set_map_view", "longitude": -122.4, '
                    '"latitude": 37.8, "zoom": 10}]. No UI actions were '
                    "requested."
                )

            if not isinstance(parsed, list):
                return _ui_tool_text(
                    "Error: 'actions' must be a JSON array of action objects, "
                    f"got {type(parsed).__name__}. Wrap a single action in an "
                    "array. No UI actions were requested."
                )

            if not parsed:
                return _ui_tool_text(
                    "Error: 'actions' is an empty array — nothing to do. "
                    "No UI actions were requested."
                )

            needs_context = any(
                isinstance(item, dict)
                and (
                    item.get("action") in _DATASET_MAP_ACTIONS
                    or item.get("action") == OPEN_DOCUMENT_ACTION
                )
                for item in parsed
            )
            request_context = None
            if needs_context:
                try:
                    request_context = require_request_context()
                except Exception:
                    return _ui_tool_text(
                        "Error: No workspace context available. "
                        "Authentication required. No UI actions were "
                        "requested."
                    )

            datastore: ObjectCatalogueService = mcp_app.state.datastore

            # Reported in input order so the agent can map lines to its request.
            lines: list[str] = []
            accepted = 0
            rejected = 0
            for index, item in enumerate(parsed, start=1):
                if not isinstance(item, dict):
                    rejected += 1
                    lines.append(
                        f"{index}. REJECTED: item is not an action object "
                        f"(got {type(item).__name__})."
                    )
                    continue

                action = item.get("action")
                if not isinstance(action, str) or not action:
                    rejected += 1
                    lines.append(
                        f"{index}. REJECTED: missing or invalid 'action' field."
                    )
                    continue

                if action == OPEN_DOCUMENT_ACTION:
                    reason = await validate_open_document(
                        datastore, request_context, item
                    )
                elif action not in _DATASET_MAP_ACTIONS:
                    # Non-dataset actions are passed through unchanged.
                    accepted += 1
                    lines.append(accepted_action_line(index, action))
                    continue
                elif action in LAYER_ACTION_PARAMETERS and (
                    shape_reason := layer_action_rejection(item)
                ):
                    reason = shape_reason
                elif (
                    action in _OPTIONAL_DATASET_KEYS
                    and item.get(_OPTIONAL_DATASET_KEYS[action]) is None
                ):
                    # e.g. clear_layers with nothing to keep: no dataset to check.
                    reason = None
                else:
                    reason = await _validate_dataset_map_action(
                        datastore, request_context, action, item
                    )
                if reason is None:
                    accepted += 1
                    lines.append(accepted_action_line(index, action))
                else:
                    rejected += 1
                    lines.append(rejected_action_line(index, action, reason))

            header = (
                f"UI action request processed: {accepted} requested, "
                f"{rejected} rejected (in input order). Requested actions "
                "are applied by the browser independently — Xylem cannot "
                "observe the result."
            )
            return _ui_tool_text(header + "\n" + "\n".join(lines))


def _register_citation_tools(mcp_app: FangornMCP, limits: CitationLimits) -> None:
    """Register the document-citation tool accessible by all agent types.

    Args:
        mcp_app: The app to register on
        limits: The deployment's caps on one ResolveCitations call
    """

    @mcp_app.tool(
        name="ResolveCitations",
        annotations=_READ,
        description=dedent(
            """
            Validate block ids against an extracted-document chunk dataset and
            return the page and bounding box each one covers.

            Cite by block id, never by coordinates: the geometry is read from
            a text-extraction dataset, so a citation can only point at a region
            that was actually extracted. The dataset you pass must be a
            text-extraction dataset or one queried or saved from it, and be
            in the current workspace; a dataset that does not trace
            back to one is refused, even if it has the same columns. Every id
            must be a block_id from it.

            Returns {"citations": [{dataset_id, block_id, document_id,
            document_title, block_type, page, bbox, text}], "rejected":
            [{block_id, reason}]}. Ids that cannot be cited are listed in
            "rejected" with the reason; they are not guessed or corrected.
            """
        ),
    )
    async def resolve_citations_tool(
        ctx: Context,
        dataset_id: Annotated[str, "The chunk dataset the block ids were taken from"],
        block_ids: Annotated[
            list[str], "block_id values from that dataset, as returned by a query"
        ],
    ) -> list[types.TextContent]:
        """Resolve block ids to document, page, and bounding box.

        Args:
            ctx: MCP request context
            dataset_id: The chunk dataset the block ids were taken from
            block_ids: Block ids to cite

        Returns:
            One JSON ``CitationResolution`` block for the assistant

        Raises:
            McpError: Carrying a structured ``ErrorCode`` (AUTH_REQUIRED without
                a workspace context; otherwise the ``CitationResolutionError``'s
                code) and a message that says how to fix the request.
        """
        with logger.contextualize(**get_logging_context(ctx)):
            try:
                request_context = require_request_context()
            except Exception:
                mcp_app.raise_tool_error(
                    "No workspace context available. Authentication required.",
                    ErrorCode.AUTH_REQUIRED,
                )

            datastore: ObjectCatalogueService = mcp_app.state.datastore
            try:
                resolution = await resolve_citations(
                    datastore,
                    request_context,
                    dataset_id,
                    block_ids,
                    limits=limits,
                )
            except CitationResolutionError as e:
                mcp_app.raise_tool_error(str(e), e.error_code)
            return _ui_tool_text(resolution.model_dump_json())


async def _validate_dataset_map_action(
    datastore: ObjectCatalogueService,
    request_context: RequestContext,
    action: str,
    item: dict,
) -> str | None:
    """Validate one dataset-bearing map action against workspace metadata.

    Args:
        datastore: Catalogue service used for the metadata lookup
        request_context: Authenticated request context (workspace scoping)
        action: The action name (a key of ``_DATASET_MAP_ACTIONS``)
        item: The raw action object from the request

    Returns:
        None when the action is acceptable, otherwise an action/object
        specific rejection reason the agent can use to correct its response.
    """
    verb = _DATASET_MAP_ACTIONS[action]

    id_key = _OPTIONAL_DATASET_KEYS.get(action, "dataset_id")
    dataset_id = item.get(id_key)
    if not isinstance(dataset_id, str) or not dataset_id:
        return (
            f"'{action}' requires a '{id_key}' parameter (a dataset ID "
            "from ListWorkspaceDatasets)."
        )

    if action == "set_layer_style":
        # Checked before the lookup: the map silently draws anything it does
        # not recognise as plain points, so an accepted bad style is a lie.
        reason = layer_style_rejection(item)
        if reason is not None:
            return reason

    workspace_id = request_context.workspace_id
    try:
        ds_meta = await datastore.get_meta_hydrated(workspace_id, dataset_id)
    except Exception as e:
        logger.warning(f"UIAction metadata lookup failed for dataset {dataset_id}: {e}")
        return (
            f"failed to verify dataset '{dataset_id}': {e}. The action was "
            "not requested."
        )

    if ds_meta is None:
        return (
            f"dataset '{dataset_id}' was not found in the workspace, so it "
            f"cannot {verb}. Use ListWorkspaceDatasets to see available "
            "datasets."
        )

    if ds_meta.structure == DataStructure.BLOB:
        # A harvested BLOB (e.g. a STAC GeoTIFF from DownloadAsset) carries
        # the item footprint as a spatial dimension, so is_spatial alone
        # would admit it — but it has no rows for the map to draw.
        title = ds_meta.title or dataset_id
        return (
            f"dataset '{dataset_id}' ({title}) is an opaque binary file "
            f"({ds_meta.mime_type or 'unknown type'}), not a map layer, so it "
            f"cannot {verb}. Raster rendering is not supported; vector STAC "
            "assets should be loaded with LoadVectorAsset instead."
        )

    if not ds_meta.is_spatial:
        title = ds_meta.title or dataset_id
        return (
            f"dataset '{dataset_id}' ({title}) has no spatial dimension, so "
            f"it cannot {verb}. Choose a spatial dataset, or present this "
            "data another way (for example, in the data table)."
        )

    if action != "set_layer_style":
        return None
    tabular = ds_meta.dimensions.tabular if ds_meta.dimensions else None
    if tabular is None or not tabular.columns:
        # Without a recorded schema the columns cannot be checked; the map then
        # shows every feature under "missing" in the legend (or no label),
        # which is visible.
        return None
    columns = [column["name"] for column in tabular.columns]
    color_field = item.get("color_field")
    if color_field is not None:
        reason = color_field_rejection(color_field, columns)
        if reason is not None:
            return reason
    label_field = item.get("label_field")
    if label_field is not None:
        return label_field_rejection(label_field, columns)
    return None


def _register_passthrough_tools(
    mcp_app: FangornMCP,
    gateway_service: "GatewayService",
    warden_client: "WardenClient | None" = None,
) -> "PassthroughToolManager":
    """Register passthrough tools for external MCP servers.

    This function creates a PassthroughToolManager that queries the GatewayService
    for all registered external tools and creates MCP tool handlers that forward
    calls to the originating MCP servers (Roots ESRI, OGC, etc.).

    The PassthroughToolManager is wired up to refresh tools when servers
    register/unregister via the on_tools_changed callback.

    Args:
        mcp_app: The FangornMCP app instance to register tools on
        gateway_service: GatewayService for tool discovery and invocation
        warden_client: WardenClient for resource permission checks

    Returns:
        The initialized PassthroughToolManager instance
    """

    manager = PassthroughToolManager(
        mcp_app=mcp_app,
        gateway_service=gateway_service,
        warden_client=warden_client,
    )

    logger.info("PassthroughToolManager created for external server tools")

    return manager


def create_workspace_mcp_app(
    datastore: ObjectCatalogueService,
    query_service: CTEQueryService,
    metadata_store: WorkspaceMetadataStore,
    gateway_service: "GatewayService",
    warden_client: "WardenClient",
    server_name: str = INTROSPECTION_SERVER_ID,
    instructions: str | None = None,
    *,
    citation_limits: CitationLimits,
) -> FangornMCP:
    """Create the workspace MCP app with built-in tools only.

    This is the introspectable workspace endpoint mounted at /api/v1/datasets/mcp.
    Contains only built-in analytic, workspace, and discovery tools — no passthrough.

    Args:
        datastore: Shared ObjectCatalogueService instance
        query_service: Shared CTEQueryService instance
        metadata_store: Shared WorkspaceMetadataStore instance
        gateway_service: GatewayService for gateway tools
        warden_client: WardenClient for resource permission checks
        server_name: Name for the MCP server
        instructions: Optional instructions for the MCP server
        citation_limits: Caps on one ResolveCitations call. Required: the
            deployment's config must reach the tool, not a silent default

    Returns:
        Configured FangornMCP application with built-in tools only
    """
    config = MCPServerSettings(
        server_name=server_name,
        instructions=instructions or mcp_config.instructions,
        transport="streamable-http",
    )

    mcp_app = FangornMCP(
        name=config.server_name,
        instructions=config.instructions,
        config=config,
        streamable_http_path="/",
    )

    mcp_app.state.datastore = datastore
    mcp_app.state.query_service = query_service
    mcp_app.state.metadata_store = metadata_store
    mcp_app.state.registry_service = gateway_service

    _register_analytic_tools(mcp_app)
    _register_discovery_tools(mcp_app)
    _register_ui_tools(mcp_app)
    _register_citation_tools(mcp_app, citation_limits)

    # Deliberately NO passthrough surface here — not a manager, not the
    # read-repair middlewares. This app is what register-servers.sh
    # INTROSPECTS to define the xylem-workspace server row, so anything it
    # advertises is persisted as xylem-workspace's tools. A passthrough
    # surface here is a feedback loop: introspection would store every OTHER
    # server's tools under xylem-workspace. Agent-facing passthrough lives
    # on the gateway app.

    return mcp_app


def create_gateway_mcp_app(
    gateway_service: "GatewayService",
    warden_client: "WardenClient | None" = None,
    server_name: str = "xylem-gateway",
    instructions: str | None = None,
) -> FangornMCP:
    """Create the gateway MCP app with passthrough tools only.

    This is the passthrough endpoint mounted at /api/v1/gateway/mcp.
    Dynamically registers tools from external MCP servers (Roots, ESRI, OGC, etc.).

    Args:
        gateway_service: GatewayService for tool invocation
        server_name: Name for the MCP server
        instructions: Optional instructions for the MCP server

    Returns:
        Configured FangornMCP application with passthrough tools
    """
    config = MCPServerSettings(
        server_name=server_name,
        instructions=instructions or mcp_config.instructions,
        transport="streamable-http",
    )

    mcp_app = FangornMCP(
        name=config.server_name,
        instructions=config.instructions,
        config=config,
        streamable_http_path="/",
    )

    mcp_app.state.registry_service = gateway_service

    passthrough_manager = _register_passthrough_tools(
        mcp_app, gateway_service, warden_client
    )
    mcp_app.state.passthrough_manager = passthrough_manager

    gateway_service.add_tools_changed_listener(passthrough_manager.refresh_tools)

    # The tool menu is authoritative: every list read-repairs this replica from
    # the registry before answering (workspace trim applied after), and a call
    # for a locally unknown tool repairs once before dispatch — so a menu read
    # or invocation is correct on whichever replica serves it, without waiting
    # for the background refresh timer.
    mcp_app.add_middleware(
        passthrough_manager.build_list_tools_filter(),
        types.ListToolsRequest,
    )
    mcp_app.add_middleware(
        passthrough_manager.build_call_tool_repair(),
        types.CallToolRequest,
    )

    return mcp_app


def create_mcp_app(
    datastore: ObjectCatalogueService,
    query_service: CTEQueryService,
    metadata_store: WorkspaceMetadataStore,
    gateway_service: "GatewayService",
    warden_client: "WardenClient | None" = None,
    server_name: str = INTROSPECTION_SERVER_ID,
    instructions: str | None = None,
    *,
    citation_limits: CitationLimits,
) -> FangornMCP:
    """Create combined MCP app (backwards-compatible).

    Creates a single MCP app with both built-in and passthrough tools.
    Prefer create_workspace_mcp_app + create_gateway_mcp_app for the split
    architecture.

    ``citation_limits`` is required: the deployment's config must reach the
    ResolveCitations tool, not a silent default.
    """
    config = MCPServerSettings(
        server_name=server_name,
        instructions=instructions or mcp_config.instructions,
        transport="streamable-http",
    )

    mcp_app = FangornMCP(
        name=config.server_name,
        instructions=config.instructions,
        config=config,
        streamable_http_path="/",
    )

    mcp_app.state.datastore = datastore
    mcp_app.state.query_service = query_service
    mcp_app.state.metadata_store = metadata_store
    mcp_app.state.registry_service = gateway_service

    _register_analytic_tools(mcp_app)
    _register_discovery_tools(mcp_app)
    _register_ui_tools(mcp_app)
    _register_citation_tools(mcp_app, citation_limits)

    passthrough_manager = _register_passthrough_tools(
        mcp_app, gateway_service, warden_client
    )
    mcp_app.state.passthrough_manager = passthrough_manager
    gateway_service.add_tools_changed_listener(passthrough_manager.refresh_tools)

    # Authoritative tool menu + workspace trim, and stale-replica call repair
    # (see create_gateway_mcp_app).
    mcp_app.add_middleware(
        passthrough_manager.build_list_tools_filter(),
        types.ListToolsRequest,
    )
    mcp_app.add_middleware(
        passthrough_manager.build_call_tool_repair(),
        types.CallToolRequest,
    )

    return mcp_app
