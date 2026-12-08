"""What the user's map viewports show, as the browser reports it.

The agent draws on the map through ``ui.*`` actions but cannot see the result:
Xylem only says whether an action was *accepted*. The browser therefore
describes each open map — its layers in draw order, the camera and the visible
extent — and that description reaches the agent twice:

* with every chat turn (``AgentExecutionParams.ui_state``), appended to the
  turn's text as a compact ``<map_state>`` block when any map shows a layer
  (the full state is always seeded for ``ui.state()``), and
* mid-turn, after the browser applies the turn's UI actions: it reports the new
  state to ``PUT /executions/{id}/ui-state`` and ``ui.state()`` reads it back.

Every collection is bounded so a malformed or hostile client cannot spend the
agent's context window.

Adding a per-layer field (e.g. visibility, opacity):

1. one optional field on :class:`MapLayerState`;
2. one clause in ``_layer_line`` in ``domain/map_state_render.py``, passing any
   string through ``_inline`` with a length cap;
3. ``make codegen-types``: ``layerState`` returns the generated
   ``MapLayerState`` type, so the new key fails the type check until then;
4. one key in ``layerState`` in ``packages/ui/app/lib/map/map-state-snapshot.ts``;
5. for a fact only the mounted map knows (like ``featureCount``): a member on
   ``MapLayerRuntime`` in ``lib/map/map-runtime-store.ts``, passed from
   ``useReportLayerRuntime`` in ``components/viewports/map-viewport.tsx``.
   Without it the field is always null.

Clients that omit the field stay valid.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from fangorn.heartwood.mcp import MAP_LAYER_STYLES

_ID_MAX_CHARS = 200
_FIELD_MAX_CHARS = 200
_HARD_TITLE_CHARS = 500
_HARD_MAX_MAPS = 16
_HARD_MAX_LAYERS = 200
"""Hard request caps, well above the render caps in ``map_state_render``: a
payload beyond them is malformed and rejected, while one merely above the
render caps is described in part. They bound what is parsed and stored; the
render caps alone bound what reaches the model."""


class MapLayerState(BaseModel):
    """One layer as the browser draws it."""

    model_config = ConfigDict(extra="ignore")

    dataset_id: str = Field(max_length=_ID_MAX_CHARS)
    title: str | None = Field(
        default=None,
        max_length=_HARD_TITLE_CHARS,
        description="Dataset title. Over-long titles are truncated, not rejected.",
    )
    style: str = Field(
        default="points",
        max_length=40,
        description="Rendering style: " + ", ".join(MAP_LAYER_STYLES) + ".",
    )
    weight_field: str | None = Field(default=None, max_length=_FIELD_MAX_CHARS)
    color_field: str | None = Field(
        default=None,
        max_length=_FIELD_MAX_CHARS,
        description="Column coloring each feature; absent when drawn in one color.",
    )
    color: str | None = Field(
        default=None,
        max_length=32,
        description="The layer's base color as #rrggbb.",
    )
    feature_count: int | None = Field(
        default=None,
        ge=0,
        description="Features the browser loaded for this layer; null until loaded.",
    )
    drawn_count: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Features handed to the renderer after the map's spatial extent and "
            "heatmap filters, before any time filter; null until known or from "
            "older clients. Differs from feature_count when features were "
            "loaded but not drawn."
        ),
    )
    truncated: bool = Field(
        default=False,
        description="The browser loaded a sample: the dataset has more features.",
    )
    loading: bool = Field(
        default=False,
        description="Data is still loading, so feature_count is not final.",
    )


class MapViewportState(BaseModel):
    """One open map viewport."""

    model_config = ConfigDict(extra="ignore")

    viewport_id: str = Field(max_length=_ID_MAX_CHARS)
    active: bool = Field(
        default=False,
        description="The map agent UI actions target (the active or first map).",
    )
    visible: bool = Field(
        default=True,
        description="False when another viewport is maximized over this one.",
    )
    width: int | None = Field(default=None, ge=0, description="Width in CSS pixels.")
    height: int | None = Field(default=None, ge=0, description="Height in pixels.")
    center: tuple[float, float] | None = Field(
        default=None, description="Camera center as [longitude, latitude]."
    )
    zoom: float | None = None
    bounds: tuple[float, float, float, float] | None = Field(
        default=None,
        description="Visible extent as [min_lon, min_lat, max_lon, max_lat].",
    )
    layers: list[MapLayerState] = Field(
        default_factory=list,
        max_length=_HARD_MAX_LAYERS,
        description="Layers in draw order: the first is drawn first, the last on top.",
    )


class UIStateSnapshot(BaseModel):
    """Every open map viewport, as the browser reports it."""

    model_config = ConfigDict(extra="ignore")

    maps: list[MapViewportState] = Field(
        default_factory=list,
        max_length=_HARD_MAX_MAPS,
        description="Open map viewports. Empty when no map is open.",
    )

    @property
    def has_layers(self) -> bool:
        """Whether any open map draws at least one layer."""
        return any(vp.layers for vp in self.maps)


class UIStateReport(BaseModel):
    """A browser's mid-turn report of the map after applying UI actions."""

    applied_ui_actions: int = Field(
        ge=0,
        description=(
            "How many of this execution's UI actions the browser has applied. "
            "ui.state() waits until this covers every action the turn emitted."
        ),
    )
    state: UIStateSnapshot


class StoredUIState(UIStateReport):
    """The latest map state held for one execution."""

    from_browser: bool = Field(
        description=(
            "True once the browser reported mid-turn; False while only the "
            "state sent with the turn is known."
        ),
    )


__all__ = [
    "MapLayerState",
    "MapViewportState",
    "StoredUIState",
    "UIStateReport",
    "UIStateSnapshot",
]
