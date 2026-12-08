"""Map layer styles the UI renders, shared by Xylem and Entmoot.

The map viewport (``packages/ui/app/components/viewports/map-viewport.tsx``)
draws a layer as points, a heatmap or boundaries. Only the heatmap reads a
weight field; only points and boundaries read a color field, which colors each
feature by its value of that column (categorical, with a legend). Any other
style string falls through to points, so a request for a style the map does not
draw, or for a parameter the chosen style ignores, used to be accepted and
change nothing.

Xylem's ``UIAction`` tool rejects such a ``set_layer_style`` request and the
sandbox ``ui`` namespace fails fast on it. Both call
:func:`layer_style_rejection`, so the agent gets the same reason from either
path. ``packages/tests/architecture/test_ui_map_styles.py`` pins
:data:`MAP_LAYER_STYLES` to what the viewport renders.

A layer's appearance (``color``, ``opacity``, ``width``, ``label_field``) is
set by the same action. Those keys are patches: each one given replaces that
setting and the rest keep their current value, so ``style`` may be omitted to
recolor a layer without restyling it. The other layer actions
(``set_layer_visibility``, ``remove_layer``, ``hide_other_layers``,
``clear_layers``) are checked by :func:`layer_action_rejection`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

#: Styles the map viewport renders, in its layer-menu order.
MAP_LAYER_STYLES: tuple[str, ...] = ("points", "heatmap", "boundaries")

#: Styles that read ``weight_field``; every other style ignores it.
WEIGHTED_MAP_LAYER_STYLES: frozenset[str] = frozenset({"heatmap"})

#: Styles that read ``color_field``; every other style ignores it.
COLORED_MAP_LAYER_STYLES: frozenset[str] = frozenset({"points", "boundaries"})

#: Appearance keys of ``set_layer_style``; each one given patches that setting.
LAYER_APPEARANCE_PARAMETERS: frozenset[str] = frozenset({
    "color",
    "opacity",
    "width",
    "label_field",
})

#: Every key a ``set_layer_style`` action may carry.
SET_LAYER_STYLE_PARAMETERS: frozenset[str] = frozenset({
    "action",
    "dataset_id",
    "style",
    "weight_field",
    "color_field",
    *LAYER_APPEARANCE_PARAMETERS,
})

#: Color names the agent may use instead of a hex value, and the hex each one
#: is sent to the map as. The map itself only reads ``#rrggbb``.
MAP_LAYER_NAMED_COLORS: dict[str, str] = {
    "red": "#e41a1c",
    "orange": "#ff7f00",
    "yellow": "#ffd92f",
    "green": "#4daf4a",
    "blue": "#377eb8",
    "purple": "#984ea3",
    "pink": "#f781bf",
    "brown": "#a65628",
    "cyan": "#17becf",
    "magenta": "#e7298a",
    "grey": "#999999",
    "gray": "#999999",
    "black": "#222222",
    "white": "#ffffff",
}

#: Inclusive bounds of a layer's ``width`` (line width and point radius, pixels).
MAP_LAYER_WIDTH_RANGE: tuple[float, float] = (1.0, 20.0)

#: Layer actions other than ``set_layer_style``, with the keys each may carry.
LAYER_ACTION_PARAMETERS: dict[str, frozenset[str]] = {
    "set_layer_visibility": frozenset({"action", "dataset_id", "visible"}),
    "remove_layer": frozenset({"action", "dataset_id"}),
    "hide_other_layers": frozenset({"action", "dataset_id"}),
    "clear_layers": frozenset({"action", "keep_dataset_id"}),
}

_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def _quoted(names: tuple[str, ...] | frozenset[str]) -> str:
    """Join style names as ``'a', 'b'`` for a rejection message."""
    return ", ".join(f"'{name}'" for name in names)


def normalize_layer_color(value: Any) -> str | None:
    """The ``#rrggbb`` a layer color names, ``""`` for a reset, or None if invalid.

    Args:
        value: A hex color (``#rgb`` or ``#rrggbb``), a name from
            :data:`MAP_LAYER_NAMED_COLORS`, or ``""`` to return the layer to
            its automatic color.

    Returns:
        The lowercase ``#rrggbb`` value, ``""`` for a reset, or None when the
        value is not a color the map can draw.
    """
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text == "":
        return ""
    if text in MAP_LAYER_NAMED_COLORS:
        return MAP_LAYER_NAMED_COLORS[text]
    if not _HEX_COLOR.match(text):
        return None
    if len(text) == 4:
        return "#" + "".join(ch * 2 for ch in text[1:])
    return text


def _is_number(value: Any) -> bool:
    """True for an int or float that is not a bool."""
    return isinstance(value, int | float) and not isinstance(value, bool)


def _appearance_rejection(params: Mapping[str, Any]) -> str | None:
    """Why a ``set_layer_style`` appearance key is invalid, or None."""
    if "color" in params and normalize_layer_color(params["color"]) is None:
        names = ", ".join(sorted(MAP_LAYER_NAMED_COLORS))
        return (
            f"color {params['color']!r} is not a color the map can draw. Use a "
            f"hex value such as '#e41a1c', one of: {names}, or '' for the "
            "layer's automatic color."
        )
    if "opacity" in params:
        opacity = params["opacity"]
        if not _is_number(opacity) or not 0 <= opacity <= 1:
            return f"opacity {opacity!r} must be a number from 0 (clear) to 1."
    if "width" in params:
        width = params["width"]
        lo, hi = MAP_LAYER_WIDTH_RANGE
        if not _is_number(width) or not lo <= width <= hi:
            return (
                f"width {width!r} must be a number of pixels from {lo:g} to "
                f"{hi:g} (line width, and point radius)."
            )
    if "label_field" in params:
        label_field = params["label_field"]
        if not isinstance(label_field, str):
            return (
                "'label_field' must be the name of a column, or '' to remove "
                "the labels."
            )
    return None


def layer_style_rejection(params: Mapping[str, Any]) -> str | None:
    """Why a ``set_layer_style`` action cannot be drawn, or None if it can.

    Checks only the action's own parameters; whether the dataset exists and is
    spatial is the caller's concern.

    Args:
        params: The action object (its ``action`` and ``dataset_id`` keys are
            allowed but not inspected).

    Returns:
        A rejection reason naming what the map supports, or None when the map
        renders the requested style.
    """
    supported = _quoted(MAP_LAYER_STYLES)
    weighted = _quoted(tuple(sorted(WEIGHTED_MAP_LAYER_STYLES)))
    colored = _quoted(
        tuple(s for s in MAP_LAYER_STYLES if s in COLORED_MAP_LAYER_STYLES)
    )

    unknown = sorted(set(params) - SET_LAYER_STYLE_PARAMETERS)
    if unknown:
        return (
            f"unrecognised parameter(s) {_quoted(tuple(unknown))}. "
            "'set_layer_style' accepts only dataset_id, style "
            f"({supported}), weight_field ({weighted} only), color_field "
            f"({colored} only; colors each feature by that column's value), "
            "color, opacity, width and label_field."
        )

    style = params.get("style")
    if style is None:
        if params.get("weight_field") is not None or (
            params.get("color_field") is not None
        ):
            return (
                "'weight_field' and 'color_field' are part of the style: give "
                f"'style' with them. Supported styles: {supported}."
            )
        if not any(key in params for key in LAYER_APPEARANCE_PARAMETERS):
            return (
                "'set_layer_style' needs a 'style' or at least one of color, "
                f"opacity, width, label_field. Supported styles: {supported}."
            )
        return _appearance_rejection(params)
    if not isinstance(style, str) or style not in MAP_LAYER_STYLES:
        return (
            f"style {style!r} is not one the map renders. Supported styles: "
            f"{supported}."
        )

    weight_field = params.get("weight_field")
    if weight_field is not None:
        if style not in WEIGHTED_MAP_LAYER_STYLES:
            return (
                f"'weight_field' only applies to the {weighted} style; the "
                f"'{style}' style ignores it. Drop weight_field, or use {weighted}."
            )
        if not isinstance(weight_field, str) or not weight_field:
            return "'weight_field' must be the name of a numeric column."

    color_field = params.get("color_field")
    if color_field is not None:
        if style not in COLORED_MAP_LAYER_STYLES:
            return (
                f"'color_field' only applies to the {colored} styles; the "
                f"'{style}' style ignores it. Drop color_field, or use {colored}."
            )
        if not isinstance(color_field, str) or not color_field:
            return "'color_field' must be the name of a column."
    return _appearance_rejection(params)


def layer_action_rejection(params: Mapping[str, Any]) -> str | None:
    """Why a layer action other than ``set_layer_style`` is malformed, or None.

    Checks only the action's own keys; whether a named dataset exists and is
    spatial is the caller's concern.

    Args:
        params: The action object; its ``action`` must be a key of
            :data:`LAYER_ACTION_PARAMETERS`.

    Returns:
        A rejection reason, or None when the action is well formed.
    """
    action = str(params.get("action"))
    allowed = LAYER_ACTION_PARAMETERS[action]
    unknown = sorted(set(params) - allowed)
    if unknown:
        accepted = _quoted(tuple(sorted(allowed - {"action"}))) or "no parameters"
        return (
            f"unrecognised parameter(s) {_quoted(tuple(unknown))}. "
            f"'{action}' accepts only {accepted}."
        )
    if action == "set_layer_visibility" and not isinstance(params.get("visible"), bool):
        return "'set_layer_visibility' requires 'visible': true or false."
    keep = params.get("keep_dataset_id")
    if action == "clear_layers" and keep is not None:
        if not isinstance(keep, str) or not keep:
            return "'keep_dataset_id' must be a dataset ID, or omitted."
    return None


def _missing_column_reason(field: str, columns: Iterable[str], use: str) -> str | None:
    """Why ``field`` is not one of ``columns``, or None when it is."""
    names = list(columns)
    if field in names:
        return None
    shown = ", ".join(names[:12]) + (", ..." if len(names) > 12 else "")
    return (
        f"the dataset has no column '{field}', so it cannot be {use} it. "
        f"Its columns: {shown}."
    )


def color_field_rejection(color_field: str, columns: Iterable[str]) -> str | None:
    """Why ``color_field`` cannot color a dataset with these columns, or None.

    Args:
        color_field: The requested column.
        columns: The dataset's column names.

    Returns:
        A rejection reason listing a few of the dataset's columns, or None when
        the column exists.
    """
    return _missing_column_reason(color_field, columns, "colored by")


def label_field_rejection(label_field: str, columns: Iterable[str]) -> str | None:
    """Why ``label_field`` cannot label a dataset with these columns, or None.

    Args:
        label_field: The requested column (``""`` removes labels and always
            passes).
        columns: The dataset's column names.

    Returns:
        A rejection reason listing a few of the dataset's columns, or None when
        the column exists or the labels are being removed.
    """
    if label_field == "":
        return None
    return _missing_column_reason(label_field, columns, "labelled by")


__all__ = [
    "COLORED_MAP_LAYER_STYLES",
    "LAYER_ACTION_PARAMETERS",
    "LAYER_APPEARANCE_PARAMETERS",
    "MAP_LAYER_NAMED_COLORS",
    "MAP_LAYER_STYLES",
    "MAP_LAYER_WIDTH_RANGE",
    "SET_LAYER_STYLE_PARAMETERS",
    "WEIGHTED_MAP_LAYER_STYLES",
    "color_field_rejection",
    "label_field_rejection",
    "layer_action_rejection",
    "layer_style_rejection",
    "normalize_layer_color",
]
