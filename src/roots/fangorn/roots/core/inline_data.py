"""Return a tool's result rows on the same call that persists them.

The pattern: a tool persists its result AND attaches the rows as a
``DATA``-labeled content block. The gateway carries that block's rows on the tool
response and strips the block from the LLM content, so the rows reach the sandbox
DataFrame only — the agent gets a real frame in ONE call instead of a handle plus
a second read-back.

The rule for whether a tool should attach one: the result must be a
**reduction the agent explicitly requested**, bounded by the agent's own
parameters — a GROUP BY, a LIMIT, a cluster count. Producers and chainable
geometry ops (Buffer, Union, raw fetches) emit unbounded output where the handle
is the point and the next step is another server-side reduction, so they return
a handle only. The rule governs inlining result *rows*; a non-row machine-facing
payload — e.g. a rendered SVG handed to the UI — is a separate case that may
carry its own DATA block outside this helper.

``max_bytes`` is a safety fuse against an uncatchable OOM, not a row cap: above
it the rows are omitted and the tool returns a handle only. Where the SDK frames
the result — today ``analytics.sql`` — that surfaces as a catchable too-large
error naming the recovery; a verb that returns the handle unframed has to say so
in the tool's own summary instead, as ``FindHotspots`` does. Callers pass their
server's ``max_inline_result_bytes``, which is where the value and the budget it
derives from live. What this module owns is how the size is *measured*,
which for geometry is not what the frame reports holding — see
:func:`_emitted_footprint`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import geopandas as gpd
from mcp.types import Annotations, TextContent

from fangorn.heartwood.enums import ContentLabels
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    import pandas as pd

# Rows rendered to bound the cost before committing to a larger render. A frame
# of few but enormous rows would otherwise be measured by rendering all of it —
# the allocation the fuse exists to prevent.
_PROBE_ROWS = 8

# Rows rendered to measure the per-row cost once the probe says the frame is
# plausibly inlineable. Enough that a skewed row does not dominate, small enough
# to be free.
_SAMPLE_ROWS = 256

# Applied to a sampled estimate only. Row size varies (a long string, a dense
# polygon), and the sample may miss the heavy end.
_SAMPLING_MARGIN = 1.5


def _for_json(result: pd.DataFrame, *, dropped: str | None) -> pd.DataFrame:
    """The frame as it will be serialized: geometry dropped, or rendered to WKT.

    Shared by the size estimate and the emitted block so the bytes that were
    measured are the bytes that get sent.
    """
    frame: pd.DataFrame = result
    if dropped is not None and dropped in frame.columns:
        frame = frame.drop(columns=[dropped])
    if isinstance(frame, gpd.GeoDataFrame):
        frame = frame.to_wkt()
    return frame


def _to_json(frame: pd.DataFrame) -> str:
    return frame.to_json(orient="records", date_format="iso")


def _rendered(result: pd.DataFrame, *, dropped: str | None) -> tuple[str, int]:
    """The exact text the block would carry, and its encoded size.

    One definition of how the size is measured, so the estimate and the emitted
    block cannot drift apart.
    """
    text = _to_json(_for_json(result, dropped=dropped))
    return text, len(text.encode())


def _strided(result: pd.DataFrame, rows: int) -> pd.DataFrame:
    """Up to ``rows`` rows spread across the frame, not taken from its head.

    A frame whose heavy rows are grouped (a sorted result, an appended page) would
    otherwise be judged by whichever end the sample came from. The stride rounds
    UP: a floor would give stride 1 for any frame under twice ``rows``, making the
    sample the head after all, and would drop the tail of a frame whose length is
    not a multiple of the stride — both in the unsafe direction, where the
    estimate under-reads and the fuse under-fires.
    """
    step = max(1, -(-len(result) // rows))
    return result.iloc[::step].head(rows)


def _emitted_footprint(
    result: pd.DataFrame, *, dropped: str | None, limit: int
) -> tuple[int, str | None]:
    """Estimate the emitted JSON bytes by rendering a bounded sample of rows.

    The size that matters is what goes on the wire, and no in-memory measure
    tracks it. ``memory_usage(deep=True)`` is only one level deep: it reports a
    geometry column as one pointer per row, an object column holding a list or
    dict as that container's own overhead, and a categorical's values once rather
    than once per row — while ``to_json`` serializes all of it. Each under-reads
    by a large factor, always in the unsafe direction.

    So this measures rather than models, in two stages so that neither a wide
    frame nor a short-but-enormous one is rendered whole to be judged:

    1. Render ``_PROBE_ROWS`` rows. If even that extrapolates past ``limit``, the
       frame is already rejected and nothing larger is built.
    2. Otherwise render up to ``_SAMPLE_ROWS`` for a tighter number, scaled by
       ``_SAMPLING_MARGIN``. A frame that fits in the sample is measured exactly.

    Both samples are strided, so the estimate does not depend on where the heavy
    rows sit.

    Args:
        result: The frame about to be inlined.
        dropped: Name of a geometry column that will be omitted from the output,
            and so costs nothing to send.
        limit: The ceiling being tested. Only used to stop early — above it the
            returned estimate is coarse, because its only remaining job is to
            exceed ``limit``.

    Returns:
        The estimated bytes of the emitted rows (an upper bound in practice), and
        the rendered text when the whole frame was rendered to measure it — which
        IS what gets sent, so the caller emits that instead of rendering twice.
        ``None`` when the number came from a sample.
    """
    rows = len(result)
    if rows <= _PROBE_ROWS:
        text, size = _rendered(result, dropped=dropped)
        return size, text

    probe = _strided(result, _PROBE_ROWS)
    _, probe_bytes = _rendered(probe, dropped=dropped)
    coarse = int(probe_bytes / len(probe) * rows * _SAMPLING_MARGIN)
    if coarse > limit:
        return coarse, None

    if rows <= _SAMPLE_ROWS:
        text, size = _rendered(result, dropped=dropped)
        return size, text

    sample = _strided(result, _SAMPLE_ROWS)
    _, sampled_bytes = _rendered(sample, dropped=dropped)
    return int(sampled_bytes / len(sample) * rows * _SAMPLING_MARGIN), None


def build_data_block(
    result: pd.DataFrame,
    *,
    max_bytes: int,
    drop_geometry: bool = False,
) -> TextContent | None:
    """Build the DATA-labeled block carrying the result rows as JSON.

    Args:
        result: The rows to inline. Not mutated — a geometry column is rendered
            to WKT on a copy, so the caller still persists the original with its
            geometry dtype intact.
        max_bytes: Ceiling on the estimated emitted size. Pass the server's
            ``config.max_inline_result_bytes``; there is no default, so a new
            producer cannot inline against a ceiling nobody chose.
        drop_geometry: Omit the geometry column from the inlined rows. WKT
            polygons are far heavier per row than scalars, so a tool whose
            geometry is large (and whose agent-facing value is the attributes)
            can inline the attributes and leave geometry to the handle.

    Returns:
        The content block, or ``None`` when the result is too large to inline or
        cannot be sized — in which case the caller returns a handle only.
    """
    geom = (
        result._geometry_column_name if isinstance(result, gpd.GeoDataFrame) else None
    )
    # Decided once. Sizing a different frame from the one emitted is exactly what
    # ``_for_json`` exists to prevent, so the two must not re-derive it apart.
    # Dropped geometry is never rendered either: WKT for a column about to be
    # discarded is the most expensive work here, and pure waste.
    dropped = geom if drop_geometry else None
    limit = max_bytes
    try:
        footprint, rendered = _emitted_footprint(result, dropped=dropped, limit=limit)
    except Exception:  # noqa: BLE001 — if we can't size it, don't risk inlining
        # Visible at INFO and with the frame: the agent sees the same too-large
        # error here as on the over-fuse branch below, so without this production
        # cannot tell "too big to send" from "could not be measured".
        logger.exception(
            f"Result could not be sized ({getattr(result, 'shape', '?')}); "
            "returning a handle only"
        )
        return None
    if footprint > limit:
        logger.info(
            f"Result too large to inline ({footprint} bytes > {limit}); "
            "returning handle only"
        )
        return None

    return TextContent(
        type="text",
        text=rendered
        if rendered is not None
        else _to_json(_for_json(result, dropped=dropped)),
        annotations=Annotations(
            audience=["user"],
            label=ContentLabels.DATA.value,
        ),
    )


__all__ = ["build_data_block"]
