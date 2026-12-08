"""SDK ``ui`` namespace for validated workspace UI actions.

The model works with live ``WorkspaceObject`` handles inside ``execute_python``.
UI actions belong on the same side of that boundary: this namespace extracts
the handle's exact id, asks Xylem to validate the action, and emits browser
events only for actions Xylem accepted. The model never has to transcribe a
dataset id into a separate native tool call.

Xylem is the single authority on whether an action is legal — the browser
applies what it receives rather than re-deciding against a lagging cache. That
makes this namespace's return value the honest signal: a call that changed
nothing raises :class:`UIActionRejected` instead of returning a report the
model could mistake for success.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any

from pydantic import BaseModel

from fangorn.entmoot.domain.local_tool_suites import (
    MAP_STATE_INVOKE_TIMEOUT,
    tool_for,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import (
    layer_action_rejection,
    layer_style_rejection,
    normalize_layer_color,
)

try:
    # Preferred: the format shared with Xylem's producer, so a wording change
    # cannot silently stop this parser from matching.
    from fangorn.heartwood.mcp import ACCEPTED_ACTION_PATTERN
except ImportError:  # pragma: no cover - only on a heartwood predating the move
    # Entmoot must import even against an older heartwood: the CI dev image
    # bakes a `src/` snapshot and re-syncs the venv from THAT copy, so a
    # heartwood added in the same change may not be present at import time. A
    # hard import would break every entmoot test, not just the UI ones. Keep a
    # literal fallback identical to the shared pattern; the contract test in
    # ``test_ui_namespace.py`` pins the two together whenever both are current.
    ACCEPTED_ACTION_PATTERN = re.compile(
        r"^(?P<index>\d+)\.\s+(?P<action>\S+)\s+—\s+UI action requested\.$"
    )

_UI_ACTION_TOOL = "xylem-workspace_UIAction"
_SNAPSHOT_ACTION = "capture_map_snapshot"
# Accepted actions that change what the map shows; their result reminds the
# agent it can look at the outcome before describing it.
_MAP_CHANGING_ACTIONS = frozenset({
    "set_active_dataset",
    "set_layer_style",
    "filter_dataset",
    "fit_to_data",
    "fit_to_bounds",
    "set_map_view",
})
_SNAPSHOT_NUDGE = (
    "The map changed. Before you describe it, look at it: call ui.snapshot() "
    "and fix the view if it is cluttered or misses the data."
)
# Bounds on the longest edge of the capture. ~800px keeps a JPEG near
# 50-150 KB and roughly 600-900 image tokens; past ~1280 the extra detail buys
# little for judging clutter and costs every later model call in the turn.
_SNAPSHOT_DEFAULT_MAX_SIZE = 800
_SNAPSHOT_MIN_SIZE = 256
_SNAPSHOT_MAX_SIZE = 1280
_IMAGE_FORMATS = {"image/jpeg": "jpeg", "image/png": "png"}
_MAP_STATE_TOOL = tool_for("ui.state")
_DATASET_HANDLE_ACTIONS = frozenset({
    "set_active_dataset",
    "filter_dataset",
    "set_layer_style",
    "open_dataset",
    "set_layer_visibility",
    "remove_layer",
    "hide_other_layers",
})


class UIActionRejected(RuntimeError):
    """Raised when Xylem accepted none of the requested UI actions.

    Surfaced to the model as a tool error so a rejected request can never be
    narrated as a completed one. Carries Xylem's per-action report, which names
    the reason (missing dataset, no spatial dimension) the model should act on.
    """


class MapSnapshotUnavailable(RuntimeError):
    """Raised when ``ui.snapshot()`` gets no picture back.

    No browser is watching (a scheduled or saved-script run), the browser did
    not answer in time, or it answered that it could not capture the map (no
    map open). The message says which, so the model reports it honestly
    instead of describing a map it never saw.
    """


def _extract_dataset_id(dataset: Any) -> str:
    """Extract an exact dataset id from a workspace handle or reference."""
    if isinstance(dataset, str):
        raise ValueError(
            "`dataset` must be a WorkspaceObject handle or workspace reference, "
            "not an id string. Pass the live object; do not transcribe its id."
        )
    elif isinstance(dataset, BaseModel):
        dataset_id = getattr(dataset, "id", None)
    elif isinstance(dataset, dict):
        dataset_id = dataset.get("id")
    else:
        dataset_id = getattr(dataset, "id", None)

    if isinstance(dataset_id, str) and dataset_id.strip():
        return dataset_id
    raise ValueError(
        "`dataset` must be a WorkspaceObject handle or workspace reference with "
        "a usable id. Pass the object returned by data.sources.*, analytics.*, "
        "or workspace.find(...)[0]; do not transcribe its id."
    )


def _layer_style_action(
    dataset_id: str,
    style: str | None,
    weight_field: str | None,
    color_field: str | None = None,
    *,
    color: str | None = None,
    opacity: float | None = None,
    width: float | None = None,
    label_field: str | None = None,
) -> dict[str, Any]:
    """Build a ``set_layer_style`` action, failing fast on one the map can't draw.

    Uses the same check, and so the same reason, as Xylem's ``UIAction`` tool.

    Args:
        dataset_id: Exact id extracted from the dataset handle.
        style: Requested rendering style, or None to keep the current one.
        weight_field: Optional numeric column for the heatmap.
        color_field: Optional column whose value colors each feature (points
            and boundaries).
        color: Optional layer color (hex or a name; ``""`` = automatic).
        opacity: Optional opacity from 0 to 1.
        width: Optional line width and point radius in pixels (1-20).
        label_field: Optional column drawn as a label (``""`` = no labels).

    Returns:
        The action object to send to Xylem.

    Raises:
        ValueError: The map does not render ``style``, ``weight_field`` or
            ``color_field`` was given for a style that ignores it, or an
            appearance value is out of range.
    """
    action: dict[str, Any] = {"action": "set_layer_style", "dataset_id": dataset_id}
    optional = {
        "style": style,
        "weight_field": weight_field,
        "color_field": color_field,
        "color": color,
        "opacity": opacity,
        "width": width,
        "label_field": label_field,
    }
    action.update({key: value for key, value in optional.items() if value is not None})
    reason = layer_style_rejection(action)
    if reason is not None:
        raise ValueError(reason)
    return action


def _normalize_colors(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Send every ``set_layer_style`` color as the ``#rrggbb`` the map reads.

    Runs on every path to Xylem (typed helpers and ``ui.request``), so a named
    or short-hex color Xylem accepts can never reach the browser unreadable.
    An invalid color is left as is for Xylem to reject with its reason.
    """
    normalized: list[dict[str, Any]] = []
    for action in actions:
        if action.get("action") == "set_layer_style" and "color" in action:
            color = normalize_layer_color(action["color"])
            if color is not None:
                action = {**action, "color": color}
        normalized.append(action)
    return normalized


