"""Tests for the geo.render SDK method."""

from __future__ import annotations

from unittest.mock import MagicMock

from fangorn.entmoot.infrastructure.sandbox.sdk.geo import GeoNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker


def _ns(invoke_return=None):
    inv = MagicMock(spec=SDKToolInvoker)
    inv.invoke = MagicMock(return_value=invoke_return or {"view_box": "0 0 800 500"})
    inv.coerce_ref = MagicMock(side_effect=lambda v: v)
    return GeoNamespace(inv), inv


class TestGeoRenderSvg:
    def test_maps_to_render_svg_tool(self):
        geo, inv = _ns()
        geo.render_svg("boundaries-ds")
        name, args = inv.invoke.call_args[0]
        assert name == "roots-geospatial-geoprocessing_RenderSVG"
        assert args["dataset"] == "boundaries-ds"

    def test_omits_every_unsupplied_tunable(self):
        """The tool's Field(default=...) must stay the single source of truth.

        Forwarding a client-side default would shadow the server's, so changing
        the tool default would silently not apply to sandbox scripts.
        """
        geo, inv = _ns()
        geo.render_svg("boundaries-ds")
        args = inv.invoke.call_args[0][1]
        assert set(args) == {"dataset"}

    def test_forwards_bbox_and_projection(self):
        geo, inv = _ns()
        geo.render_svg(
            "b",
            bbox=[-6.0, 30.0, 37.0, 46.0],
            projection="mercator",
            width=1024,
            height=640,
        )
        args = inv.invoke.call_args[0][1]
        assert args["bbox"] == [-6.0, 30.0, 37.0, 46.0]
        assert args["projection"] == "mercator"
        assert args["width"] == 1024
        assert args["height"] == 640

    def test_coerces_dataset_reference(self):
        geo, inv = _ns()
        geo.render_svg({"id": "b1"})
        inv.coerce_ref.assert_called_once_with({"id": "b1"})

    def test_flattens_the_data_record_and_keeps_the_handle(self):
        """The gateway returns a handle with the render payload under ``data``.

        A persisted tool result comes back as a WorkspaceRef, and the paths ride
        a DATA block the gateway carries on ``data`` as a single record. Without
        flattening, every script would have to write
        ``bm["data"][0]["features"]`` and know why.
        """
        geo, _ = _ns({
            "id": "render-1",
            "title": "World Countries — rendered boundaries",
            "data": [
                {
                    "view_box": "0 0 800 500",
                    "features": [{"name": "Spain", "d": "M0,0 L1,1Z"}],
                    "projection_hint": {"kind": "equirectangular"},
                }
            ],
        })
        out = geo.render_svg("b")

        assert out["view_box"] == "0 0 800 500"
        assert out["features"] == [{"name": "Spain", "d": "M0,0 L1,1Z"}]
        assert out["projection_hint"]["kind"] == "equirectangular"
        # The persisted object stays reachable, without the bulk duplicated.
        assert out["object"] == {
            "id": "render-1",
            "title": "World Countries — rendered boundaries",
        }
        assert "data" not in out

    def test_returns_the_raw_result_when_there_is_no_data_record(self):
        """An error or non-persisted result must surface, not raise KeyError."""
        geo, _ = _ns({"error": "boundaries dataset is empty"})
        assert geo.render_svg("b") == {"error": "boundaries dataset is empty"}
