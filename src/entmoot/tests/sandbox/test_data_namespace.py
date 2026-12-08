"""Tests for the data.query SDK namespace ergonomics."""

from __future__ import annotations

from unittest.mock import MagicMock

from fangorn.entmoot.infrastructure.sandbox.sdk.data import _WORLD_WKT, DataNamespace


def _ns(sources=None):
    inv = MagicMock()
    inv.invoke = MagicMock(return_value={"id": "ds-1"})
    # data.query consults the live source list first (to resolve a bare name);
    # default to an empty catalogue so a qualified name falls straight through
    # to a raw invoke (the back-compat path these tests exercise).
    inv.list_sources = MagicMock(return_value=sources or [])
    return DataNamespace(inv), inv


class TestDataQueryDefaults:
    def test_bare_call_supplies_the_world_extent_and_the_sources_own_layer(self):
        """The common case needs no WKT/layer boilerplate. The layer is left to
        the source's default: not every service has a layer 0."""
        d, inv = _ns()
        d.query("roots-geospatial-esri-1_USGSSeismicDatav1")
        name, args = inv.invoke.call_args[0]
        assert name == "roots-geospatial-esri-1_USGSSeismicDatav1"
        assert "layer" not in args
        assert args["location"] == _WORLD_WKT
        assert args["result_name"] == "data"
        assert "where_clause" not in args  # omitted unless asked

    def test_overrides_narrow_the_query(self):
        d, inv = _ns()
        d.query(
            "roots-geospatial-esri-1_X",
            title="quakes",
            layer=1,
            location="POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))",
            where="mag >= 5",
        )
        args = inv.invoke.call_args[0][1]
        assert args["layer"] == 1
        assert args["location"] == "POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))"
        assert args["where_clause"] == "mag >= 5"
        assert args["result_name"] == "quakes"

    def test_extra_params_pass_through(self):
        d, inv = _ns()
        d.query("some-server_Tool", timespan="P1D")
        assert inv.invoke.call_args[0][1]["timespan"] == "P1D"
