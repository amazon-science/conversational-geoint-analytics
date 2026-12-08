"""SDK ``data.sources`` — external data sources as introspectable objects.

Reaching the ~100 external data sources (ESRI/OGC/STAC feature tools) by
keyword-searching a registry — ``catalog.search("earthquake")``, then passing the
opaque qualified name it returns to ``data.query("...")`` — fails the agent twice:
the keyword may miss (a source tagged "seismic" never matches "earthquake"), and
even a hit hands back a magic string the agent must retype correctly on the next
turn.

This exposes the sources the way a Python author actually discovers a library:
as **live objects in scope**. ``dir(data.sources)`` lists every source name;
``help(data.sources.usgs_seismic_data)`` shows its one-liner, fields, and an
example; ``data.sources.usgs_seismic_data(where="mag >= 4")`` fetches it. The agent reasons
over the whole set of names itself (``[s for s in dir(data.sources) if "quake"
in s]``) rather than delegating that judgement to a search index. No keyword
guessing, no opaque string to carry across turns.

The listing is enumerated once per session (deterministic, unranked — not
search) and cached. Unknown-name access self-heals: the requested word is
matched against each source's *own* description (``earthquake`` resolves to the
source whose description says "earthquake") plus a close-match hint, so the
agent's first guess resolves instead of dead-ending. That vocabulary lives with
the source — it ships with the connector and travels to production untouched —
rather than a hand-maintained map baked into this SDK.

Scaling to many sources: at a few dozen sources ``dir(data.sources)`` is the
right surface. As the catalogue grows, the answer is *hierarchical browse*, not
search — ``data.sources.groups()`` returns the complete partition of sources by
provider, so the agent drills in by domain (``groups()['roots_geospatial_ogc_usgs']``)
while still seeing the *whole* set at each level. This preserves what makes
``dir()`` work — completeness — rather than reintroducing a query-first search
whose miss (the "earthquake" query that never matches a "seismic" source) is a
silent dead-end. ``groups()`` is an ordinary method, so it never shadows a real
source name.
"""

from __future__ import annotations

from typing import Any

from fangorn.entmoot.infrastructure.sandbox.sdk.inline_rows import handle_field
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    _DATA_SOURCE_TOOL_GROUP,
    SDKToolInvoker,
    _first_line,
)

# Shared introspection machinery (slug/token helpers + the resolution ladder).
# Re-exported here so ``data.py`` and the sources tests can keep importing
# ``_slugify_source`` from this module.
from fangorn.entmoot.infrastructure.sandbox.sdk.resolving import (  # noqa: F401
    ResolvingNamespace,
    _slugify_source,
    build_match_tokens,
)
from fangorn.heartwood.models import ToolSearchResult

# A WKT polygon covering the whole globe — the default extent so the common
# "fetch this source" call needs no bounding-box boilerplate. Wound CCW,
# longitude/latitude order (the project convention). The single home for this
# default: both ``SourceHandle.__call__`` and the ``data.query`` back-compat
# shim build their fetch arguments via ``_build_fetch_arguments`` below.
_WORLD_WKT = "POLYGON((-180 -90, 180 -90, 180 90, -180 90, -180 -90))"


def _as_location_wkt(location: Any) -> str | None:
    """Coerce a caller's ``location=`` into WKT, accepting a spatial dataset.

    ``location`` is documented as a WKT polygon, but handing a dataset is the
    natural expression of "features inside this area", so a spatial handle is
    accepted too: its bounding box (``dimensions.spatial.extent``) becomes the
    filter polygon. Duck-typed — a plain WKT string passes through untouched, and
    anything without an extent returns None so the caller raises a clear error
    instead of silently querying the whole world.
    """
    if location is None or isinstance(location, str):
        return location
    dimensions = handle_field(location, "dimensions")
    spatial = handle_field(dimensions, "spatial")
    extent = handle_field(spatial, "extent")
    if not extent or len(extent) != 4:
        return None
    minx, miny, maxx, maxy = (float(v) for v in extent)
    return (
        f"POLYGON(({minx} {miny}, {maxx} {miny}, {maxx} {maxy}, "
        f"{minx} {maxy}, {minx} {miny}))"
    )


