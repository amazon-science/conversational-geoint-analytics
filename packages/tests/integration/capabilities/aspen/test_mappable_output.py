"""A result whose coordinates are plain columns must be mappable.

Coordinates arrive as ordinary numeric columns far more often than as geometry:
an AIS extract, a query that selected ``latitude, longitude``. Nothing carried
those columns onto the output's spatial dimension, so such a result was stored as
non-spatial — the detail view offered no way to map it and the map data path had
no coordinates to build a feature from, while the agent reported plotting it.

The output's binding is now DERIVED from its inputs': a query that keeps the
columns an input declared as coordinates keeps its input's spatial dimension, and
one that projects to unrelated columns does not. The unit tests cover the
derivation; this drives the whole chain the user sees, in both directions —
registration declares, a query inherits, the map endpoint returns drawable
features, and a scatter projection off the SAME input stays flat.

Run with:
    make dev && make port-forward
    uv run pytest \
      packages/tests/integration/capabilities/aspen/test_mappable_output.py -v
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator

import httpx
import pytest
from fixtures import scripts
from fixtures.scripts import output_dataset_ids

# Honour the LLM opt-out like the deterministic component tests do: these run no
# model, but their SDK calls reach real external sources, so a credential-less
# run must be able to skip them.
_SKIP_LLM = pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled",
)

pytestmark = [
    _SKIP_LLM,
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.llm,
    pytest.mark.timeout(300),
]

# Rows whose coordinates are plain numeric columns — the AIS shape. Registration
# DECLARES which columns those are, because nothing in the rows can say so.
_POSITION_ROWS = [
    {"mmsi": "503327737", "latitude": -20.6, "longitude": 115.6, "sog": 12.1},
    {"mmsi": "219000123", "latitude": 55.7, "longitude": 12.6, "sog": 0.4},
    {"mmsi": "232000456", "latitude": 41.9, "longitude": -87.6, "sog": 8.8},
]

# Keep the declared coordinate columns: the result inherits the input's binding
# and is mappable.
# ``schema`` resolves the id to a ref-shaped DICT carrying the real
# ``table_name`` — subscript it, per the SDK's own documented idiom. A guessed or
# interpolated table name does not resolve.
_LATLON_SCRIPT = (
    'positions = workspace.schema("{table}")\n'
    "points = analytics.sql(\n"
    "    [positions],\n"
    "    f'SELECT mmsi, latitude, longitude FROM {{positions[\"table_name\"]}}',\n"
    ")\n"
    "points"
)

# Project to unrelated columns off the SAME input. The values sit in coordinate
# range, so only refusing to read the column names keeps this off the map — the
# review finding that plotted a scatter query off Somalia.
_SCATTER_SCRIPT = (
    'positions = workspace.schema("{table}")\n'
    "scatter = analytics.sql(\n"
    "    [positions],\n"
    "    f'SELECT sog AS x, latitude AS y FROM {{positions[\"table_name\"]}}',\n"
    ")\n"
    "scatter"
)


async def _get_json(
    client: httpx.AsyncClient,
    url: str,
    workspace_id: str,
    auth_token: str,
) -> dict:
    response = await client.get(
        url,
        headers={
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        },
    )
    assert response.status_code == 200, (
        f"{url} -> {response.status_code} {response.text}"
    )
    return response.json()


@pytest.fixture
async def declared_positions(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    auth_token: str,
    unique_id: str,
) -> AsyncGenerator[tuple[str, str], None]:
    """A registered dataset that DECLARES its coordinate columns.

    This is the shape every reference source ships with (see
    ``packages/demos/datasets/*.json``): rows of plain numbers plus a
    ``spatial`` dimension naming the two that hold coordinates.
    """
    dataset_id = f"test-mappable-positions-{unique_id}"
    title = f"Declared positions {unique_id}"
    response = await authenticated_client.post(
        f"{xylem_url}/datasets",
        json={
            "dataset_id": dataset_id,
            "source": "integration-test",
            "title": title,
            "data": _POSITION_ROWS,
            "dimensions": {
                "spatial": {
                    "crs": "EPSG:4326",
                    "latitude_column": "latitude",
                    "longitude_column": "longitude",
                }
            },
        },
        headers={
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        },
    )
    assert response.status_code == 201, (
        f"fixture register failed: {response.status_code} {response.text}"
    )
    yield dataset_id, title
    await authenticated_client.delete(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        },
    )


async def _run_and_collect(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    script_sweeper: list[str],
    *,
    name: str,
    code: str,
) -> str:
    """Save and run a script, returning the id of the dataset it persisted."""
    row = await scripts.save_script_rest(
        client, entmoot_url, workspace_id, auth_token, name=name, code=code
    )
    script_sweeper.append(row["id"])

    status = await scripts.run_script_rest(
        client, entmoot_url, workspace_id, auth_token, row["id"]
    )
    # Surface the run's own error: pytest truncates the status dict, and the
    # error is the only field that says WHY, so without this a CI failure here
    # reports "failed != completed" and nothing actionable.
    assert status.get("status") == "completed", (
        f"{name} did not run: {status.get('error') or status}"
    )

    # `output_refs` carries reference objects, not bare ids — using one directly
    # in a URL asks for a dataset named after a dict.
    refs = status.get("output_refs") or []
    dataset_ids = [r["id"] if isinstance(r, dict) else r for r in refs]
    if not dataset_ids:
        dataset_ids = output_dataset_ids(status.get("events") or [])
    assert dataset_ids, f"run produced no output dataset: {status}"
    # Deleting the script does not cascade to what it persisted, so register the
    # outputs before the asserts — a failing assert must still clean up, or
    # leaked datasets accumulate and flake siblings that count them.
    script_sweeper.extend(dataset_ids)
    return dataset_ids[-1]


class TestLatLonOutputIsMappable:
    async def test_a_latlon_result_inherits_its_input_binding_and_draws(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        declared_positions: tuple[str, str],
    ) -> None:
        """A query keeping the input's coordinate columns is mappable."""
        source_id, title = declared_positions
        dataset_id = await _run_and_collect(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_sweeper,
            name="latlon-points",
            code=_LATLON_SCRIPT.format(title=title, table=source_id),
        )

        meta = await _get_json(
            authenticated_client,
            f"{xylem_url}/datasets/{dataset_id}",
            workspace_id,
            auth_token,
        )
        spatial = (meta.get("dimensions") or {}).get("spatial")
        assert spatial is not None, (
            "the result has no spatial dimension, so the UI treats it as "
            f"non-spatial and offers no way to map it: {meta.get('dimensions')}"
        )
        assert spatial.get("latitude_column") == "latitude", spatial
        assert spatial.get("longitude_column") == "longitude", spatial

        # The payload the map actually consumes: without the bindings above this
        # endpoint has nothing to build a geometry from and every feature is null.
        data = await _get_json(
            authenticated_client,
            f"{xylem_url}/datasets/{dataset_id}/data?limit=5",
            workspace_id,
            auth_token,
        )
        features = (data.get("data") or {}).get("features")
        assert features, f"no features returned for a spatial dataset: {data}"
        drawable = [f for f in features if f.get("geometry")]
        assert drawable, (
            "every feature came back with null geometry — the map would render "
            f"an empty layer: {features[:2]}"
        )
        assert drawable[0]["geometry"]["type"] == "Point", drawable[0]["geometry"]
        lon, lat = drawable[0]["geometry"]["coordinates"][:2]
        # Coordinate order is [longitude, latitude] everywhere internally, so a
        # swap here would place these vessels in the wrong hemisphere.
        assert -180.0 <= lon <= 180.0, lon
        assert -90.0 <= lat <= 90.0, lat

    async def test_a_scatter_result_off_the_same_input_is_not_mappable(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        declared_positions: tuple[str, str],
    ) -> None:
        """``SELECT sog AS x, latitude AS y`` is scatter-prep, not coordinates.

        Same spatial input as the test above, and the values are in coordinate
        range — so the ONLY thing that keeps this off the map is that the input
        never declared ``x``/``y`` as coordinates.
        """
        source_id, title = declared_positions
        dataset_id = await _run_and_collect(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_sweeper,
            name="scatter-axes",
            code=_SCATTER_SCRIPT.format(title=title, table=source_id),
        )

        meta = await _get_json(
            authenticated_client,
            f"{xylem_url}/datasets/{dataset_id}",
            workspace_id,
            auth_token,
        )
        spatial = (meta.get("dimensions") or {}).get("spatial")
        coordinates = spatial or {}
        assert not coordinates.get("latitude_column"), (
            "a scatter projection was bound as coordinates — the UI offers a map "
            f"that plots speed against latitude as a position: {spatial}"
        )
