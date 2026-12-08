"""Tests for data.sources — introspectable external data-source objects (#582)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.data import DataNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.sources import (
    SourceHandle,
    SourcesNamespace,
    _slugify_source,
)


def _page(results, has_more=False):
    """A PaginatedResponse-shaped stub (the tool results here are mocks)."""
    return SimpleNamespace(items=results, has_more=has_more, total=None)


def _tool(
    name, server_id="roots-geospatial-esri-1", description="", title=None, schema=None
):
    """Build a ToolSearchResult-shaped stub the namespace can enumerate."""
    tool = MagicMock()
    tool.name = name
    tool.server_id = server_id
    tool.qualified_name = f"{server_id}_{name}"
    tool.description = description
    tool.title = title
    tool.input_schema = schema or {}
    result = MagicMock()
    result.tool = tool
    return result


def _sources(*results):
    inv = MagicMock()
    inv.list_sources = MagicMock(return_value=list(results))
    inv.invoke = MagicMock(return_value={"id": "ds-1"})
    return SourcesNamespace(inv), inv


class TestSlugify:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            # Clean camelCase (the real ESRI shape) splits into readable words.
            ("USGSSeismicDatav1", "usgs_seismic_data"),
            ("GetFeature", "get_feature"),
            ("ogc_server_noaa_GetFeature", "ogc_server_noaa_get_feature"),
        ],
    )
    def test_slug_is_stable_snake_case(self, raw, expected):
        assert _slugify_source(raw) == expected

    def test_slug_is_always_a_valid_greppable_identifier(self):
        """Even for ambiguous glued names, the slug stays a stable identifier.

        ``NOAAstormreports`` (acronym glued to a lowercase word) has no
        dictionary-free split point, so we don't promise a specific pretty form
        — only that the slug is a valid identifier, is stable, and still
        contains the substring an agent would grep for.
        """
        slug = _slugify_source("NOAAstormreportsv1")
        assert slug.isidentifier()
        assert slug == _slugify_source("NOAAstormreportsv1")  # stable
        assert "storm" in slug  # greppable


class TestDiscovery:
    def test_dir_lists_every_source_name(self):
        s, _ = _sources(
            _tool("USGSSeismicDatav1"),
            _tool("NOAAstormreportsv1"),
        )
        names = dir(s)
        assert "usgs_seismic_data" in names
        assert any("storm" in n for n in names)

    def test_enumeration_happens_once_and_is_cached(self):
        s, inv = _sources(_tool("USGSSeismicDatav1"))
        dir(s)
        _ = s.usgs_seismic_data
        assert inv.list_sources.call_count == 1

    def test_attribute_access_returns_callable_handle(self):
        s, _ = _sources(_tool("USGSSeismicDatav1"))
        handle = s.usgs_seismic_data
        assert isinstance(handle, SourceHandle)

    def test_empty_catalogue_repr_is_honest(self):
        s, _ = _sources()
        assert "no external sources" in repr(s)

    def test_slug_collision_keeps_both_handles_reachable(self):
        """Two tools with the same name on different servers slugify to the same
        base slug; the collision is disambiguated with the server id so neither
        shadows the other (resolving.py:_build_handles). Both must stay in dir()
        and each resolve to its own handle with the correct qualified_name."""
        s, _ = _sources(
            _tool("GetFeature", server_id="roots-geospatial-ogc-noaa"),
            _tool("GetFeature", server_id="roots-geospatial-ogc-usgs"),
        )
        names = dir(s)
        # First keeps the bare slug; the colliding second is suffixed by server.
        assert "get_feature" in names
        assert "get_feature_roots_geospatial_ogc_usgs" in names
        # Both remain independently reachable — no shadowing — and each points at
        # its own server's tool.
        assert s.get_feature._qualified_name == "roots-geospatial-ogc-noaa_GetFeature"
        assert (
            s.get_feature_roots_geospatial_ogc_usgs._qualified_name
            == "roots-geospatial-ogc-usgs_GetFeature"
        )


class TestFetch:
    def test_call_invokes_qualified_name_with_defaults(self):
        s, inv = _sources(_tool("USGSSeismicDatav1"))
        s.usgs_seismic_data(where="mag >= 4")
        name, args = inv.invoke.call_args[0]
        assert name == "roots-geospatial-esri-1_USGSSeismicDatav1"
        assert args["where_clause"] == "mag >= 4"
        assert "layer" not in args
        assert args["result_name"] == "usgs_seismic_data"


class TestForgiving:
    def test_word_resolves_via_source_description(self):
        """The earthquake→seismic gap: the WORD the agent reaches for
        ("earthquake") resolves because the SOURCE describes itself that way, not
        because a curated map hardcodes it. The slug is
        usgs_seismic_data (no "earthquake" in it); resolution comes from the
        description's own vocabulary."""
        s, _ = _sources(
            _tool(
                "USGSSeismicDatav1",
                description=(
                    "Real-time earthquake events from the USGS seismic feed. "
                    "Each row is a quake with magnitude, depth, and location."
                ),
            )
        )
        # earthquake/earthquakes (plural-folded) and seismic all land on it,
        # from the description + slug respectively.
        for word in ("earthquake", "earthquakes", "seismic"):
            handle = getattr(s, word)
            assert isinstance(handle, SourceHandle), f"{word!r} did not resolve"
            assert handle._qualified_name == "roots-geospatial-esri-1_USGSSeismicDatav1"

    def test_resolution_uses_no_hardcoded_source_knowledge(self):
        """Generalization guarantee: a source in a domain this SDK has never
        heard of resolves by its own description word, with ZERO SDK changes.
        This is the property the old hardcoded _ALIASES map lacked."""
        s, _ = _sources(
            _tool(
                "CalFireActivev1",
                server_id="ogc-server-calfire",
                description="Active wildfire perimeters across California.",
            )
        )
        handle = s.wildfire
        assert isinstance(handle, SourceHandle)
        assert handle._qualified_name == "ogc-server-calfire_CalFireActivev1"

    def test_ambiguous_word_self_heals_naming_both(self):
        """A word two sources both describe (unique-or-fail): resolution
        declines rather than silently picking one, and the self-heal names BOTH
        real candidates so the agent can choose."""
        s, _ = _sources(
            _tool(
                "NWSForecastv1",
                server_id="ogc-server-nws",
                description="National Weather Service forecast grids.",
            ),
            _tool(
                "OpenSkyCurrentv1",
                server_id="ogc-server-osky",
                description="Current weather conditions from OpenSky.",
            ),
        )
        with pytest.raises(AttributeError) as exc:
            _ = s.weather
        msg = str(exc.value)
        assert "No data source 'weather'" in msg
        # Both self-describe with "weather", so neither wins — name both.
        assert "nws_forecast" in msg and "open_sky_current" in msg

    def test_unique_substring_resolves(self):
        s, _ = _sources(_tool("NOAAstormreportsv1"))
        assert isinstance(s.storm, SourceHandle)

    def test_unknown_name_self_heals_with_suggestions(self):
        s, _ = _sources(_tool("USGSSeismicDatav1"), _tool("NOAAstormreportsv1"))
        with pytest.raises(AttributeError) as exc:
            _ = s.volcanos
        msg = str(exc.value)
        assert "No data source 'volcanos'" in msg
        assert "dir(data.sources)" in msg

    def test_private_attribute_raises_plain(self):
        s, _ = _sources(_tool("USGSSeismicDatav1"))
        with pytest.raises(AttributeError):
            _ = s._not_a_source


