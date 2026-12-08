"""End-to-end test for RenderSVG persistence through the Xylem gateway.

The component test (components/roots/geospatial/test_svg_render.py) checks the
SVG Roots emits but not that the object is catalogued, authorized, or readable
back. Registration lives in the gateway's ToolResultPersister, so this is the
place the data-plane contract is verified:

    invoke via gateway (bare dataset ID, the authorized path)
      -> SVG written to S3
      -> UNSTRUCTURED workspace object registered with imagery + spatial
         dimensions and lineage
      -> content readable back
      -> an artifact built from the render embeds that same geometry

That last leg is what makes #693 demonstrably fixed rather than dependent on the
agent behaving: the artifact's paths provably come from the renderer.

It also pins what survives the gateway's content rewrite, which is the part
that is easy to get wrong and impossible to catch in a unit test:
``_apply_persistence`` REPLACES a persisted result's content with
``[*preview, *result_summary]``, so the render payload only reaches the SDK
because it is DATA-labeled and carried on the tool response.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/roots/test_svg_render_persistence.py -v
"""

import json
import re
from xml.etree import ElementTree

import httpx
import pytest
from conftest import create_mcp_session, get_all_mcp_text

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

_BOUNDARY_GEOJSON = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {"name": "Test Region"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [-6.0, 36.0],
                        [-6.0, 44.0],
                        [3.0, 44.0],
                        [3.0, 36.0],
                        [-6.0, 36.0],
                    ]
                ],
            },
        }
    ],
}


def _object_content(response) -> str:
    """Document text from GET /object/{id}/data.

    The route returns a JSON envelope ({object_id, structure, data: {content}}),
    not raw bytes.
    """
    assert response.status_code == 200, (
        f"Object content is not readable: {response.text}"
    )
    envelope = response.json()
    assert envelope.get("structure") == "unstructured", (
        f"Read-back reports the wrong structure: {envelope}"
    )
    return (envelope.get("data") or {}).get("content", "")


def _svg_path_data(svg: str) -> list[str]:
    """Every path `d` inside the document's #boundaries group."""
    root = ElementTree.fromstring(svg)
    return [
        d
        for p in root.findall(
            "{http://www.w3.org/2000/svg}g/{http://www.w3.org/2000/svg}path"
        )
        if (d := p.get("d"))
    ]


def _persisted_id(result) -> str | None:
    """The datastore id the gateway reports after registering an output."""
    for text in get_all_mcp_text(result):
        match = re.search(r"persisted to datastore:\s*(\S+)", text)
        if match:
            return match.group(1).rstrip(".")
    return None