def _has_appearance(*values: Any) -> bool:
    """True when any appearance argument was given."""
    return any(value is not None for value in values)


def _validate_bbox(
    bbox: list[float] | tuple[float, float, float, float],
) -> list[float]:
    """Validate and normalize a bounding box to ``[minLon, minLat, maxLon, maxLat]``.

    Coordinates follow the platform ``[longitude, latitude]`` convention.

    Raises:
        ValueError: If the box is not four numbers with min <= max on each
            axis, or any coordinate falls outside its valid range.
    """
    try:
        values = [float(v) for v in bbox]
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "`bbox` must be four numbers [min_lon, min_lat, max_lon, max_lat]."
        ) from exc
    if len(values) != 4:
        raise ValueError(
            "`bbox` must have exactly four values [min_lon, min_lat, max_lon, max_lat]."
        )
    min_lon, min_lat, max_lon, max_lat = values
    if min_lon > max_lon or min_lat > max_lat:
        raise ValueError(
            "`bbox` must be [min_lon, min_lat, max_lon, max_lat] with "
            f"min <= max on each axis; got {values}."
        )
    if not (-180 <= min_lon <= 180 and -180 <= max_lon <= 180):
        raise ValueError(f"`bbox` longitudes must be within [-180, 180]; got {values}.")
    if not (-90 <= min_lat <= 90 and -90 <= max_lat <= 90):
        raise ValueError(f"`bbox` latitudes must be within [-90, 90]; got {values}.")
    return values