class TestSubscriptAccess:
    """``ns[name]`` for the mini-script loop shape the prompt teaches: a source
    name held in a VARIABLE, surveyed across many handles in one cell. Same
    tolerant resolution as attribute access; a miss raises KeyError."""

    def test_subscript_returns_callable_handle(self):
        s, _ = _sources(_tool("USGSSeismicDatav1"))
        handle = s["usgs_seismic_data"]
        assert isinstance(handle, SourceHandle)
        assert handle._qualified_name == "roots-geospatial-esri-1_USGSSeismicDatav1"

    def test_subscript_loops_over_names_in_one_cell(self):
        # The exact pattern the system prompt's mini-script example uses.
        s, _ = _sources(
            _tool("USGSSeismicDatav1"),
            _tool("NOAAstormreportsv1"),
        )
        handles = [s[n] for n in ("usgs_seismic_data", "storm")]
        assert all(isinstance(h, SourceHandle) for h in handles)

    def test_subscript_uses_same_tolerant_resolution(self):
        # A unique substring resolves via subscript just as via attribute.
        s, _ = _sources(_tool("NOAAstormreportsv1"))
        assert isinstance(s["storm"], SourceHandle)

    def test_subscript_miss_raises_keyerror_with_suggestions(self):
        s, _ = _sources(_tool("USGSSeismicDatav1"), _tool("NOAAstormreportsv1"))
        with pytest.raises(KeyError) as exc:
            _ = s["volcanos"]
        msg = str(exc.value)
        assert "No data source 'volcanos'" in msg
        assert "dir(data.sources)" in msg


