"""Shared helpers for spatial analytics tool handlers.

The MCP error-raising helper now lives in ``fangorn.heartwood.mcp`` — we re-export
it here under the legacy ``_raise_tool_error`` name so existing handlers
in this package keep working. New code in other servers should import
``raise_tool_error`` from ``fangorn.heartwood.mcp`` directly.
"""

from __future__ import annotations

import datetime
import json

import numpy as np
import pandas as pd
from mcp.server.fastmcp import Context
from mcp.types import Annotations, TextContent

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.mcp import (
    WorkerContextError,
    get_worker_context,
    raise_tool_error,
)
from fangorn.roots.core.storage.base import BaseStorage
from fangorn.roots.core.storage.paths import is_under_prefix

# Legacy alias — keeps existing tool modules importing ``_raise_tool_error``
# working without a rename cascade across every handler.
_raise_tool_error = raise_tool_error


def get_ctx(ctx: Context) -> tuple:
    """Extract worker context, returning (worker_ctx, storage) or raising."""
    from fangorn.roots.geospatial.spatial_analytics.app import app  # noqa: PLC0415

    try:
        worker_ctx = get_worker_context(ctx)
    except WorkerContextError as e:
        raise_tool_error(str(e), ErrorCode.AUTH_REQUIRED)

    storage: BaseStorage = app.state.storage
    return worker_ctx, storage


async def read_dataset(
    storage: BaseStorage, location: str, workspace_id: str | None
) -> pd.DataFrame:
    """Read a parquet dataset from S3 into a DataFrame.

    ``workspace_id`` is the caller's workspace, which owns ``location``; with
    scoped storage credentials on, the read signs with its credentials.

    Normalizes pyarrow-backed / pandas-extension columns to plain NumPy dtypes.
    Every spatial-analytics tool feeds ``df[col].values`` into NumPy and
    ``fangorn.roots.geospatial.science`` code (``analyze_spatial``,
    ``kde_grid_bounds``, kernel data, …); when the
    parquet reader hands back Arrow-backed columns, ``.values`` is an
    ``ArrowExtensionArray`` and not the ``np.ndarray`` those callers expect.
    Coercing once here — at the single read chokepoint — makes the whole tool
    family dtype-robust regardless of how the dataset was written.
    """
    gdf = await storage.read_dataset(location, workspace_id=workspace_id)
    return _to_numpy_dtypes(pd.DataFrame(gdf))


def _to_numpy_dtypes(df: pd.DataFrame) -> pd.DataFrame:
    """Downcast pandas extension / pyarrow-backed columns to NumPy dtypes.

    Leaves already-NumPy columns (and object/geometry columns) untouched.
    """
    for col in df.columns:
        if pd.api.types.is_extension_array_dtype(df[col].dtype):
            # to_numpy() with no dtype lets pandas pick the natural NumPy
            # equivalent (float64/int64/object/datetime64); NA becomes NaN.
            df[col] = df[col].to_numpy()
    return df


def companion_artifact_uri(
    storage: BaseStorage, dataset_id: str, workspace_id: str, suffix: str
) -> str:
    """Derive a companion artifact URI (e.g. .kde.npz, .hotspots.npz).

    Companion artifacts are always stored alongside the parquet-style output
    path, even when the primary dataset is in Iceberg. This uses
    ``get_output_location`` to generate a consistent base path.

    The key is built from the caller's workspace and the dataset id, and the
    artifact is loaded as a fitted model, so the URI must stay inside this
    server's prefix for
    the caller's workspace (``storage.workspace_prefix``), under the shared
    canonical-key rules (``is_under_prefix``): an id carrying ``..`` or an
    encoded separator could otherwise point it at another workspace's object.
    """
    from fangorn.roots.geospatial.spatial_analytics.services.artifacts import (  # noqa: PLC0415
        artifact_uri,
    )

    boundary = storage.workspace_prefix(workspace_id) if dataset_id else None
    uri = artifact_uri(storage.get_output_location(workspace_id, dataset_id), suffix)
    if boundary is None or not is_under_prefix(uri, boundary):
        raise_tool_error(
            "Dataset id is not a valid workspace object id.",
            ErrorCode.VALIDATION_ERROR,
        )
    return uri