# Source-specific fields named in a handle's repr before it elides the rest.
# Not config: it shapes one repr line, costs nothing per model call, and an
# operator has no reason to tune it (unlike the catalogue budget, which rides
# in the system prompt and IS a config field).
_REPR_MAX_FIELDS = 8

# Every argument name ``_build_fetch_arguments`` can inject. ``_only_declared``
# prunes exactly this set against a target tool's schema, so the two must agree.
_INJECTED_FETCH_KNOBS = frozenset({
    "result_name",
    "layer",
    "location",
    "where_clause",
})


def _build_fetch_arguments(
    *,
    result_name: str,
    layer: int | None,
    location: str | None,
    where: str | None,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Assemble the invoke arguments for fetching an external data source.

    Shared by ``SourceHandle.__call__`` and the ``data.query`` back-compat
    fallthrough so the ``_WORLD_WKT`` default, the where→``where_clause``
    mapping, and the source-specific ``params`` passthrough live in one place.
    An unnamed layer is left to the source's own default: layer ids are the
    service's, and not every service has a layer 0.
    """
    arguments: dict[str, Any] = {
        "result_name": result_name,
        "location": location if location is not None else _WORLD_WKT,
    }
    if layer is not None:
        arguments["layer"] = layer
    if where is not None:
        arguments["where_clause"] = where
    arguments.update(params)
    return arguments


class SourceHandle:
    """One external data source, as a callable that fetches it.

    Calling the handle fetches the source into the workspace and returns a
    ``WorkspaceObject`` (via the invoker's object-wrapping), exactly like
    ``data.query`` did — but bound to a real, discovered source instead of a
    hand-typed qualified name. ``help(handle)`` / ``repr(handle)`` document it.
    """

    def __init__(
        self,
        invoker: SDKToolInvoker,
        *,
        slug: str,
        qualified_name: str,
        server_id: str,
        title: str,
        description: str,
        input_schema: dict[str, Any],
        server_note: str | None = None,
    ) -> None:
        self._invoker = invoker
        # Set when the source's server is not answering ("server unreachable").
        # The source stays listed, since the server may recover.
        self._server_note = server_note
        self._slug = slug
        self._qualified_name = qualified_name
        # Provider slug (e.g. "roots_geospatial_esri_1") — the grouping key for
        # data.sources.groups(), so browsing scales by provider at high N.
        self._provider = _slugify_source(server_id)
        self._title = title
        self._one_liner = _first_line(description)
        self._input_schema = input_schema or {}
        # The source's own vocabulary, for forgiving name resolution — a first
        # guess like "earthquake" lands on the source whose description says
        # "earthquake" (knowledge that lives with the connector, not a hardcoded
        # map). Shared with capabilities via :func:`build_match_tokens`.
        self._match_tokens = build_match_tokens(slug, title, description)
        # A readable, callable-looking doc so help(handle) is useful. Lists the
        # source's own extra fields (beyond the common layer/location/where) so
        # the agent sees what it can pass without a describe round-trip.
        self.__doc__ = self._build_doc()

    def _extra_fields(self) -> list[str]:
        """Source-specific input fields beyond the knobs this layer injects.

        Reads the same set ``_build_fetch_arguments`` injects: a second literal
        would let the doc advertise a knob as source-specific while the fetch
        path still injects it, or hide one it stopped injecting.
        """
        props = self._input_schema.get("properties") or {}
        return [name for name in props if name not in _INJECTED_FETCH_KNOBS]

    def _build_doc(self) -> str:
        lines = [self._one_liner or f"External data source '{self._slug}'.", ""]
        if self._server_note:
            lines.insert(0, f"[{self._server_note}] calls will fail until it recovers.")
        lines.append(f"Fetch: data.sources.{self._slug}()")
        lines.append(
            "  where=  server-side row filter on a source column "
            '(e.g. "mag >= 4"); inspect the result to see column names'
        )
        lines.append(
            "  location=  WKT polygon, or a spatial dataset handle whose bbox "
            "bounds the region (default: world)"
        )
        lines.append(
            "  layer=  layer id for multi-layer sources (default: the source's own)"
        )
        extra = self._extra_fields()
        if extra:
            lines.append(f"  source-specific: {', '.join(extra)}")
        lines.append("")
        lines.append("Returns a WorkspaceObject handle (.sql(), .summarize(), …).")
        return "\n".join(lines)

    def __call__(
        self,
        *,
        title: str | None = None,
        layer: int | None = None,
        location: str | Any | None = None,
        where: str | None = None,
        **params: Any,
    ) -> dict[str, Any]:
        """Fetch this source into the workspace.

        The common case needs no arguments — ``data.sources.usgs_seismic_data()``
        fetches the whole source (its default layer, global extent). Narrow it with
        ``where=`` (a server-side row filter), ``location=`` (a WKT polygon or a
        spatial dataset handle whose bounding box bounds the region), or
        ``layer=``. The source-specific fields it declares pass through as
        keywords; any other keyword raises, except on a source that publishes
        no input schema, which receives them unchecked.
        """
        resolved_location = _as_location_wkt(location)
        if location is not None and resolved_location is None:
            raise ValueError(
                "location= must be a WKT polygon, or a SPATIAL dataset handle "
                "whose bounding box can be used as the filter. The value passed "
                "is neither (a non-spatial dataset has no extent). Pass WKT, or "
                "a handle from a geo/spatial verb (e.g. geo.buffer(...))."
            )
        arguments = _build_fetch_arguments(
            result_name=title or self._slug,
            layer=layer,
            location=resolved_location,
            where=where,
            params=params,
        )
        requested = {
            knob
            for knob, asked in (
                ("where_clause", where is not None),
                ("location", location is not None),
                ("layer", layer is not None),
            )
            if asked
        } | params.keys()
        return self._invoker.invoke(
            self._qualified_name, self._only_declared(arguments, requested)
        )

    def _only_declared(
        self, arguments: dict[str, Any], requested: set[str]
    ) -> dict[str, Any]:
        """Drop defaulted fetch knobs the target tool does not declare.

        ``_build_fetch_arguments`` always injects ``result_name``/``layer``/
        ``location`` because that is the shape of a query tool. Not every tool
        registered as a source IS one: ``GetLayerInfo`` takes only ``typename``,
        so the injected trio would arrive as unexpected arguments while the field
        it needs is absent.

        Only DEFAULTED knobs are pruned. A knob or keyword the caller passed is
        a filter they believe is applied, so a tool that does not declare it
        raises rather than returning a broader result set: the tool itself
        ignores an argument it does not declare. Schema-less sources are left
        untouched.

        Raises:
            ValueError: If the caller passed a knob or keyword this source does
                not declare.
        """
        props = self._input_schema.get("properties") or {}
        if not props:
            return arguments
        unsupported = sorted(requested - props.keys())
        if unsupported:
            raise ValueError(
                f"{self._slug} does not support {', '.join(unsupported)}. Dropping "
                "it would return every row instead of the subset asked for. "
                f"{self._narrowing_recovery()}"
            )
        return {
            name: value
            for name, value in arguments.items()
            if name in props or name not in _INJECTED_FETCH_KNOBS
        }

    def _narrowing_recovery(self) -> str:
        """Name this source's own filter fields rather than steering past them.

        A filter the source declares under another name is the recovery that
        keeps the work server-side: ESRI calls it ``where_clause``, a WFS layer
        calls it ``filter_expression``. Offering the unfiltered fetch first would
        send the agent to pull a whole layer and narrow it client-side on a
        source that can do the job itself.
        """
        props = self._input_schema.get("properties") or {}
        declared = sorted(self._extra_fields())
        if "where_clause" in props:
            declared.insert(0, "where= (a filter on any source column)")
        if declared:
            return f"This source accepts: {', '.join(declared)}."
        return (
            "Fetch the source unfiltered and narrow the result with "
            "analytics.sql(), or use help() to see the fields it accepts."
        )

    def __repr__(self) -> str:
        """A source line that carries its own call signature.

        Naming a source's specific fields here makes ``dir(data.sources)`` plus a
        print enough to write the call, instead of a ``help(...)`` round trip
        before first use. The common knobs are the same for every source and
        already documented on the namespace, so naming them here would be noise;
        what varies — and what the agent cannot guess — is the source-SPECIFIC
        field list.
        """
        one = f" — {self._one_liner}" if self._one_liner else ""
        flag = f"[{self._server_note}] " if self._server_note else ""
        extra = self._extra_fields()
        named = ", ".join(extra[:_REPR_MAX_FIELDS])
        fields = f" fields({len(extra)})=[{named}]" if extra else ""
        return f"<source {flag}{self._slug}{one}{fields}>"


class SourcesNamespace(ResolvingNamespace):
    """``data.sources`` — external data sources as live, introspectable objects.

    Discover with ``dir(data.sources)`` (every source name) and
    ``help(data.sources.<name>)`` (one-liner, fields, example); fetch with
    ``data.sources.<name>(where=...)``. The set is enumerated once per session
    and cached. Unknown names self-heal by matching the guess against each
    source's own description (see :class:`ResolvingNamespace`), so a first guess
    like ``earthquake`` resolves rather than dead-ends — no hardcoded alias map.
    Adds a ``groups()`` browse-by-provider primitive on top of the base.
    """

    _noun = "data source"
    _tool_group = _DATA_SOURCE_TOOL_GROUP

    def _enumerate(self) -> list[ToolSearchResult]:
        return self._invoker.list_sources()

    def _make_handle(
        self, slug: str, tool: Any, server_note: str | None = None
    ) -> SourceHandle:
        return SourceHandle(
            self._invoker,
            slug=slug,
            qualified_name=tool.qualified_name,
            server_id=tool.server_id,
            title=tool.title or tool.name,
            description=tool.description,
            input_schema=tool.input_schema,
            server_note=server_note,
        )

    def groups(self) -> dict[str, list[str]]:
        """Group source slugs by provider — browse by domain instead of a flat list.

        Returns the *complete* partition of sources by provider slug (e.g.
        ``roots_geospatial_esri_1``, ``roots_geospatial_ogc_usgs``, ``roots_geospatial_stac``) → the
        sorted source slugs it provides. At high source counts this lets the
        agent drill in by provider (``data.sources.groups()['roots_geospatial_ogc_usgs']``)
        while still seeing the whole set at each level — the completeness that
        makes ``dir()`` work, kept readable. This is browse, not search: every
        source appears in exactly one bucket, so there is no query to guess and
        no miss to dead-end on. Deterministic — providers and members sorted.
        """
        grouped: dict[str, list[str]] = {}
        for slug, handle in self._ensure_loaded().items():
            grouped.setdefault(handle._provider, []).append(slug)
        return {prov: sorted(grouped[prov]) for prov in sorted(grouped)}

    def __dir__(self) -> list[str]:
        # groups() (browse-by-provider) and search() (ranked search fallback)
        # are surfaced alongside the source names so both primitives are
        # discoverable the same way. The base already lists every source name.
        return sorted([*self._ensure_loaded(), "groups", "search", "unavailable"])

    def _availability_hint(self, handles: dict[str, Any]) -> str:
        return (
            f" {len(handles)} sources available — list them with "
            "dir(data.sources), then fetch with data.sources.<name>(where=...)."
        )

    def __repr__(self) -> str:
        handles = self._ensure_loaded()
        n = len(handles)
        down = self.unavailable()
        down_note = (
            " Registered but not answering: " + "; ".join(down) + "." if down else ""
        )
        if n == 0:
            return (
                "<data.sources: no external sources available this session."
                f"{down_note}>"
                if down
                else "<data.sources: no external sources registered this session>"
            )
        preview = ", ".join(sorted(handles)[:12])
        more = f", … (+{n - 12} more)" if n > 12 else ""
        # With many sources, steer to browse-by-provider rather than a full
        # dir() dump the agent has to read end-to-end.
        browse = (
            "data.sources.groups() buckets by provider; "
            if n > 12
            else "dir(data.sources) lists all; "
        )
        return (
            f"<data.sources: {n} external sources — {preview}{more}. "
            f"{browse}data.sources.<name>(where=...) fetches.{down_note}>"
        )