class TestGroups:
    """Browse-by-provider — the scale primitive (complete partition, not search)."""

    def test_groups_buckets_by_provider(self):
        s, _ = _sources(
            _tool("USGSSeismicDatav1", server_id="roots-geospatial-esri-1"),
            _tool("RecentHurricanesv1", server_id="roots-geospatial-esri-1"),
            _tool("SearchItems", server_id="roots-geospatial-stac"),
        )
        groups = s.groups()
        assert groups == {
            "roots_geospatial_esri_1": ["recent_hurricanes", "usgs_seismic_data"],
            "roots_geospatial_stac": ["search_items"],
        }

    def test_groups_is_discoverable_via_dir(self):
        s, _ = _sources(_tool("USGSSeismicDatav1"))
        names = dir(s)
        assert "groups" in names
        # The real source still resolves — the method doesn't shadow a handle.
        assert isinstance(s.usgs_seismic_data, SourceHandle)


class TestSearch:
    """data.sources.search(query) — ranked fallback returning callable handles.

    The escape hatch for when dir()'s name-bridging is hard at scale: it runs a
    ranked query (semantic when embeddings on, lexical otherwise) via the
    invoker's search_group and returns the SAME handles dir() exposes, ordered
    by relevance — never opaque strings to retype.
    """

    def test_search_returns_ranked_source_handles(self):
        s, inv = _sources(
            _tool("USGSSeismicDatav1", description="Real-time earthquake events."),
            _tool("RecentHurricanesv1", description="Tropical cyclone tracks."),
        )
        # search_group ranks the seismic source first for "earthquake".
        inv.search_group_page = MagicMock(
            return_value=_page([
                _tool("USGSSeismicDatav1", description="Real-time earthquake events."),
            ])
        )

        hits = s.search("earthquake")

        assert [h._slug for h in hits] == ["usgs_seismic_data"]
        # Returns real, callable SourceHandles — not strings.
        assert all(isinstance(h, SourceHandle) for h in hits)
        # Searched the data-layers group, forwarding the query.
        query, group = inv.search_group_page.call_args[0]
        assert query == "earthquake"
        assert group == "data-layers"

    def test_search_hit_reuses_the_cached_handle(self):
        """A hit already in dir() returns the identical cached object."""
        s, inv = _sources(_tool("USGSSeismicDatav1", description="earthquakes"))
        inv.search_group_page = MagicMock(
            return_value=_page([_tool("USGSSeismicDatav1", description="earthquakes")])
        )
        cached = s.usgs_seismic_data  # force enumeration + cache
        assert s.search("quake")[0] is cached

    def test_search_no_hits_returns_empty(self):
        s, inv = _sources(_tool("USGSSeismicDatav1", description="earthquakes"))
        inv.search_group_page = MagicMock(return_value=_page([]))
        assert s.search("nonexistent domain") == []

    def test_search_is_discoverable_via_dir(self):
        s, _ = _sources(_tool("USGSSeismicDatav1"))
        assert "search" in dir(s)
        # The real source still resolves — the method doesn't shadow a handle.
        assert isinstance(s.usgs_seismic_data, SourceHandle)


class TestDataQueryBackCompat:
    def test_query_resolves_a_bare_source_name(self):
        inv = MagicMock()
        inv.invoke = MagicMock(return_value={"id": "ds-1"})
        inv.list_sources = MagicMock(return_value=[_tool("USGSSeismicDatav1")])
        d = DataNamespace(inv)
        d.query("usgs_seismic_data", where="mag >= 5")
        name, args = inv.invoke.call_args[0]
        assert name == "roots-geospatial-esri-1_USGSSeismicDatav1"
        assert args["where_clause"] == "mag >= 5"

    def test_query_falls_through_for_unknown_qualified_name(self):
        inv = MagicMock()
        inv.invoke = MagicMock(return_value={"id": "ds-1"})
        inv.list_sources = MagicMock(return_value=[])
        d = DataNamespace(inv)
        d.query("some-server_RawTool", timespan="P1D")
        name, args = inv.invoke.call_args[0]
        assert name == "some-server_RawTool"
        assert args["timespan"] == "P1D"


