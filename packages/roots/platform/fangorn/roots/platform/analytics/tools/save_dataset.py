"""SaveDataset tool — persist an in-memory DataFrame as a workspace dataset.

This is the ingest counterpart to ``RunSQLQuery``: instead of querying existing
datasets, it takes a DataFrame the caller built in its notebook (serialized as
base64-encoded parquet) and writes it to S3 as an Iceberg dataset via the SAME
``tc.storage.persist_and_respond`` machinery. The result is a real workspace
object with an ``s3://`` location the gateway auto-registers — so a training
Job (which runs in a separate pod and can only read s3://) can consume it.

Motivation: an agent that synthesizes training data in its notebook needs a way
to persist a DataFrame. The Python-native move, ``df.to_parquet("/mnt/x.parquet")``,
writes a local path the training Job pod cannot read. The ``workspace.save()``
SDK method routes through this tool so synthesized data reaches S3 correctly.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from functools import partial
from textwrap import dedent
from typing import Annotated

import geopandas as gpd
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp.server import read_client_ctx
from fangorn.heartwood.models import MAX_SAVE_PARQUET_BYTES
from fangorn.roots.core.geometry import WGS84
from fangorn.roots.platform.analytics.app import app, tool_scope
from fangorn.roots.platform.analytics.services.saved_geometry import (
    SpatialDeclarationError,
    read_saved_frame,
    spatial_frame_for_save,
)

# Guardrail: a workspace dataset is written to durable Iceberg storage and the
# whole payload crosses the gateway as base64 in a single tool call. This path
# is for notebook-built tables (synthesized training data, small feature
# tables), NOT for bulk ingest — cap the decoded parquet so one call can't blow
# the gateway request budget. This is the server-side backstop; the SDK's
# workspace.save applies the SAME shared cap BEFORE transport so SDK callers
# fail fast in the notebook. Both import the one heartwood constant so they
# can't drift.
_MAX_PARQUET_BYTES = MAX_SAVE_PARQUET_BYTES


@app.tool(
    name="SaveDataset",
    description=dedent(
        """
        Persist an in-memory DataFrame as a workspace dataset (S3 Iceberg).

        This is the ingest path for data you built in your notebook — a
        synthesized table, a hand-assembled feature matrix, a labeled frame.
        It writes the rows to durable storage and registers a new workspace
        dataset, returning that dataset's id and s3:// location. Unlike
        RunSQLQuery (which queries datasets that already exist), this INGESTS
        new in-memory data.

        The ``data`` argument is the DataFrame serialized as base64-encoded
        parquet — the SDK's ``workspace.save(df, name=...)`` produces it for
        you; you should not construct it by hand.

        Use this so notebook-built data can be read by a training Job:
        ml.train() runs in a separate pod that can only read s3:// locations,
        so a local ``df.to_parquet("/mnt/...")`` is unreadable there. Save the
        DataFrame first, then pass the returned handle to ml.train().

        To make the dataset MAPPABLE, declare its coordinates explicitly with
        ``latitude_column`` and ``longitude_column`` (and ``crs`` when they are
        not EPSG:4326 lon/lat); the rows get point geometry and the dataset a
        spatial dimension. A GeoDataFrame keeps its own geometry. Nothing is
        inferred from column names: without a declaration the dataset is
        tabular and cannot be shown on the map.
        """
    ),
)
async def save_dataset(
    ctx: Context,
    data: str = Field(
        description=(
            "DataFrame serialized as base64-encoded parquet bytes. The SDK's "
            "workspace.save() produces this; do not hand-construct it."
        ),
        max_length=100_000_000,
    ),
    result_name: str | None = Field(
        default=None,
        description=(
            "Human-readable name for the saved dataset (e.g. 'Synthetic "
            "weather events'). Describes what the data represents."
        ),
    ),
    latitude_column: Annotated[
        str | None,
        Field(
            description=(
                "Column holding latitude (Y). Pass together with "
                "longitude_column to give the rows point geometry so the "
                "dataset can go on the map."
            ),
        ),
    ] = None,
    longitude_column: Annotated[
        str | None,
        Field(
            description=(
                "Column holding longitude (X). Pass together with latitude_column."
            ),
        ),
    ] = None,
    crs: Annotated[
        str | None,
        Field(
            description=(
                "CRS of the declared coordinate columns, or of a GeoDataFrame "
                "that has none (default EPSG:4326). Stored data is reprojected "
                "to EPSG:4326."
            ),
        ),
    ] = None,
) -> list[TextContent]:
    """Persist a base64-parquet DataFrame payload as a workspace Iceberg dataset."""
    async with tool_scope(ctx) as tc:
        # The dataset id is the tool_call_id from client metadata — the same
        # contract RunSQLQuery uses, so the gateway registers the output under a
        # stable, caller-visible id.
        client_meta = read_client_ctx(ctx)
        tool_call = client_meta.get("tool_call", {})
        tool_call_id = tool_call.get("tool_call_id")
        if not tool_call_id:
            tc.raise_error(
                "Missing tool_call_id in request metadata. "
                "Callers must provide _meta.client.tool_call.tool_call_id.",
                ErrorCode.INVOCATION_ERROR,
            )

        # The base64 decode + parquet parse ARE the core work here (multi-MB,
        # up to the 64 MiB cap), unlike RunSQLQuery whose inline pandas only
        # touches small previews. Run them off the event loop so a large save
        # doesn't block every other concurrent tool call on this shared
        # cross-workspace analytics server for the full decode+parse.
        try:
            raw = await asyncio.to_thread(base64.b64decode, data, validate=True)
        except (binascii.Error, ValueError) as e:
            tc.raise_error(
                f"`data` is not valid base64-encoded parquet: {e}",
                ErrorCode.QUERY_ERROR,
            )

        if len(raw) > _MAX_PARQUET_BYTES:
            tc.raise_error(
                f"Serialized DataFrame is {len(raw) // (1024 * 1024)} MiB, over "
                f"the {_MAX_PARQUET_BYTES // (1024 * 1024)} MiB save limit. "
                "workspace.save() is for notebook-built tables, not bulk "
                "ingest — fetch large data via a source (data.query) or "
                "materialize it server-side with analytics.sql().",
                ErrorCode.QUERY_ERROR,
            )

        try:
            frame = await asyncio.to_thread(read_saved_frame, raw)
        except Exception as e:  # noqa: BLE001 — surface any parquet decode failure
            logger.exception(f"Failed to read parquet payload: {e}")
            tc.raise_error(
                f"Could not read the DataFrame from the parquet payload: {e}",
                ErrorCode.QUERY_ERROR,
            )

        row_count = len(frame)
        col_count = len(frame.columns)
        title = result_name or "Saved Dataset"

        # ``geometry`` is reserved in the storage layer: the schema builder treats
        # a column of that name as THE spatial geometry column, so a tabular
        # column sharing it would be dropped from the schema and the dataset
        # mislabeled spatial. Reject the collision rather than corrupt the schema.
        is_geo = isinstance(frame, gpd.GeoDataFrame)
        if not is_geo and "geometry" in frame.columns:
            tc.raise_error(
                "This plain DataFrame has a column named 'geometry', which the "
                "workspace reserves for spatial geometry.\n"
                "If that column holds REAL geometry and you want a mappable "
                "dataset: do not rename it — make the frame a GeoDataFrame "
                "(e.g. gpd.GeoDataFrame(df, geometry=gpd.GeoSeries.from_wkt("
                "df['geometry']), crs='EPSG:4326')) and save that, or persist it "
                "with a geo/spatial verb (e.g. geo.intersect / geo.buffer) or "
                "analytics.sql(), which preserve geometry and CRS. Renaming saves "
                "the rows but drops the spatial dimension, so the dataset cannot "
                "be shown on the map.\n"
                "If it is an ordinary tabular column that merely shares the name: "
                "rename it (e.g. 'geom_label') and save again.",
                ErrorCode.QUERY_ERROR,
            )

        # Geometry comes only from what the caller declared: a coordinate pair,
        # or a GeoDataFrame's own geometry. Otherwise a plain frame is wrapped
        # with no active geometry, exactly as RunSQLQuery wraps a non-spatial
        # result, and the dataset is tabular.
        # Off the event loop like the decode: building a point per row and
        # reprojecting is real work on a payload of up to the save cap.
        try:
            gdf = await asyncio.to_thread(
                partial(
                    spatial_frame_for_save,
                    frame,
                    latitude_column=latitude_column,
                    longitude_column=longitude_column,
                    crs=crs,
                )
            )
        except SpatialDeclarationError as e:
            tc.raise_error(f"workspace.save(): {e}", ErrorCode.QUERY_ERROR)

        preview_rows = min(5, row_count)
        preview = gdf.head(preview_rows).to_string() if row_count else "(no rows)"
        summary = (
            f"Saved {row_count} rows, {col_count} columns as dataset "
            f"'{title}'. Preview (first {preview_rows}):\n{preview}"
        )
        # "geometry" is reserved, so only a built or kept geometry is named so.
        if "geometry" in gdf.columns:
            summary += (
                "\nThe dataset has geometry (EPSG:4326), so it can be shown on the map."
            )

        # No identity and no base_dimensions: the call contract is a raw
        # base64 parquet payload, a name, and an optional coordinate
        # declaration — the caller hands over bytes
        # built in its notebook, not a source WorkspaceObject, so there are no
        # input dimensions to carry and nothing about the frame's columns that
        # this server can know is a per-row key.
        try:
            return await tc.storage.persist_and_respond(
                ctx=ctx,
                gdf=gdf,
                workspace_id=tc.workspace_id,
                tool_call_id=tool_call_id,
                title=title,
                description=f"Saved DataFrame: {row_count} rows, {col_count} columns",
                summary=summary,
                crs=WGS84,
            )
        except Exception as e:
            logger.exception(f"Failed to persist saved dataset: {e}")
            tc.raise_error(
                f"Failed to persist the dataset - {e}",
                ErrorCode.INVOCATION_ERROR,
            )
