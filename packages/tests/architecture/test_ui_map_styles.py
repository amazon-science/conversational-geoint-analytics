"""Xylem's map layer styles must be the ones the map viewport renders.

``fangorn.heartwood.mcp.map_layer_styles.MAP_LAYER_STYLES`` is what Xylem's ``UIAction``
accepts for ``set_layer_style`` and what the sandbox ``ui`` SDK lets through. The
map (``map-viewport.tsx``) draws anything it does not recognise as plain points,
so a style accepted here but not drawn there is reported to the agent as applied
while the map does not change (#1190). The UI cannot import Python, so the two
are pinned here.
"""

from __future__ import annotations

import re
from pathlib import Path

from fangorn.heartwood.mcp.map_layer_styles import (
    COLORED_MAP_LAYER_STYLES,
    LAYER_ACTION_PARAMETERS,
    MAP_LAYER_STYLES,
    MAP_LAYER_WIDTH_RANGE,
    WEIGHTED_MAP_LAYER_STYLES,
)

VIEWPORTS_DIR = (
    Path(__file__).resolve().parents[3]
    / "packages"
    / "ui"
    / "app"
    / "components"
    / "viewports"
)
MAP_VIEWPORT_TSX = VIEWPORTS_DIR / "map-viewport.tsx"
#: The Layers panel, which owns the per-layer style menu.
MAP_LAYERS_PANEL_TSX = VIEWPORTS_DIR / "map-layers-panel.tsx"


def _source() -> str:
    return MAP_VIEWPORT_TSX.read_text()


def _layer_menu_styles(source: str) -> tuple[str, ...]:
    """The ``<option>`` values of the layer-style ``<select>``."""
    menu = re.search(r"<select\s+value=\{currentStyle\}.*?</select>", source, re.S)
    assert menu, f"no layer-style <select> found in {MAP_LAYERS_PANEL_TSX.name}"
    return tuple(re.findall(r'<option value="([^"]+)">', menu.group(0)))


def _styles_branched_on(source: str) -> set[str]:
    """Every style literal the layer renderer compares ``layerStyle`` against."""
    return set(re.findall(r'layerStyle\s*[!=]==\s*"([^"]+)"', source))


def test_the_layer_menu_offers_exactly_the_styles_xylem_accepts() -> None:
    assert _layer_menu_styles(MAP_LAYERS_PANEL_TSX.read_text()) == MAP_LAYER_STYLES


def test_a_layer_with_no_style_is_drawn_and_listed_as_points() -> None:
    """A saved layer missing its style must read as the fall-through style."""
    assert '?? "points"' in MAP_LAYERS_PANEL_TSX.read_text()


def test_the_renderer_branches_on_every_non_default_style_and_no_other() -> None:
    """``points`` is the fall-through; every other accepted style needs a branch,
    and a branch for a style Xylem rejects means the set here is stale."""
    source = _source()
    branched = _styles_branched_on(source)

    assert branched <= set(MAP_LAYER_STYLES), (
        f"map-viewport.tsx draws styles Xylem rejects: "
        f"{sorted(branched - set(MAP_LAYER_STYLES))}"
    )
    assert set(MAP_LAYER_STYLES) - {"points"} <= branched


def _branch_body(source: str, style: str) -> tuple[int, int]:
    """Start and end offsets of the ``if (layerStyle === "<style>") { ... }`` block."""
    match = re.search(rf'if \(layerStyle === "{style}"\) \{{', source)
    assert match, f"no {style} branch in {MAP_VIEWPORT_TSX.name}"
    depth = 0
    for offset in range(match.end() - 1, len(source)):
        depth += {"{": 1, "}": -1}.get(source[offset], 0)
        if depth == 0:
            return match.start(), offset
    raise AssertionError(f"unbalanced {style} branch in {MAP_VIEWPORT_TSX.name}")


def test_weight_field_is_read_only_by_the_weighted_styles() -> None:
    """A ``weight_field`` Xylem accepts for a style the renderer never reads it in
    would be dropped silently, which is the bug this set exists to prevent."""
    source = _source()
    branches = [_branch_body(source, style) for style in WEIGHTED_MAP_LAYER_STYLES]
    # Reads are ``weightField`` used as a value. Its destructuring from the raw
    # style string and the hook dependency list both follow ``layerStyle, ``.
    reads = [
        m.start()
        for m in re.finditer(r"\bweightField\b", source)
        if not source[: m.start()].endswith("layerStyle, ")
    ]

    assert reads, "map-viewport.tsx no longer reads weightField at all"
    assert all(any(lo < r < hi for lo, hi in branches) for r in reads)


def test_color_field_is_read_only_outside_the_styles_that_ignore_it() -> None:
    """Xylem accepts ``color_field`` for points and boundaries only (#1194).

    Both draw through the GeoJSON layer (and points through the binary path)
    outside the heatmap branch, so the heatmap branch must never read it, and
    the per-feature color must actually come from it.
    """
    source = _source()
    ignoring = set(MAP_LAYER_STYLES) - COLORED_MAP_LAYER_STYLES
    assert ignoring == set(WEIGHTED_MAP_LAYER_STYLES)
    for style in ignoring:
        lo, hi = _branch_body(source, style)
        assert "colorField" not in source[lo:hi]
        assert "colorScale" not in source[lo:hi]

    assert "colorScale.colorOf((f.properties ?? {})[colorField])" in source
    assert (
        "arrowToBinaryPoints(arrowBuffer, temporalField, color, colorField)" in source
    )
    assert "<MapLegend layers={legendLayers} />" in source


UI_DIR = VIEWPORTS_DIR.parents[1]
MAP_STATE_TS = UI_DIR / "lib" / "store" / "map-state.ts"
UI_ACTION_HANDLER_TS = UI_DIR / "lib" / "store" / "ui-action-handler.ts"


def test_the_ui_width_range_is_heartwoods() -> None:
    """Xylem accepts widths in heartwood's range; the UI drops any outside its own."""
    match = re.search(
        r"MAP_LAYER_WIDTH_RANGE: readonly \[number, number\] = \[(\d+(?:\.\d+)?), "
        r"(\d+(?:\.\d+)?)\]",
        MAP_STATE_TS.read_text(),
    )
    assert match, f"no MAP_LAYER_WIDTH_RANGE literal in {MAP_STATE_TS.name}"
    assert (float(match.group(1)), float(match.group(2))) == MAP_LAYER_WIDTH_RANGE


def test_every_layer_action_xylem_accepts_is_handled_by_the_ui() -> None:
    """An action Xylem accepts but the UI has no case for changes nothing."""
    handled = set(re.findall(r'case "([a-z_]+)":', UI_ACTION_HANDLER_TS.read_text()))
    missing = (set(LAYER_ACTION_PARAMETERS) | {"set_layer_style"}) - handled
    assert not missing, f"ui-action-handler.ts has no case for {sorted(missing)}"