class TestOnlyDeclaredArgumentsAreSent:
    """Injected fetch knobs must not reach a tool that does not declare them.

    ``SourceHandle.__call__`` always injects ``result_name``/``layer``/
    ``location`` because that is a query tool's shape. Not every tool registered
    as a source IS one: ``GetLayerInfo`` takes only ``typename``, so the injected
    trio would arrive as unexpected arguments while the field it needs is absent.
    """

    _QUERY_SCHEMA = {
        "properties": {
            "result_name": {"type": "string"},
            "layer": {"type": "integer"},
            "location": {"type": "string"},
            "where_clause": {"type": "string"},
        }
    }
    _INFO_SCHEMA = {"properties": {"typename": {"type": "string"}}}
    # A WFS layer tool filters server-side under its OWN field name, so the
    # refusal must name it rather than steering at a client-side workaround.
    _WFS_SCHEMA = {
        "properties": {
            "result_name": {"type": "string"},
            "location": {"type": "string"},
            "filter_expression": {"type": "string"},
            "max_features": {"type": "integer"},
        }
    }

    def test_a_non_query_tool_gets_only_its_own_field(self):
        s, inv = _sources(_tool("GetLayerInfo", schema=self._INFO_SCHEMA))

        s.get_layer_info(typename="wwa:hazards")

        _name, args = inv.invoke.call_args[0]
        assert args == {"typename": "wwa:hazards"}

    def test_a_query_tool_still_gets_the_full_fetch_shape(self):
        s, inv = _sources(_tool("USGSSeismicDatav1", schema=self._QUERY_SCHEMA))

        s.usgs_seismic_data(where="mag >= 4")

        _name, args = inv.invoke.call_args[0]
        assert "layer" not in args
        assert args["result_name"] == "usgs_seismic_data"
        assert args["where_clause"] == "mag >= 4"
        assert "location" in args

    def test_a_schemaless_source_is_left_alone(self):
        """No schema means no basis to prune — send the fetch shape as before."""
        s, inv = _sources(_tool("Mystery"))

        s.mystery()

        _name, args = inv.invoke.call_args[0]
        assert args["result_name"] == "mystery"
        assert "location" in args

    def test_a_schemaless_source_receives_a_keyword_unchecked(self):
        """With no schema there is nothing to check a keyword against, so it
        passes through rather than being refused."""
        s, inv = _sources(_tool("Mystery"))

        s.mystery(timespan="24h")

        _name, args = inv.invoke.call_args[0]
        assert args["timespan"] == "24h"

    def test_a_keyword_the_source_does_not_declare_raises(self):
        """The tool ignores an argument it does not declare, so sending one
        returns every row while the caller believes it narrowed the fetch."""
        s, inv = _sources(_tool("USGSSeismicDatav1", schema=self._QUERY_SCHEMA))

        with pytest.raises(ValueError, match="does not support timespan") as excinfo:
            s.usgs_seismic_data(where="mag >= 5", timespan="24h")

        assert "where=" in str(excinfo.value)
        inv.invoke.assert_not_called()

    def test_a_keyword_the_source_declares_passes_through(self):
        s, inv = _sources(_tool("WwaHazards", schema=self._WFS_SCHEMA))

        s.wwa_hazards(filter_expression="sig = 'W'", max_features=10)

        _name, args = inv.invoke.call_args[0]
        assert args["filter_expression"] == "sig = 'W'"
        assert args["max_features"] == 10

    @pytest.mark.parametrize(
        "narrowing",
        [
            {"where": "mag >= 4"},
            {"location": "POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))"},
            {"layer": 3},
        ],
    )
    def test_a_filter_the_source_cannot_apply_raises(self, narrowing):
        """Pruning a requested filter would return EVERY row while the agent
        believes it asked for a subset — a wrong answer, not a missing one."""
        s, inv = _sources(_tool("GetLayerInfo", schema=self._INFO_SCHEMA))

        with pytest.raises(ValueError, match="does not support"):
            s.get_layer_info(typename="x", **narrowing)

        inv.invoke.assert_not_called()

    def test_the_defaulted_knobs_are_still_pruned_silently(self):
        """Only a REQUESTED filter raises; the knobs this layer injects on its own
        carry no caller intent, so they prune as before."""
        s, inv = _sources(_tool("GetLayerInfo", schema=self._INFO_SCHEMA))

        s.get_layer_info(typename="wwa:hazards")

        _name, args = inv.invoke.call_args[0]
        assert args == {"typename": "wwa:hazards"}

    def test_the_refusal_names_the_filter_this_source_does_declare(self):
        """`where=` is ESRI's field name. A WFS layer filters server-side under
        `filter_expression`, so naming the unfiltered fetch first would send the
        agent to pull a whole layer and narrow it client-side on a source that
        can do the job itself.
        """
        s, _inv = _sources(_tool("WwaHazards", schema=self._WFS_SCHEMA))

        with pytest.raises(ValueError, match="filter_expression") as excinfo:
            s.wwa_hazards(where="severity = 'extreme'")

        assert "analytics.sql()" not in str(excinfo.value)


