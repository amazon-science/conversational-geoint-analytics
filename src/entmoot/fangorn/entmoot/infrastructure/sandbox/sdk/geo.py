"""SDK geo namespace — spatial operations.

Maps to:
  geo.geocode()    → roots-geospatial-location_Geocode
  geo.buffer()     → roots-geospatial-geoprocessing_Buffer
  geo.intersect()  → roots-geospatial-geoprocessing_Intersect
  geo.distance()   → roots-geospatial-geoprocessing_Distance
  geo.render_svg()    → roots-geospatial-geoprocessing_RenderSVG
  geo.correlate()  → roots-geospatial-spatial-analytics_SpaceTimeCorroboration

Dataset references flow as IDs or WorkspaceRef dicts; the Xylem gateway
resolves them into full WorkspaceObjects (with location, CRS, columns)
before the Roots workers see them.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any

from fangorn.entmoot.infrastructure.sandbox.sdk._refs import handle_size
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)

if TYPE_CHECKING:
    from fangorn.heartwood.models import WorkspaceRef


def _metres(value: float) -> str:
    """A distance for a dataset title, without a trailing ``.0``."""
    return f"{int(value)}" if float(value).is_integer() else f"{value}"


def _is_empty_handle(dataset: "str | WorkspaceRef | dict[str, Any]") -> bool:
    """True if a dataset handle we can see reports 0 rows.

    A bare id / unknown-size handle → False (we only block on emptiness we can
    actually observe, never a guess; the server still validates the rest).
    Delegates the size read to the shared ``handle_size`` so the ladder isn't
    duplicated across SDK namespaces.
    """
    return handle_size(dataset) == 0


def _handle_label(dataset: "str | WorkspaceRef | dict[str, Any]") -> str:
    """A readable name for a dataset handle for error messages (title|id)."""
    if isinstance(dataset, str):
        return dataset
    if isinstance(dataset, dict):
        return str(dataset.get("title") or dataset.get("id") or "unnamed")
    return str(
        getattr(dataset, "title", None) or getattr(dataset, "id", None) or "unnamed"
    )


def _unwrap_render(result: Any) -> dict[str, Any]:
    """Flatten a RenderSVG result into the shape the caller documents.

    The tool persists the SVG, so the gateway returns a WorkspaceRef handle and
    folds the render payload — the only block big enough to matter — onto
    ``data`` as a single record. Handing that raw shape to a script would make
    every caller write ``result["data"][0]["features"]`` and know why, so
    flatten it here and keep the handle under ``object``.

    Falls back to returning ``result`` untouched when there is no ``data``
    record (an error result, or a gateway that did not persist), so a caller
    still sees whatever the tool actually said instead of a KeyError.
    """
    if not isinstance(result, dict):
        return result
    records = result.get("data")
    if not isinstance(records, list) or not records:
        return result
    payload = records[0]
    if not isinstance(payload, dict):
        return result
    handle = {k: v for k, v in result.items() if k != "data"}
    return {**payload, "object": handle}


class GeoTarget(StrEnum):
    """What a verb's positional/keyword arguments add up to."""

    POINT = "point"
    HANDLE = "handle"
    BOTH = "both"
    NEITHER = "neither"


def _classify_target(
    dataset: Any,
    lon: float | None,
    lat: float | None,
) -> tuple[GeoTarget, tuple[float, float] | None]:
    """Decide ONCE whether the caller gave a point, a dataset handle, or both.

    "A 2-sequence is a coordinate" is the judgement every caller needs and none
    should repeat: a positional ``(lon, lat)`` pair arrives as ``dataset``, so a
    second opinion about what that argument is can route a coordinate into a
    dataset ref or drop a handle in favour of a point — silently, since both are
    valid-looking inputs. Verbs branch on the verdict instead.
    """
    coordinate: tuple[float, float] | None = None
    if lon is not None and lat is not None:
        coordinate = (float(lon), float(lat))
    positional_point = isinstance(dataset, (tuple, list))
    if coordinate is None and positional_point and len(dataset) == 2:
        try:
            coordinate = (float(dataset[0]), float(dataset[1]))
        except (TypeError, ValueError):
            coordinate = None

    has_handle = dataset is not None and not positional_point
    if coordinate is not None:
        return (GeoTarget.BOTH if has_handle else GeoTarget.POINT), coordinate
    if has_handle:
        return GeoTarget.HANDLE, None
    return GeoTarget.NEITHER, None