def _dataset_extent(dataset: Any) -> list[float] | None:
    """Best-effort read of a handle's spatial data extent.

    Returns ``dataset.dimensions.spatial.extent`` (``[min_lon, min_lat,
    max_lon, max_lat]``) when present and well-formed, else ``None``. Reads
    defensively through ``getattr``/``.get`` so a malformed, non-spatial, or
    id-only handle yields ``None`` ("can't check")
    """

    def _attr(obj: Any, name: str) -> Any:
        if obj is None:
            return None
        if isinstance(obj, dict):
            return obj.get(name)
        return getattr(obj, name, None)

    extent = _attr(_attr(_attr(dataset, "dimensions"), "spatial"), "extent")
    if (
        isinstance(extent, (list, tuple))
        and len(extent) == 4
        and all(isinstance(v, (int, float)) for v in extent)
    ):
        return [float(v) for v in extent]
    return None


def _warn_if_bbox_outside_extent(bbox: list[float], dataset: Any) -> None:
    """Log a warning when ``bbox`` falls outside the dataset's data extent."""
    extent = _dataset_extent(dataset)
    if extent is None:
        return
    data_min_lon, data_min_lat, data_max_lon, data_max_lat = extent
    box_min_lon, box_min_lat, box_max_lon, box_max_lat = bbox
    if (
        box_min_lon < data_min_lon
        or box_min_lat < data_min_lat
        or box_max_lon > data_max_lon
        or box_max_lat > data_max_lat
    ):
        logger.warning(
            "ui bbox {bbox} falls outside the dataset's data extent {extent}; "
            "if this box was recalled rather than computed, derive it from the "
            "data (ST_Extent / MIN/MAX of the coordinates) or from "
            "dataset.dimensions.spatial.query_extent instead.",
            bbox=bbox,
            extent=extent,
        )


def _result_text(result: Any) -> str:
    """Normalize an invoker UIAction result to its text report."""
    if isinstance(result, str):
        return result
    if not isinstance(result, dict):
        return ""
    text = result.get("text")
    if isinstance(text, str):
        return text
    items = result.get("items")
    if isinstance(items, list):
        return "\n".join(str(item) for item in items)
    return ""


def _accepted_action_indexes(report: str, actions: list[dict[str, Any]]) -> set[int]:
    """Return zero-based indexes Xylem explicitly reported as accepted.

    Parses via the shared ``ACCEPTED_ACTION_PATTERN`` rather than a local copy
    of Xylem's wording: this parse is what authorizes a browser effect, so a
    silent producer/consumer drift would disarm UI emission entirely.
    """
    accepted: set[int] = set()
    for line in report.splitlines():
        match = ACCEPTED_ACTION_PATTERN.match(line.strip())
        if match is None:
            continue
        index = int(match.group("index")) - 1
        if not 0 <= index < len(actions):
            continue
        # Bind acceptance to both the numbered position and action name. A
        # malformed/unexpected server report must never emit a different effect.
        if actions[index].get("action") == match.group("action"):
            accepted.add(index)
    return accepted