class TestLocationAcceptsASpatialDataset:
    """`location=` must accept the buffer the agent just built.

    It is documented as WKT, but handing a dataset is the natural way to say
    "features inside this area", so a spatial handle is accepted and its bounding
    box becomes the filter polygon.
    """

    def _handle(self, extent):
        return {
            "id": "cedar-buf",
            "dimensions": {"spatial": {"crs": "EPSG:4326", "extent": extent}},
        }

    def test_a_spatial_handles_bbox_becomes_the_filter_polygon(self):
        s, inv = _sources(_tool("Airport"))

        s.airport(location=self._handle([2.0, 41.0, 2.4, 41.6]))

        _name, args = inv.invoke.call_args[0]
        assert args["location"] == (
            "POLYGON((2.0 41.0, 2.4 41.0, 2.4 41.6, 2.0 41.6, 2.0 41.0))"
        )

    def test_a_wkt_string_passes_through_untouched(self):
        s, inv = _sources(_tool("Airport"))
        wkt = "POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))"

        s.airport(location=wkt)

        assert inv.invoke.call_args[0][1]["location"] == wkt

    def test_omitting_location_still_defaults_to_the_world(self):
        s, inv = _sources(_tool("Airport"))

        s.airport()

        assert "POLYGON" in inv.invoke.call_args[0][1]["location"]

    def test_a_non_spatial_dataset_raises_a_clear_error(self):
        """A tabular handle has no extent — say so instead of querying the world."""
        s, _inv = _sources(_tool("Airport"))

        with pytest.raises(ValueError, match="WKT polygon, or a SPATIAL dataset"):
            s.airport(location={"id": "cedar-tabular"})

    def test_a_pydantic_style_handle_also_resolves(self):
        """The wrapped WorkspaceObject path, not just the raw dict."""
        s, inv = _sources(_tool("Airport"))
        handle = SimpleNamespace(
            id="cedar-buf",
            dimensions=SimpleNamespace(
                spatial=SimpleNamespace(extent=[0.0, 0.0, 1.0, 1.0])
            ),
        )

        s.airport(location=handle)

        assert "POLYGON((0.0 0.0" in inv.invoke.call_args[0][1]["location"]


class TestSourceReprCarriesItsFields:
    """A source's repr must name its own fields, so help() is not mandatory.

    Naming a source's specific fields in its repr makes `dir()`-then-print enough
    to write the call, instead of a `help(...)` round trip before first use. Only
    the source-SPECIFIC fields are added: the common knobs (where/location/layer)
    are identical across sources and already on the namespace docstring, so
    repeating them per source would be noise in every listing.
    """

    _SCHEMA = {
        "properties": {
            "result_name": {"type": "string"},
            "layer": {"type": "integer"},
            "location": {"type": "string"},
            "where_clause": {"type": "string"},
            "timespan": {"type": "string"},
            "min_magnitude": {"type": "number"},
        }
    }

    def test_the_repr_names_the_source_specific_fields(self):
        s, _inv = _sources(
            _tool("USGSSeismicDatav1", description="Earthquakes.", schema=self._SCHEMA)
        )

        text = repr(s.usgs_seismic_data)

        assert "timespan" in text
        assert "min_magnitude" in text

    def test_the_common_knobs_are_not_repeated_per_source(self):
        """They are the same everywhere; listing them would be pure noise."""
        s, _inv = _sources(_tool("USGSSeismicDatav1", schema=self._SCHEMA))

        text = repr(s.usgs_seismic_data)

        assert "where_clause" not in text
        assert "result_name" not in text

    def test_a_source_with_no_extra_fields_stays_compact(self):
        s, _inv = _sources(
            _tool(
                "Simple",
                description="A plain source.",
                schema={"properties": {"layer": {"type": "integer"}}},
            )
        )

        text = repr(s.simple)

        assert "fields" not in text
        assert "A plain source." in text

    def test_the_slug_and_one_liner_survive(self):
        """The repr is what `dir()`-then-print shows; it must stay readable."""
        s, _inv = _sources(
            _tool("USGSSeismicDatav1", description="Earthquakes.", schema=self._SCHEMA)
        )

        text = repr(s.usgs_seismic_data)

        assert text.startswith("<source usgs_seismic_data")
        assert "Earthquakes." in text
