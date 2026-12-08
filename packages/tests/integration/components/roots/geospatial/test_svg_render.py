"""Integration tests for the Roots Geospatial RenderSVG MCP tool.

The tool is invoked through Xylem's REST invoke, the path the sandbox SDK
takes: the render payload travels as a DATA block, which Xylem carries on the
invocation's ``data`` field and strips from MCP content, so a passthrough MCP
session never sees it.
"""

import pytest

from fangorn.heartwood.models.gateway import ToolInvocationResult


def _find_render_payload(result: ToolInvocationResult) -> dict | None:
    """The render payload from the DATA block: a single-record list.

    Wrapped in a list because that is what the gateway's DATA contract requires;
    the one record holds the whole SvgRender so the transform travels with the
    paths it describes.
    """
    rows = result.data or []
    if len(rows) == 1 and "view_box" in rows[0]:
        return rows[0]
    return None


pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestRenderSVGOperation:
    """RenderSVG renders a boundary dataset into an inline SVG render."""

    async def test_render_svg_operation(
        self,
        require_roots_geospatial_geoprocessing: None,
        require_core_stack: None,
        authenticated_client,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """RenderSVG projects boundary polygons into a self-contained SVG map."""
        # Create input dataset with a boundary polygon
        input_dataset_id = f"render-test-{unique_id}"
        dataset_title = "SvgRender Test Boundaries"
        geojson_data = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": "Test Region"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [-122.5, 37.9],
                                [-122.5, 37.6],
                                [-122.2, 37.6],
                                [-122.2, 37.9],
                                [-122.5, 37.9],
                            ]
                        ],
                    },
                }
            ],
        }

        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": input_dataset_id,
                "source": "render-test",
                "title": dataset_title,
                "data": geojson_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code in [201, 409], (
            f"Failed to create input dataset: {create_response.text}"
        )

        # The dataset now exists (201) or already existed (409); from here on,
        # everything runs under try/finally so a failure between creation and
        # the tool call still tears the dataset down.
        rendered_id: str | None = None
        try:
            meta_response = await authenticated_client.get(
                f"{xylem_url}/datasets/{input_dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert meta_response.status_code == 200
            assert meta_response.json().get("location"), "Input dataset has no location"

            # A bare id: the gateway resolves it against this workspace, which
            # is the authorized path.
            response = await authenticated_client.post(
                f"{xylem_url}/gateway/tools/roots-geospatial-geoprocessing/RenderSVG/invoke",
                json={
                    "arguments": {
                        "dataset": input_dataset_id,
                        "projection": "equirectangular",
                        "width": 800,
                        "height": 500,
                    }
                },
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=60.0,
            )
            assert response.status_code == 200, (
                f"RenderSVG invoke failed: {response.status_code} {response.text}"
            )
            result = ToolInvocationResult.model_validate(response.json())
            rendered_id = result.datastore_ref
            assert not result.is_error, (
                f"RenderSVG operation failed: {result.get_error_text()}"
            )

            payload = _find_render_payload(result)
            assert payload is not None, (
                f"RenderSVG returned no SvgRender payload: {result.data}; "
                f"content: {result.get_text_content()}"
            )

            assert payload.get("view_box") == "0 0 800 500", (
                f"Unexpected view_box: {payload.get('view_box')}"
            )
            assert payload.get("projection") == "equirectangular", (
                f"Unexpected projection: {payload.get('projection')}"
            )

            features = payload.get("features") or []
            assert features, f"SvgRender has no rendered features: {payload}"
            for feature in features:
                d = feature.get("d") or ""
                assert d.startswith("M") and "Z" in d, (
                    f"Feature has no valid SVG path 'd': {feature}"
                )
            assert any(f.get("name") == "Test Region" for f in features), (
                f"Rendered features missing expected label: {features}"
            )

            hint = payload.get("projection_hint") or {}
            assert hint.get("kind") == "equirectangular", (
                f"projection_hint missing/incorrect kind: {hint}"
            )
            assert hint.get("width") == 800 and hint.get("height") == 500, (
                f"projection_hint dimensions do not match request: {hint}"
            )
            assert len(hint.get("bbox") or []) == 4, (
                f"projection_hint bbox is not [minLon,minLat,maxLon,maxLat]: {hint}"
            )
            assert hint.get("formula"), (
                f"projection_hint has no projection formula: {hint}"
            )

            assert dataset_title in (payload.get("attribution") or ""), (
                f"Attribution not derived from dataset title: "
                f"{payload.get('attribution')!r}"
            )

            # The render is registered as a workspace object, not just a
            # payload: SVG, spatially described, and traceable to the
            # boundary dataset it came from. Reading the object's bytes back
            # is covered by capabilities/roots/test_svg_render_persistence.py.
            assert result.persisted and rendered_id, (
                f"RenderSVG output was not persisted: {result.get_text_content()}"
            )
            rendered_response = await authenticated_client.get(
                f"{xylem_url}/datasets/{rendered_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert rendered_response.status_code == 200, rendered_response.text
            rendered = rendered_response.json()
            assert rendered.get("mime_type") == "image/svg+xml", (
                f"Rendered object is not an SVG: {rendered}"
            )
            assert rendered.get("id"), f"Rendered object has no id: {rendered}"
            assert rendered.get("structure") == "unstructured", (
                f"Rendered SVG must be UNSTRUCTURED: {rendered}"
            )
            assert rendered.get("location", "").endswith(".svg"), (
                f"Rendered object was not written as .svg: {rendered}"
            )
            spatial = (rendered.get("dimensions") or {}).get("spatial") or {}
            assert spatial.get("crs") == "EPSG:4326", (
                f"Rendered object missing WGS 84 spatial axis: {rendered}"
            )
            assert len(spatial.get("extent") or []) == 4, (
                f"Rendered object has no bbox extent: {spatial}"
            )
            assert input_dataset_id in (
                (rendered.get("provenance") or {}).get("parent_ids") or []
            ), f"Rendered object has no lineage to its boundaries: {rendered}"
        finally:
            for dataset_id in (rendered_id, input_dataset_id):
                if dataset_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{dataset_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )
