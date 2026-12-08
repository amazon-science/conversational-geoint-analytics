"""Render the browser's map state as the compact text block the agent reads.

The payload and its flow are described in ``domain/models/map_state.py``.
"""

from __future__ import annotations

from fangorn.entmoot.domain.models.map_state import (
    MapLayerState,
    MapViewportState,
    UIStateSnapshot,
)

MAX_MAPS = 4
"""Maps described per turn. The block rides every turn, so it stays small."""

MAX_LAYERS_PER_MAP = 15
"""Layers per map. A map with more is described by its topmost layers."""

MAX_TITLE_CHARS = 60
"""A dataset title longer than this is cut; the id still names it exactly."""

MAX_ID_CHARS = 48
"""Dataset and viewport ids longer than this are cut (real ids are far shorter)."""

MAX_FIELD_CHARS = 32
"""Column names (weight, color) and style names longer than this are cut."""


def _num(value: float, places: int) -> str:
    """Format ``value`` with at most ``places`` decimals and no trailing zeros."""
    text = f"{value:.{places}f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _inline(value: str | None, max_chars: int | None = None) -> str:
    """``value`` on one line, unable to open or close a tag in the block.

    Every string in the block comes from the browser, and titles, ids and field
    names from dataset metadata, which may be third-party (STAC, ESRI): a
    newline or ``</map_state>`` must not leave the block. With ``max_chars`` the
    result is also cut, so no single value can grow the block.
    """
    text = " ".join((value or "").split())
    text = text.replace("<", "‹").replace(">", "›").replace('"', "'")
    if max_chars is not None and len(text) > max_chars:
        text = text[: max_chars - 1] + "…"
    return text


def _layer_line(index: int, layer: MapLayerState) -> str:
    """One numbered line per layer: id, title, style, color, count."""
    dataset_id = _inline(layer.dataset_id, MAX_ID_CHARS)
    title = _inline(layer.title, MAX_TITLE_CHARS)
    head = f'{index}. {dataset_id} "{title}"' if title else f"{index}. {dataset_id}"
    style = _inline(layer.style, MAX_FIELD_CHARS)
    if layer.weight_field:
        style += f" weighted by {_inline(layer.weight_field, MAX_FIELD_CHARS)}"
    parts = [style]
    if layer.color_field:
        parts.append(f"colored by {_inline(layer.color_field, MAX_FIELD_CHARS)}")
    elif layer.color:
        parts.append(_inline(layer.color, MAX_FIELD_CHARS))
    if layer.loading:
        parts.append("loading")
    elif layer.feature_count is not None:
        count = f"{layer.feature_count:,} features"
        if layer.drawn_count is not None:
            count += f", {layer.drawn_count:,} drawn"
        if layer.truncated:
            count += " (sampled)"
        parts.append(count)
    return f"{head}: {', '.join(parts)}"


def _map_lines(vp: MapViewportState) -> list[str]:
    """The header and layer lines for one map."""
    flags = [f for f, on in (("active", vp.active), ("hidden", not vp.visible)) if on]
    if vp.width and vp.height:
        flags.append(f"{vp.width}x{vp.height}px")
    header = f"Map {_inline(vp.viewport_id, MAX_ID_CHARS)}" + (
        f" ({', '.join(flags)})" if flags else ""
    )
    camera: list[str] = []
    if vp.center is not None:
        camera.append(f"center {_num(vp.center[0], 4)},{_num(vp.center[1], 4)}")
    if vp.zoom is not None:
        camera.append(f"zoom {_num(vp.zoom, 1)}")
    if vp.bounds is not None:
        camera.append("bounds [" + ",".join(_num(v, 4) for v in vp.bounds) + "]")
    if camera:
        header += ": " + ", ".join(camera)
    if not vp.layers:
        return [header, "No layers."]
    # Keep the topmost layers: they are the newest and the ones the user sees.
    dropped = max(len(vp.layers) - MAX_LAYERS_PER_MAP, 0)
    lines = [header, "Layers, bottom to top:"]
    if dropped:
        lines.append(f"... {dropped} lower layers not listed.")
    lines.extend(
        _layer_line(i, layer)
        for i, layer in enumerate(vp.layers[dropped:], dropped + 1)
    )
    return lines


def render_map_state(snapshot: UIStateSnapshot, *, as_of: str) -> str:
    """Render ``snapshot`` as the compact ``<map_state>`` block the agent reads.

    Args:
        snapshot: The browser's description of its open maps.
        as_of: When the browser took it, e.g. ``"turn start"``.

    Returns:
        A short text block: one header per map, then its layers in draw order.
    """
    maps = snapshot.maps[:MAX_MAPS]
    if not maps:
        body = ["No map viewport is open."]
    else:
        body = []
        for vp in maps:
            body.extend(_map_lines(vp))
        dropped = len(snapshot.maps) - len(maps)
        if dropped > 0:
            body.append(f"... and {dropped} more maps.")
    return (
        f'<map_state as_of="{_inline(as_of)}">\n' + "\n".join(body) + "\n</map_state>"
    )


__all__ = [
    "MAX_FIELD_CHARS",
    "MAX_ID_CHARS",
    "MAX_LAYERS_PER_MAP",
    "MAX_MAPS",
    "MAX_TITLE_CHARS",
    "render_map_state",
]