class UINamespace(SandboxNamespace):
    """SDK ui.* namespace for validated browser effects."""

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker
        # UI actions this turn has sent to the browser. ui.state() waits until
        # the browser reports having applied at least this many.
        self._emitted = 0

    def request(self, actions: list[dict[str, Any]] | dict[str, Any]) -> dict[str, Any]:
        """Request one or more UI actions after Xylem validation.

        Prefer the typed helpers below for dataset actions so a live
        WorkspaceObject supplies the exact id. This generic method is useful
        for batching viewport-only actions. For a dataset action, pass the
        handle as ``dataset``; the SDK replaces it with ``dataset_id``.

        Args:
            actions: One action dict or a list in execution order.

        Returns:
            The Xylem accepted/rejected report.
        """
        items = actions if isinstance(actions, list) else [actions]
        normalized: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Each UI action must be a dict.")
            action = dict(item)
            action_name = action.get("action")
            if action_name in _DATASET_HANDLE_ACTIONS:
                if "dataset" not in action:
                    raise ValueError(
                        f"`{action_name}` requires a `dataset` WorkspaceObject "
                        "handle, not a hand-written `dataset_id`. Pass the live "
                        "handle or use the matching typed ui.* helper."
                    )
                action["dataset_id"] = _extract_dataset_id(action.pop("dataset"))
            normalized.append(action)

        return self._request(normalized)

    def _request(self, actions: list[dict[str, Any]]) -> dict[str, Any]:
        """Invoke Xylem with normalized action dicts and emit accepted effects.

        Raises:
            UIActionRejected: If Xylem accepted none of the requested actions.
        """
        actions = _normalize_colors(actions)
        result = self._invoker.invoke(
            _UI_ACTION_TOOL,
            {"actions": json.dumps(actions)},
        )
        report = _result_text(result)
        accepted = _accepted_action_indexes(report, actions)
        for index in sorted(accepted):
            action = actions[index]
            self._invoker.emit_ui_action(
                str(action["action"]),
                {key: value for key, value in action.items() if key != "action"},
            )
            self._emitted += 1

        if len(accepted) != len(actions):
            logger.warning(
                "Xylem rejected or did not confirm UI actions",
                requested=len(actions),
                accepted=len(accepted),
                report=report,
            )

        # A call that changed nothing must not read as success. Returning the
        # report let the model narrate "the map now shows X" after a total
        # rejection; raising makes the failure impossible to miss and gives the
        # model Xylem's reason to act on. A partial success still returns —
        # some effect did reach the browser, and the report names the rest.
        if actions and not accepted:
            raise UIActionRejected(
                "No UI action was applied — Xylem rejected every requested "
                f"action. Do not tell the user the workspace changed.\n{report}"
            )
        if (
            isinstance(result, dict)
            and self._invoker.can_request_map_snapshot
            and any(actions[i].get("action") in _MAP_CHANGING_ACTIONS for i in accepted)
        ):
            result["note"] = _SNAPSHOT_NUDGE
        return result

    def state(self, *, wait: bool = True) -> dict[str, Any]:
        """Read what the user's maps show now, as the browser drew it.

        The turn's text already carries a ``<map_state>`` block from when the
        user sent it. Call this AFTER your own ``ui.*`` map actions to see their
        result: it waits (up to a few seconds) until the browser has applied
        every action this turn sent and finished loading the layers, then
        returns its report — the layers in draw order with style, color and
        feature count, the camera and the visible bounds of each open map.

        Args:
            wait: Wait for the browser to apply this turn's actions. False
                returns the latest report at once.

        Returns:
            ``{"text", "current"}`` — ``text`` is the compact ``<map_state>``
            block to read; ``current`` is False when the browser has not
            confirmed every action yet (treat ``text`` as possibly out of
            date). To act on a layer, use the handle you drew it with.
        """
        result = self._invoker.invoke(
            _MAP_STATE_TOOL,
            # The server waits its configured map_state_wait_s unless told 0.
            {"min_applied": self._emitted, **({} if wait else {"wait_seconds": 0})},
            timeout=MAP_STATE_INVOKE_TIMEOUT,
        )
        return result if isinstance(result, dict) else {"text": _result_text(result)}

    def show(
        self,
        dataset: Any,
        *,
        fit: bool = True,
        bbox: list[float] | tuple[float, float, float, float] | None = None,
        style: str | None = None,
        weight_field: str | None = None,
        color_field: str | None = None,
        color: str | None = None,
        opacity: float | None = None,
        width: float | None = None,
        label_field: str | None = None,
    ) -> dict[str, Any]:
        """Show a workspace dataset on the map using its exact handle id.

        Also re-shows the layer if it was hidden.

        Args:
            dataset: WorkspaceObject handle or workspace reference.
            fit: Also fit the map to the active dataset bounds. Ignored when
                ``bbox`` is given (an explicit extent supersedes the layer fit).
            bbox: Optional explicit extent ``[min_lon, min_lat, max_lon,
                max_lat]`` to frame instead of the whole layer so the map
                lands on the relevant area, not the full raw dataset.
            style: Optional rendering style: points, heatmap, or boundaries.
            weight_field: Optional numeric field weighting the heatmap. Only
                valid with ``style="heatmap"``.
            color_field: Optional column whose value colors each feature, with
                a legend (a category, cluster or entity id). Only valid with
                ``style="points"`` or ``style="boundaries"``.
            color: Optional layer color, see :meth:`style`.
            opacity: Optional opacity from 0 to 1, see :meth:`style`.
            width: Optional line width / point radius in pixels (1-20).
            label_field: Optional column drawn as a label on each feature.

        Returns:
            The Xylem accepted/rejected report.

        Raises:
            ValueError: ``style`` is not one the map renders, ``weight_field``
                or ``color_field`` was given for a style that ignores it, or an
                appearance value is out of range.
        """
        dataset_id = _extract_dataset_id(dataset)
        actions: list[dict[str, Any]] = [
            {"action": "set_active_dataset", "dataset_id": dataset_id}
        ]
        if style is not None or _has_appearance(color, opacity, width, label_field):
            if style is None and (weight_field is not None or color_field is not None):
                raise ValueError(
                    "`weight_field` and `color_field` need `style` "
                    '("heatmap", or "points"/"boundaries").'
                )
            actions.append(
                _layer_style_action(
                    dataset_id,
                    style,
                    weight_field,
                    color_field,
                    color=color,
                    opacity=opacity,
                    width=width,
                    label_field=label_field,
                )
            )
        elif weight_field is not None:
            raise ValueError('`weight_field` needs `style="heatmap"`.')
        elif color_field is not None:
            raise ValueError(
                '`color_field` needs `style="points"` or `style="boundaries"`.'
            )
        if bbox is not None:
            # An explicit extent supersedes the whole-layer fit.
            validated = _validate_bbox(bbox)
            _warn_if_bbox_outside_extent(validated, dataset)
            actions.append({"action": "fit_to_bounds", "bbox": validated})
        elif fit:
            actions.append({"action": "fit_to_data"})
        return self._request(actions)

    def fit_bounds(
        self,
        bbox: list[float] | tuple[float, float, float, float],
        dataset: Any = None,
    ) -> dict[str, Any]:
        """Frame the map on an explicit geographic extent.

        Use this to point the map at the area that matters — the extent of a
        filtered region, a hotspot, or a selected subset — rather than leaving
        it fit to the whole raw layer. COMPUTE the extent (``ST_Extent`` /
        ``MIN``/``MAX`` of the coordinates in SQL, or read
        ``dataset.dimensions.spatial.query_extent`` for a fetch-by-area result);
        do NOT recall or type a box from memory. Pass the ``dataset`` handle so
        the SDK can warn when the box falls outside its data extent — the
        signature of a recalled rather than computed box.

        Args:
            bbox: Extent as ``[min_lon, min_lat, max_lon, max_lat]`` (the
                platform's ``[longitude, latitude]`` order).
            dataset: Optional WorkspaceObject handle the box frames. When given
                and it carries a spatial data extent, a box falling outside that
                extent is logged as a warning (never rejected — padding or a
                queried-area box can legitimately exceed the data extent).

        Returns:
            The Xylem accepted/rejected report.
        """
        validated = _validate_bbox(bbox)
        if dataset is not None:
            _warn_if_bbox_outside_extent(validated, dataset)
        return self.request({"action": "fit_to_bounds", "bbox": validated})

    def open_dataset(self, dataset: Any) -> dict[str, Any]:
        """Open a workspace dataset in the data table using its handle."""
        return self._request([
            {
                "action": "open_dataset",
                "dataset_id": _extract_dataset_id(dataset),
            }
        ])

    def open_document(
        self,
        document: Any,
        *,
        page: int | None = None,
        blocks: Any = None,
        block_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Show an uploaded PDF/PNG/JPEG in the artifacts viewport.

        This is how to show extracted text on its source page. The viewer
        renders the ORIGINAL file and outlines the blocks you name; do not draw
        the page or the boxes yourself (an SVG or HTML mock-up is not a
        substitute). Geometry is never yours to supply: pass the block ids and
        the viewer reads each block's page and bounding box from the table.

        Args:
            document: The uploaded file's WorkspaceObject handle (the original
                PDF/PNG/JPEG, not the extracted-text table).
            page: 1-based page to open on. Defaults to the first named block's
                page, else page 1.
            blocks: The extracted-text table's handle (what ``AnalyzeDocument``
                or a query over it returned). Needed with ``block_ids``.
            block_ids: ``block_id`` values from that table to outline. Omit to
                outline every block of the document.

        Returns:
            The Xylem accepted/rejected report.

        Raises:
            ValueError: If ``block_ids`` is given without ``blocks``, or is not
                a list of non-empty strings.
            UIActionRejected: If Xylem rejects the request (document missing,
                not a viewable file, unknown table).
        """
        action: dict[str, Any] = {
            "action": "open_document",
            "document_id": _extract_dataset_id(document),
        }
        if page is not None:
            action["page"] = page
        if blocks is not None:
            action["dataset_id"] = _extract_dataset_id(blocks)
        if block_ids is not None:
            if blocks is None:
                raise ValueError(
                    "`block_ids` needs `blocks`: the extracted-text table the "
                    "blocks belong to."
                )
            if not isinstance(block_ids, list) or not all(
                isinstance(b, str) and b for b in block_ids
            ):
                raise ValueError("`block_ids` must be a list of block_id strings.")
            action["block_ids"] = block_ids
        return self._request([action])

    def filter(self, dataset: Any, column: str, value: Any) -> dict[str, Any]:
        """Filter and focus a workspace dataset using its exact handle id."""
        return self._request([
            {
                "action": "filter_dataset",
                "dataset_id": _extract_dataset_id(dataset),
                "column": column,
                "value": value,
            }
        ])

    def style(
        self,
        dataset: Any,
        style: str | None = None,
        *,
        weight_field: str | None = None,
        color_field: str | None = None,
        color: str | None = None,
        opacity: float | None = None,
        width: float | None = None,
        label_field: str | None = None,
    ) -> dict[str, Any]:
        """Change a workspace dataset's map style and appearance.

        ``style`` (with ``weight_field``/``color_field``) replaces the layer's
        rendering: a layer is drawn in one color unless ``color_field`` is
        given, and restyling without it returns the layer to one color. The
        appearance arguments are patches — only the ones given change — so
        ``ui.style(answer, color="red", width=4)`` highlights a layer and
        ``ui.style(context, opacity=0.25)`` dims one without restyling.

        Args:
            dataset: WorkspaceObject handle or workspace reference.
            style: Rendering style: points, heatmap, or boundaries. Omit to
                keep the current style.
            weight_field: Optional numeric field weighting the heatmap. Only
                valid with ``style="heatmap"``.
            color_field: Optional column whose value colors each feature, with
                a legend (a category, cluster or entity id). The most common
                values get distinct colors; the rest share "Other". Only valid
                with ``style="points"`` or ``style="boundaries"``.
            color: Layer color as ``"#rrggbb"`` or a name ("red", "orange",
                "yellow", "green", "blue", "purple", "grey", ...); ``""``
                returns to the automatic color. ``color_field`` wins per feature.
            opacity: 0 (clear) to 1 (solid).
            width: Line width and point radius in pixels, 1 to 20.
            label_field: Column drawn as a text label on each feature (e.g. an
                MMSI or name); ``""`` removes the labels.

        Returns:
            The Xylem accepted/rejected report.

        Raises:
            ValueError: ``style`` is not one the map renders, ``weight_field``
                or ``color_field`` was given without or for a style that
                ignores it, nothing was given, or an appearance value is out
                of range.
        """
        action = _layer_style_action(
            _extract_dataset_id(dataset),
            style,
            weight_field,
            color_field,
            color=color,
            opacity=opacity,
            width=width,
            label_field=label_field,
        )
        return self._request([action])

    def hide(self, dataset: Any) -> dict[str, Any]:
        """Hide a dataset's map layer without removing it (``ui.show`` re-shows).

        Args:
            dataset: WorkspaceObject handle or workspace reference.

        Returns:
            The Xylem accepted/rejected report.
        """
        return self._layer_request(
            "set_layer_visibility",
            dataset_id=_extract_dataset_id(dataset),
            visible=False,
        )

    def hide_others(self, dataset: Any) -> dict[str, Any]:
        """Hide every map layer except this dataset's, which is shown (and added
        to the map if it is not there yet).

        Use it to focus the map on an answer while keeping the context layers
        one toggle away in the Layers panel.

        Args:
            dataset: WorkspaceObject handle of the layer to keep visible.

        Returns:
            The Xylem accepted/rejected report.
        """
        return self._layer_request(
            "hide_other_layers", dataset_id=_extract_dataset_id(dataset)
        )

    def remove(self, dataset: Any) -> dict[str, Any]:
        """Remove a dataset's layer from the map.

        Args:
            dataset: WorkspaceObject handle or workspace reference.

        Returns:
            The Xylem accepted/rejected report.
        """
        return self._layer_request(
            "remove_layer", dataset_id=_extract_dataset_id(dataset)
        )

    def clear_layers(self, keep: Any = None) -> dict[str, Any]:
        """Remove every map layer, or every layer except ``keep``.

        Use it to drop layers left over from an earlier question.

        Args:
            keep: Optional WorkspaceObject handle whose layer stays.

        Returns:
            The Xylem accepted/rejected report.
        """
        params: dict[str, Any] = {}
        if keep is not None:
            params["keep_dataset_id"] = _extract_dataset_id(keep)
        return self._layer_request("clear_layers", **params)

    def _layer_request(self, action: str, **params: Any) -> dict[str, Any]:
        """Send one layer action, failing fast on a malformed one."""
        item: dict[str, Any] = {"action": action, **params}
        reason = layer_action_rejection(item)
        if reason is not None:
            raise ValueError(reason)
        return self._request([item])

    def select(self, feature_ids: list[str] | str) -> dict[str, Any]:
        """Highlight map features by id."""
        value = ",".join(feature_ids) if isinstance(feature_ids, list) else feature_ids
        return self.request({
            "action": "select_features",
            "feature_ids": value,
        })

    def temporal_range(self, start: str, end: str) -> dict[str, Any]:
        """Set the UI temporal range using ISO timestamps.

        The Timeline moves its brush to this range and the map filters by it.
        It works on any dataset the Timeline can read a time column from,
        declared or not: with no declared column the Timeline uses the first
        timestamp-like column it detects, so give the output a TIMESTAMP or
        DATE column.
        """
        return self.request({
            "action": "set_temporal_range",
            "start": start,
            "end": end,
        })

    def map_view(
        self,
        longitude: float,
        latitude: float,
        *,
        zoom: float | None = None,
    ) -> dict[str, Any]:
        """Navigate the map to a longitude/latitude and optional zoom."""
        action: dict[str, Any] = {
            "action": "set_map_view",
            "longitude": longitude,
            "latitude": latitude,
        }
        if zoom is not None:
            action["zoom"] = zoom
        return self.request(action)

    def open_viewport(self, viewport_type: str) -> dict[str, Any]:
        """Open a workspace viewport by type."""
        return self.request({
            "action": "open_viewport",
            "viewport_type": viewport_type,
        })

    def close_viewport(self, viewport_type: str) -> dict[str, Any]:
        """Close a workspace viewport by type."""
        return self.request({
            "action": "close_viewport",
            "viewport_type": viewport_type,
        })

    def open_plan(self, plan_id: str) -> dict[str, Any]:
        """Open a plan in its detail view."""
        return self.request({"action": "open_plan", "plan_id": plan_id})

    def open_alert(self, alert_id: str) -> dict[str, Any]:
        """Open an alert in its detail view."""
        return self.request({"action": "open_alert", "alert_id": alert_id})

    def load_layout(self, preset: str) -> dict[str, Any]:
        """Load a workspace layout preset."""
        return self.request({"action": "load_layout", "preset": preset})

    def clear_selection(self) -> dict[str, Any]:
        """Clear all selected features."""
        return self.request({"action": "clear_selection"})

    def snapshot(
        self,
        *,
        max_size: int = _SNAPSHOT_DEFAULT_MAX_SIZE,
    ) -> dict[str, Any]:
        """Look at the map: capture what the user sees and attach it for you.

        The browser waits for earlier ui.* changes to finish drawing, then
        captures the map (basemap + data layers) as a small JPEG. The image is
        attached to THIS execute_python result, so you see it before your next
        step. Use it to check a map you drew: data piled up, colors that blend,
        the data off-screen or too small to read. Then fix the view (fit_bounds,
        style, heatmap) and snapshot once more to confirm. Each image costs
        context for the rest of the turn: take one per check, not one per step.

        Args:
            max_size: Longest edge of the image in pixels (256-1280).

        Returns:
            The image's size; the picture itself is attached to the result.

        Raises:
            MapSnapshotUnavailable: No browser answered (scheduled or saved
                script runs have none), or it could not capture the map.
        """
        if not self._invoker.can_request_map_snapshot:
            raise MapSnapshotUnavailable(
                "ui.snapshot() needs a browser showing this chat, and this run "
                "has none (a scheduled or saved-script run, an API client, or a "
                "spawned worker). Describe the map from its data instead."
            )
        size = max(_SNAPSHOT_MIN_SIZE, min(int(max_size), _SNAPSHOT_MAX_SIZE))
        # Server-side, not the model's call: EntmootConfig.map_snapshot_wait_s,
        # validated to exceed the error grace (which covers the browser's settle).
        wait_s = self._invoker.map_snapshot_wait_s
        request_id = uuid.uuid4().hex
        ids = {
            "execution_id": self._invoker.response_id,
            "request_id": request_id,
            "wait_s": wait_s,
        }
        started = time.monotonic()

        def _elapsed() -> float:
            return round(time.monotonic() - started, 2)

        # Rides the ordered ui_action stream, so the browser captures only
        # after the actions emitted before it (show, fit, style) are applied.
        # Not routed through Xylem: a capture changes nothing to validate.
        if not self._invoker.emit_ui_action(
            _SNAPSHOT_ACTION,
            {"request_id": request_id, "max_size": size},
            validated=False,
        ):
            logger.warning("Map snapshot request could not be published", **ids)
            raise MapSnapshotUnavailable(
                "Could not send the snapshot request to the browser; try again."
            )
        reply = self._invoker.wait_for_map_snapshot(request_id, wait_s)
        if reply is None:
            logger.warning("Map snapshot timed out", **ids, elapsed_s=_elapsed())
            raise MapSnapshotUnavailable(
                f"No browser answered the snapshot request within {wait_s:.0f}s "
                "(the user may have closed the tab). Do not describe the map as "
                "if you saw it."
            )
        if reply.error is not None:
            logger.info(
                "Browser could not capture the map",
                **ids,
                elapsed_s=_elapsed(),
                reason=reply.error,
            )
            raise MapSnapshotUnavailable(
                f"The browser could not capture the map: {reply.error}"
            )
        data = reply.image_bytes()
        if not self._invoker.attach_image(_IMAGE_FORMATS[reply.media_type], data):
            logger.warning(
                "Map snapshot dropped: its cell timed out", **ids, elapsed_s=_elapsed()
            )
            raise MapSnapshotUnavailable(
                "The snapshot arrived after this cell timed out; take it again."
            )
        logger.info(
            "Map snapshot attached", **ids, elapsed_s=_elapsed(), bytes=len(data)
        )
        return {
            "attached": True,
            "media_type": reply.media_type,
            "width": reply.width,
            "height": reply.height,
            "bytes": len(data),
            "note": "The map image is attached to this result; look at it.",
        }


__all__ = ["MapSnapshotUnavailable", "UIActionRejected", "UINamespace"]