class GeoNamespace(SandboxNamespace):
    """SDK geo.* namespace for spatial operations.

    Every tool these verbs reach **that persists an output dataset** declares
    ``output_title`` as REQUIRED (``render_svg`` titles nothing and does not take
    it), so a verb that forwards it only when the caller supplied one sends a
    payload the tool's schema rejects — and the short form each docstring promotes
    (``geo.buffer(ds, 10_000)``) is exactly the one that omits it. Those verbs
    therefore derive a title from what they were given rather than dropping the
    field. Calling a tool directly from Python hides this, because an omitted
    Field arrives as a ``FieldInfo`` instead of raising.
    """

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker

    def geocode(
        self,
        address: str,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Geocode an address to coordinates."""
        arguments: dict[str, Any] = {
            "query_text": address,
            "output_title": title or f"Geocode of {address}",
        }
        return self._invoker.invoke("roots-geospatial-location_Geocode", arguments)

    def buffer(
        self,
        dataset: "str | WorkspaceRef | dict[str, Any] | tuple[float, float] | list[float] | None" = None,
        distance_m: float | None = None,
        title: str | None = None,
        *,
        lon: float | None = None,
        lat: float | None = None,
    ) -> dict[str, Any]:
        """Create a buffer zone around features, or around a coordinate.

        Pass either a dataset handle, or a point — ``geo.buffer((lon, lat),
        10_000)`` / ``geo.buffer(lon=2.17, lat=41.39, distance_m=10_000)`` —
        for a coordinate the agent already holds. To buffer the rows of a
        lat/lon frame, save it with its coordinates declared
        (``workspace.save(df, name, latitude_column=..., longitude_column=...)``)
        and buffer the returned handle.

        Args:
            dataset: A dataset handle/id, or a ``(lon, lat)`` pair.
            distance_m: Buffer radius in metres.
            title: Title for the output dataset.
            lon: Longitude, as an alternative to passing a pair.
            lat: Latitude, paired with ``lon``.

        Returns:
            The persisted buffer dataset's handle.

        Raises:
            ValueError: If neither a dataset nor a complete coordinate is given.
                A malformed sequence (wrong length, non-numeric, half a
                coordinate) is rejected here rather than coerced into a dataset
                reference, so a buffer never targets a dataset the caller never
                named. Also if no distance is given — a zero-metre buffer is a
                silent no-op, so the omission is named instead.
        """
        if distance_m is None or distance_m <= 0:
            raise ValueError(
                "geo.buffer needs a positive radius in metres: "
                "geo.buffer(ds, 10_000) or geo.buffer((lon, lat), 10_000). A "
                "non-positive radius would persist a dataset labelled as a buffer "
                "that holds the unbuffered input."
            )
        # Half a coordinate is never silently dropped, whichever half it is: the
        # caller asked for a point and would otherwise get a buffered dataset (or
        # the whole-world default) with no indication the coordinate was ignored.
        if (lon is None) != (lat is None):
            raise ValueError(
                "geo.buffer needs BOTH lon= and lat= to buffer a point; got only "
                f"{'lon' if lon is not None else 'lat'}. Pass both, or pass a "
                "dataset handle instead."
            )
        target, point = _classify_target(dataset, lon, lat)
        # Both is ambiguous: the point would win and the dataset would be dropped,
        # so the caller gets a buffer around a point while believing it buffered
        # their data. Refuse rather than pick.
        if target is GeoTarget.BOTH:
            raise ValueError(
                "geo.buffer got both a dataset and a lon/lat coordinate. Pass one: "
                "geo.buffer(ds, 10_000) to buffer the dataset, or "
                "geo.buffer((lon, lat), 10_000) to buffer the point."
            )
        if target is GeoTarget.NEITHER:
            raise ValueError(
                "geo.buffer needs either a dataset handle or a coordinate: "
                "geo.buffer(ds, 10_000) or geo.buffer((lon, lat), 10_000) "
                "or geo.buffer(lon=..., lat=..., distance_m=10_000)."
            )
        arguments: dict[str, Any] = {"distance_meters": distance_m}
        if point is not None:
            arguments["point"] = {"lon": point[0], "lat": point[1]}
        else:
            arguments["dataset"] = self._invoker.coerce_ref(dataset)
        arguments["output_title"] = title or f"Buffer {_metres(distance_m)}m"
        return self._invoker.invoke("roots-geospatial-geoprocessing_Buffer", arguments)

    def intersect(
        self,
        features: "str | WorkspaceRef | dict[str, Any]",
        filter: "str | WorkspaceRef | dict[str, Any]",
        title: str | None = None,
    ) -> dict[str, Any]:
        """Find features that intersect a filter geometry."""
        arguments: dict[str, Any] = {
            "dataset_a": self._invoker.coerce_ref(features),
            "dataset_b": self._invoker.coerce_ref(filter),
            "output_title": title or "Intersection",
        }
        return self._invoker.invoke(
            "roots-geospatial-geoprocessing_Intersect", arguments
        )

    def distance(
        self,
        source: "str | WorkspaceRef | dict[str, Any]",
        target: "str | WorkspaceRef | dict[str, Any]",
        title: str | None = None,
    ) -> dict[str, Any]:
        """Calculate distances between features."""
        arguments: dict[str, Any] = {
            "dataset_a": self._invoker.coerce_ref(source),
            "dataset_b": self._invoker.coerce_ref(target),
            "output_title": title or "Distances",
        }
        return self._invoker.invoke(
            "roots-geospatial-geoprocessing_Distance", arguments
        )

    def render_svg(
        self,
        boundaries: "str | WorkspaceRef | dict[str, Any]",
        *,
        bbox: list[float] | None = None,
        projection: str | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        """Render authoritative boundary polygons into an SVG render.

        The render is persisted as an ``image/svg+xml`` workspace object with
        lineage back to ``boundaries``, so a map artifact cites trusted geometry
        rather than coordinates recalled from memory.

        Every tunable defaults to None and is forwarded only when supplied, so
        the tool's own Field(default=...) stays the single source of truth —
        re-declaring the values here would shadow it for every sandbox script.

        Args:
            boundaries: The boundary dataset (country/region polygons) to render.
            bbox: Optional [minLon, minLat, maxLon, maxLat] to fit the map to.
            projection: "equirectangular" or "mercator" (server default:
                equirectangular).
            width: Output SVG width in pixels (server default: 800).
            height: Output SVG height in pixels (server default: 500).

        Returns:
            ``view_box``, ``features`` (each with an SVG path ``d``),
            ``projection_hint`` — the exact [lon, lat] -> [x, y] transform, so
            your own overlay lands in the boundaries' coordinate space — and
            ``object``, the persisted SVG's workspace handle.
        """
        arguments: dict[str, Any] = {"dataset": self._invoker.coerce_ref(boundaries)}
        for key, value in (
            ("bbox", bbox),
            ("projection", projection),
            ("width", width),
            ("height", height),
        ):
            if value is not None:
                arguments[key] = value
        result = self._invoker.invoke(
            "roots-geospatial-geoprocessing_RenderSVG", arguments
        )
        return _unwrap_render(result)

    def correlate(
        self,
        datasets: "list[str | WorkspaceRef | dict[str, Any]]",
        within_meters: float,
        within_seconds: float,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Find spatial-temporal correlations between datasets.

        MCP parameter names match the server side exactly — using the
        abbreviated ``within_m`` / ``within_s`` here would fall through
        the tool's pass-through parameter handling and let the server
        silently apply its defaults (1000m, 3600s).

        Empty inputs are caught here with a TRUTHFUL error. The server drops a
        0-row dataset during resolution and then reports "At least 2 datasets
        are required" even when you passed two — the exact opposite of the real
        problem (one input is empty), which sends the agent debugging the wrong
        thing. When a handle we can see reports 0 rows, we say so by name up
        front: correlation needs ≥2 NON-EMPTY datasets, so a re-fetch or a
        broader filter on the empty source is the fix, not a different call.
        """
        empty = [d for d in datasets if _is_empty_handle(d)]
        if empty:
            named = ", ".join(_handle_label(d) for d in empty)
            non_empty = len(datasets) - len(empty)
            raise ValueError(
                f"geo.correlate needs at least 2 NON-EMPTY datasets, but "
                f"{len(empty)} of {len(datasets)} returned 0 rows ({named}); "
                f"only {non_empty} has data. An empty source is dropped before "
                "correlation, so this would fail as 'At least 2 datasets "
                "required' even though you passed enough. Fix the empty "
                "source (re-fetch it, widen its filter/time window, or pick a "
                "source that has data right now), or if 0 overlaps is an "
                "acceptable answer, skip correlation and handle the empty case "
                "directly."
            )
        arguments: dict[str, Any] = {
            "datasets": [self._invoker.coerce_ref(ds) for ds in datasets],
            "within_meters": within_meters,
            "within_seconds": within_seconds,
            "output_title": title or f"Correlation within {_metres(within_meters)}m",
        }
        return self._invoker.invoke(
            "roots-geospatial-spatial-analytics_SpaceTimeCorroboration", arguments
        )
