"""Frame a tool's inline result rows into a DataFrame — no read-back.

The producing half is a tool that persists its result AND returns the rows as a
``DATA``-labeled content block — currently only
``fangorn.roots.platform.analytics.tools.run_sql_query._data_block`` — which xylem's
``ResultPersister._collect_data_records`` lifts onto ``handle['data']``. This
module is the consuming half: it turns that handle into a computable
``pd.DataFrame`` while keeping the persisted handle on ``df.attrs['dataset']`` so
the result is both computable and chainable/trainable.

A verb may only frame its result once its tool emits that block; without one a
non-empty result takes the withheld-rows branch and raises.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from fangorn.entmoot.infrastructure.sandbox.sdk.notices import collect_notices


def handle_field(handle: Any, name: str) -> Any:
    """Read a field from a handle that may be a WorkspaceObject or a raw dict.

    A persisted result is a chainable ``WorkspaceObject`` when the invoker has
    ``wrap_objects=True`` and a raw dict otherwise. Duck-type both without
    importing ``WorkspaceObject`` (avoids an import cycle).
    """
    if isinstance(handle, dict):
        return handle.get(name)
    return getattr(handle, name, None)


def _column_names(handle: Any) -> list[str]:
    """The column names recorded on a handle's tabular dimension, if any."""
    dimensions = handle_field(handle, "dimensions")
    tabular = handle_field(dimensions, "tabular") if dimensions else None
    columns = handle_field(tabular, "columns") if tabular else None
    if not isinstance(columns, list):
        return []
    return [
        c["name"]
        for c in columns
        if isinstance(c, dict) and isinstance(c.get("name"), str)
    ]


def _announce_notices(handle: Any) -> None:
    """Print the handle's notices: a DataFrame has no repr line to carry them.

    ``analytics.sql`` returns a frame with the handle in ``attrs``, so a replay or
    repeat note attached to the handle would otherwise never reach the agent.
    The sandbox captures stdout, which is what the agent reads back.
    """
    for line in collect_notices(handle):
        print(f"[notice] {line}")


def handle_without_data(handle: Any) -> Any:
    """Return the persisted handle with the inline ``data`` rows removed.

    The rows arrive ON the handle so the caller can frame them, but the handle
    then rides on ``df.attrs['dataset']`` and is serialized as a tool argument
    whenever the frame is chained or saved. Left in place, every chain would
    re-send the entire result set over the wire. So drop ``data`` from whichever
    shape the handle took: a raw dict, or a ``WorkspaceObject`` whose
    ``extra="allow"`` captured the merged ``data`` as an extra field. Mutating
    the object is safe — the invoker builds a fresh handle per call.
    """
    if isinstance(handle, dict):
        if "data" in handle:
            return {k: v for k, v in handle.items() if k != "data"}
        return handle
    extra = getattr(handle, "__pydantic_extra__", None)
    if isinstance(extra, dict):
        extra.pop("data", None)
    return handle


def _withheld_rows_message(
    handle: Any, size: Any, records: Any, too_large_hint: str
) -> str:
    """Say why a persisted result has no usable inline rows, as far as it is known.

    The handle carries a row count, not the server's byte fuse, so "too large" is
    never provable here. Each distinguishable cause gets its own message instead
    of one that sends the agent off to shrink a result that may not be big.
    """
    dataset_id = handle_field(handle, "id")
    handle_hint = f"Or work from the persisted dataset handle (id={dataset_id!r})."
    if records is not None:
        return (
            f"The result persisted ({size} rows) but its inline rows came back "
            f"malformed ({type(records).__name__}, expected a list of records), so "
            f"no DataFrame could be built. {handle_hint}"
        )
    if not isinstance(size, int):
        return (
            "The result persisted but reports no row count and carried no inline "
            "rows, so its size is unknown and no DataFrame could be built. "
            f"Re-run the query; if it recurs, {too_large_hint} {handle_hint}"
        )
    return (
        f"The result persisted ({size} rows) but its rows were not delivered "
        "inline: the server withholds them over its inline size limit, and also "
        "when the rows block was dropped as malformed or could not be sized. "
        f"{too_large_hint} {handle_hint}"
    )


def frame_inline_result(handle: Any, *, too_large_hint: str) -> Any:
    """Turn a handle carrying inline rows into a computable DataFrame.

    Degrades gracefully: a non-dataset handle (an error/text dict) is returned
    untouched so the real message surfaces instead of a confusing frame; an empty
    result yields an empty frame that still chains; a persisted result whose rows
    were withheld (over the server's inline fuse) raises a clear, catchable error
    rather than silently returning an empty or partial frame.

    Args:
        handle: The tool result, wrapped or raw.
        too_large_hint: Recovery guidance for the withheld-rows error, phrased
            for the calling verb (what to aggregate, what to LIMIT).

    Returns:
        A ``pd.DataFrame`` of the rows with the handle on ``attrs['dataset']``,
        or the handle itself when it is not a persisted dataset.

    Raises:
        ValueError: If the result persisted but its rows did not arrive; the
            message names the distinguishable cause (malformed rows, unknown
            size, or rows not delivered).
    """
    _announce_notices(handle)
    dataset_id = handle_field(handle, "id")
    if not isinstance(dataset_id, str) or not dataset_id:
        return handle

    size = handle_field(handle, "size")
    records = handle_field(handle, "data")

    # Empty result (size 0): an empty frame with the result's recorded columns,
    # carrying the handle — ``df["n"].sum()`` on it is 0, and it still chains.
    if size == 0:
        frame = pd.DataFrame(columns=_column_names(handle))
        frame.attrs["dataset"] = handle_without_data(handle)
        return frame

    if not isinstance(records, list):
        raise ValueError(_withheld_rows_message(handle, size, records, too_large_hint))

    frame = pd.DataFrame(records)
    frame.attrs["dataset"] = handle_without_data(handle)
    return frame


__all__ = ["frame_inline_result", "handle_field", "handle_without_data"]