def parse_query_points(
    latitudes: str,
    longitudes: str,
    timestamps: str,
    *,
    has_time_kernel: bool,
) -> list[tuple[float, float, pd.Timestamp | None]]:
    """Parse parallel coordinate lists into query points, rejecting mismatches.

    ``EvaluateDensity`` and ``ScoreAnomaly(presence)`` both take comma-separated
    ``latitudes`` / ``longitudes`` / ``timestamps`` and used to build their points
    with a bare ``zip``, which truncates to the shortest list. Asking about three
    locations and mistyping one longitude returned a single well-formed answer
    with no indication the other two had been dropped — plausible output that an
    agent would report as the answer to the question it asked.

    Args:
        latitudes: Comma-separated latitudes. Required.
        longitudes: Comma-separated longitudes. Must match ``latitudes`` in count.
        timestamps: Comma-separated ISO timestamps. May be empty for a KDE with
            no temporal dimension; when given, must match the coordinate count.
        has_time_kernel: Whether the KDE carries a temporal kernel, in which case
            timestamps are required.

    Returns:
        One ``(lat, lon, timestamp_or_None)`` tuple per query point, in input
        order.

    Raises:
        McpError: If the lists are unequal in length, if a value does not parse,
            or if a temporal KDE was given no timestamps. The message reports the
            lengths received so a caller can correct the call in one step.
    """
    try:
        lats = [float(v.strip()) for v in latitudes.split(",")]
        lons = [float(v.strip()) for v in longitudes.split(",")]
    except ValueError as e:
        raise_tool_error(
            f"Could not parse coordinates: {e}. latitudes and longitudes must be "
            f"comma-separated numbers.",
            ErrorCode.SCHEMA_MISMATCH,
        )

    if len(lats) != len(lons):
        raise_tool_error(
            f"latitudes and longitudes must have the same number of values: "
            f"got {len(lats)} latitude(s) and {len(lons)} longitude(s). "
            f"Every query point needs both.",
            ErrorCode.SCHEMA_MISMATCH,
        )

    if not timestamps.strip():
        if has_time_kernel:
            raise_tool_error(
                "This KDE includes temporal kernels. "
                "Provide timestamps for each query point.",
                ErrorCode.QUERY_ERROR,
            )
        return [(lat, lon, None) for lat, lon in zip(lats, lons, strict=True)]

    try:
        times = [pd.Timestamp(v.strip()) for v in timestamps.split(",")]
    except ValueError as e:
        raise_tool_error(
            f"Could not parse timestamps: {e}.",
            ErrorCode.SCHEMA_MISMATCH,
        )

    if len(times) != len(lats):
        raise_tool_error(
            f"timestamps must have one value per query point: got {len(times)} "
            f"timestamp(s) for {len(lats)} coordinate(s). Pass no timestamps at "
            f"all for a KDE with no temporal dimension.",
            ErrorCode.SCHEMA_MISMATCH,
        )

    return list(zip(lats, lons, times, strict=True))


def text_result(data: dict) -> list[TextContent]:
    """Return a JSON text result for the assistant."""

    def default(o):
        if isinstance(o, (np.integer,)):
            return int(o)
        if isinstance(o, (np.floating,)):
            return float(o)
        if isinstance(o, np.ndarray):
            return o.tolist()
        if isinstance(o, (pd.Timestamp, datetime.datetime, np.datetime64)):
            return str(o)
        if isinstance(o, pd.DataFrame):
            return o.to_dict(orient="records")
        if isinstance(o, pd.Series):
            return o.tolist()
        raise TypeError(f"Not serializable: {type(o)}")

    # Compact separators (no indent): this JSON is model-facing context, not a
    # file for humans to read. indent=2 adds ~30-40% pure-whitespace bloat that
    # re-enters the agent's context on every call — drop it with no information
    # loss so more real content fits within the execute_python output budget.
    text = json.dumps(data, default=default, separators=(",", ":"))
    return [
        TextContent(
            type="text",
            text=text,
            annotations=Annotations(audience=["assistant"]),
        )
    ]