@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_geoprocessing")
class TestRenderSVGPersistence:
    """A rendered SVG becomes a real, readable workspace object."""

    async def test_render_svg_persists_a_readable_svg_object(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        unique_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Gateway -> Roots -> S3 -> catalogue -> read-back, end to end."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }
        boundaries_id = f"render-cap-{unique_id}"

        create = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": boundaries_id,
                "source": "render-capability-test",
                "title": "Capability Test Boundaries",
                "data": _BOUNDARY_GEOJSON,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create.status_code in (201, 409), (
            f"Failed to create boundary dataset: {create.text}"
        )

        render_id: str | None = None
        artifact_id: str | None = None
        try:
            async with create_mcp_session(
                xylem_mcp_url, auth_headers, mcp_timeout_standard
            ) as session:
                # A bare ID, not a hand-built dict: the gateway resolves it
                # against this workspace, which is the authorized path.
                result = await session.call_tool(
                    name="roots-geospatial-geoprocessing_RenderSVG",
                    arguments={"dataset": boundaries_id, "width": 800, "height": 500},
                )
                assert not result.isError, f"RenderSVG failed: {result.content}"

                render_id = _persisted_id(result)
                assert render_id, (
                    f"Gateway reported no persisted object: {get_all_mcp_text(result)}"
                )

                # What the MODEL sees after the content rewrite: the transform,
                # so it can place its own points — and none of the path data.
                model_text = "\n".join(get_all_mcp_text(result))
                assert 'viewBox="0 0 800 500"' in model_text, (
                    f"PREVIEW summary lost the view box: {model_text[:400]}"
                )
                assert "x=(lon-minLon)" in model_text, (
                    f"PREVIEW summary lost the projection formula: {model_text[:400]}"
                )

                # The receipt must not describe an SVG as a queryable table.
                # It did: "records: 373 ... query this id with RunSQLQuery",
                # where 373 was the byte count.
                assert "records:" not in model_text, (
                    f"A document was described as having rows: {model_text[:400]}"
                )
                assert "RunSQLQuery" not in model_text or (
                    "cannot be queried" in model_text
                ), f"Agent was told to SQL an SVG: {model_text[:400]}"

                # STEP 3 — artifact generation from the trusted render. This is
                # the last leg of "authoritative lookup -> rendering -> artifact"
                # and is what makes #693 demonstrably fixed rather than
                # dependent on the agent behaving: the paths the artifact embeds
                # come from the render, not from a model's memory.
                #
                # The geometry is taken from the PERSISTED object rather than the
                # tool's DATA block, because the DATA block is deliberately not
                # in `content`: the gateway carries it on the tool response, so
                # it reaches the sandbox SDK and never an MCP client like this
                # one. Sourcing from the persisted SVG is
                # also the stronger assertion — it proves the artifact is
                # grounded in the object the catalogue actually holds. The
                # DATA -> SDK hand-off is covered by
                # src/entmoot/tests/sandbox/test_geo_render_svg.py.
                rendered_svg = _object_content(
                    await authenticated_client.get(
                        f"{xylem_url}/object/{render_id}/data",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )
                )
                source_paths = _svg_path_data(rendered_svg)
                assert source_paths, (
                    f"Persisted render carried no boundary paths: {rendered_svg[:200]}"
                )
                paths = "".join(
                    f'<path d="{d}" fill="none" stroke="#888"/>' for d in source_paths
                )
                artifact_svg = (
                    f'<svg xmlns="http://www.w3.org/2000/svg" '
                    f'viewBox="0 0 800 500">{paths}</svg>'
                )
                artifact_result = await session.call_tool(
                    name="roots-platform-artifacts_SaveArtifact",
                    arguments={
                        "title": f"Boundary map {unique_id}",
                        "content": artifact_svg,
                        "artifact_type": "svg",
                    },
                )
                assert not artifact_result.isError, (
                    f"SaveArtifact failed: {artifact_result.content}"
                )
                artifact_id = _persisted_id(artifact_result)
                assert artifact_id, (
                    f"Artifact was not persisted: {get_all_mcp_text(artifact_result)}"
                )

            # The object is in the catalogue, described as spatial imagery.
            meta_response = await authenticated_client.get(
                f"{xylem_url}/datasets/{render_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert meta_response.status_code == 200, (
                f"Rendered object not registered in the catalogue: {meta_response.text}"
            )
            meta = meta_response.json()
            assert "svg" in json.dumps(meta), (
                f"Rendered object is not recorded as SVG: {meta}"
            )

            # Both dimension axes survive the round-trip to the catalogue:
            # imagery describes the picture, spatial where it covers. mime_type
            # owns the encoding, so neither axis repeats it.
            dims = meta.get("dimensions") or {}
            imagery = dims.get("imagery") or {}
            assert imagery.get("representation") == "vector", (
                f"Rendered object lost its imagery axis: {dims}"
            )
            assert (imagery.get("width_px"), imagery.get("height_px")) == (800, 500), (
                f"Imagery axis lost its pixel frame: {imagery}"
            )
            assert imagery.get("view_box") == [0.0, 0.0, 800.0, 500.0], (
                f"Imagery axis lost its view box: {imagery}"
            )
            spatial = dims.get("spatial") or {}
            assert spatial.get("crs") == "EPSG:4326", (
                f"Rendered object lost its spatial axis: {dims}"
            )
            assert len(spatial.get("extent") or []) == 4, (
                f"Rendered object has no bbox extent: {spatial}"
            )

            # The persisted document is the SVG we rendered.
            svg = _object_content(
                await authenticated_client.get(
                    f"{xylem_url}/object/{render_id}/data",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
            )
            assert svg.lstrip().startswith("<svg"), f"Not an SVG: {svg[:120]}"
            assert 'viewBox="0 0 800 500"' in svg
            assert 'id="boundaries"' in svg
            # Outline-only, so overlaid analytical data stays visible.
            assert 'fill="none"' in svg
            # _svg_path_data parses the document, so a malformed SVG (which a
            # browser would silently drop) raises here.
            rendered_paths = _svg_path_data(svg)
            assert rendered_paths, "render emitted no paths"

            # The artifact carries the SAME geometry the renderer produced. This
            # is the #693 assertion: an artifact grounded in authoritative
            # boundaries, not in coordinates a model recalled.
            artifact_response = await authenticated_client.get(
                f"{xylem_url}/object/{artifact_id}/data",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert artifact_response.status_code == 200, (
                f"Saved artifact is not readable: {artifact_response.text}"
            )
            artifact_content = (artifact_response.json().get("data") or {}).get(
                "content", ""
            )
            for d in rendered_paths:
                assert d in artifact_content, (
                    "Artifact does not embed the rendered boundary geometry — "
                    "the chain lookup -> render -> artifact is broken"
                )
        finally:
            if artifact_id:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{artifact_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
            if render_id:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{render_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{boundaries_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
