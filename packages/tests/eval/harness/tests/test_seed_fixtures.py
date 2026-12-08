"""Tests for deterministic eval seed fixtures."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from packages.tests.eval.harness.seed_fixtures import (
    build_document_fixture,
    build_fixture,
)

ROW_KEYS = {"CRAFT_ID", "TIMESTAMP", "LAT", "LON", "SPEED"}


def _assert_row_schema(rows: list[dict]) -> None:
    assert rows
    assert all(set(row) == ROW_KEYS for row in rows)


def test_ais_ports_fixture_is_deterministic_and_schema_stable():
    first = build_fixture("ais_ports")
    second = build_fixture("ais_ports")

    assert len(first) == 3360
    assert first == second
    _assert_row_schema(first)

    craft_groups = {row["CRAFT_ID"].rsplit("_", 1)[0] for row in first}
    assert {"vessel_-25", "vessel_-28", "vessel_-31"}.issubset(craft_groups)
    assert {"transit_-32", "transit_-26"}.issubset(craft_groups)


def test_ais_corridors_fixture_is_deterministic_and_schema_stable():
    first = build_fixture("ais_corridors")
    second = build_fixture("ais_corridors")

    assert len(first) == 2790
    assert first == second
    _assert_row_schema(first)

    craft_groups = {row["CRAFT_ID"].split("_v", 1)[0] for row in first}
    assert {
        "portA",
        "portB",
        "portC",
        "corr_ab",
        "corr_ac",
        "corr_bc",
    }.issubset(craft_groups)


def test_ais_tidal_strait_fixture_is_deterministic_and_schema_stable():
    first = build_fixture("ais_tidal_strait")
    second = build_fixture("ais_tidal_strait")

    assert len(first) == 2880
    assert first == second
    # This fixture carries a heading column the other two do not; without one no
    # bearing signal of DetectCycles is exercisable against seeded data.
    assert all(set(row) == ROW_KEYS | {"COURSE"} for row in first)
    assert {row["CRAFT_ID"].split("_v", 1)[0] for row in first} == {"strait"}


def test_ais_tidal_strait_fixture_actually_reverses_direction():
    """The fixture must exhibit the pattern its scenario asserts on.

    A golden scenario whose seed data does not contain the phenomenon can never
    pass, and evals only run against a live cluster — so unit CI would not catch
    it. Assert the reversal is present and detectable here, where it is cheap.
    """
    import numpy as np
    import pandas as pd

    from fangorn.roots.geospatial.science.cells import compute_cell_axial_reversal
    from fangorn.roots.geospatial.science.signal import analyze_periodicity

    frame = pd.DataFrame(build_fixture("ais_tidal_strait"))
    # One H3 cell would be ideal but the jitter straddles a boundary; group by a
    # rounded position so this test does not depend on h3 being installed.
    frame["h3_cell"] = "strait"

    result = compute_cell_axial_reversal(
        frame, bearing_col="COURSE", time_col="TIMESTAMP"
    )

    assert result["n_cells_scored"] == 1
    assert float(result["cells"].iloc[0]["amplitude"]) > 0.9, (
        "the along-channel direction must fully reverse"
    )

    series = result["series"]
    found = analyze_periodicity(
        series["axial_projection"].values.astype(float),
        stride_hours=3.0,
        sample_times=series["timestamp"].values,
    )
    assert found["n_periods"] > 0
    top = found["periods"].iloc[0]
    assert float(top.period_hours) == pytest.approx(12.0, abs=1.0), (
        "6h one way and 6h the other is a 12h cycle"
    )
    assert float(top.power_fraction) > 0.9
    assert np.isfinite(series["axial_projection"]).all()


def test_ais_deviations_fixture_is_deterministic_and_schema_stable():
    first = build_fixture("ais_deviations")
    second = build_fixture("ais_deviations")

    # 18 conformant + 3 deviating vessels, 60 pings each.
    assert len(first) == 21 * 60
    assert first == second
    # Deliberately non-standard columns (#715) — the agent must map roles.
    assert all(set(row) == {"vessel", "ts", "y", "x", "spd", "brg"} for row in first)

    craft = {row["vessel"] for row in first}
    assert sum(c.startswith("conform_") for c in craft) == 18
    assert sum(c.startswith("deviant_") for c in craft) == 3


def test_ais_deviations_fixture_actually_deviates():
    """The deviating vessels must end clearly south of the conformant fleet.

    A scenario whose seed data does not contain the deviation can never pass,
    and evals only run live — so assert the phenomenon here, where it is cheap.
    Conformant tracks run east along lat ~-25.0; deviants veer to lat ~-27.5.
    """
    import pandas as pd

    frame = pd.DataFrame(build_fixture("ais_deviations"))
    final_lat = frame.sort_values("ts").groupby("vessel")["y"].last()
    conform = final_lat[final_lat.index.str.startswith("conform_")]
    deviant = final_lat[final_lat.index.str.startswith("deviant_")]

    # Clear, jitter-proof separation: every deviant ends south of every
    # conformant vessel (deviants near -27.5, conformant near -25.0).
    assert deviant.max() < conform.min() - 1.0
    assert conform.min() > -26.0
    assert deviant.max() < -26.5


def test_weather_fixtures_differ_as_claimed():
    """Northern is cold/humid, southern warm/dry — the contrast the judge scores.

    Means must be far enough apart that an honest AVG() comparison is
    unambiguous; a scenario seeded with overlapping distributions could pass by
    luck.
    """
    import pandas as pd

    north = pd.DataFrame(build_fixture("weather_northern"))
    south = pd.DataFrame(build_fixture("weather_southern"))

    assert 10.0 <= north["temperature_c"].mean() <= 14.0
    assert 24.0 <= south["temperature_c"].mean() <= 27.0
    assert north["humidity_pct"].mean() > south["humidity_pct"].mean() + 20
    # Non-overlapping temperature ranges — the separation is unmistakable.
    assert north["temperature_c"].max() < south["temperature_c"].min()


def test_wildfire_fixture_is_deterministic_and_schema_stable():
    first = build_fixture("wildfire_state_codes")
    second = build_fixture("wildfire_state_codes")

    assert len(first) == 62
    assert first == second
    assert all(set(row) == {"IncidentName", "POOState", "DailyAcres"} for row in first)
    # The scenario scores this total, and it comes out of a seeded rng stream. An
    # rng change would move it silently, and evals only run live — so anchor it
    # here, where unit CI catches the drift.
    oregon_acres = sum(row["DailyAcres"] for row in first if row["POOState"] == "US-OR")
    assert round(oregon_acres, 1) == 65719.3, (
        "golden.yaml's expected_oregon_acres no longer matches the fixture"
    )


def test_wildfire_fixture_spells_oregon_in_a_way_no_model_would_guess():
    """The scenario scores a COUNT only the true literal can produce.

    Its whole point is that ``POOState = 'OR'`` matches nothing while ``US-OR``
    matches 17 rows. If the fixture ever carried bare state codes the scenario
    would pass without exercising the capability, and evals only run live — so
    the trap is asserted here, where it is cheap.
    """
    rows = build_fixture("wildfire_state_codes")
    states = [row["POOState"] for row in rows]

    assert states.count("US-OR") == 17, "the scored COUNT the scenario pins"
    assert states.count("OR") == 0, "the bare guess must match nothing"
    assert all(s.startswith("US-") for s in states)
    # Low-cardinality enough to be enumerated, and no code contains another as a
    # substring, so a recovered LIKE '%OR%' stays correct.
    assert len(set(states)) == 5
    assert sum(other != "US-OR" and "OR" in other for other in set(states)) == 0
    # IncidentName is unique per row, so the fixture has to stay ABOVE
    # summarize()'s low-cardinality gate (50 by default) or the enrichment would
    # enumerate 15 incident names as a vocabulary — noise in the text the agent
    # reads, and POOState would be one of three sections rather than the answer.
    assert len({row["IncidentName"] for row in rows}) == 62 > 50


@pytest.mark.asyncio
async def test_seed_dataset_forwards_dimensions_in_request_body():
    """`dimensions` must reach the create-dataset POST body when set, and the
    key must be absent when not — this branch is what makes the live-only
    route_deviation scenario spatial (its y/x columns), so a silent drop would
    surface only in the live eval, the exact hole this suite closes.
    """
    from unittest.mock import AsyncMock, MagicMock, patch

    from packages.tests.eval.harness.seed_fixtures import seed_dataset

    def _client_ctx(post: AsyncMock) -> MagicMock:
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.post = post
        return client

    dims = {
        "spatial": {"crs": "EPSG:4326", "latitude_column": "y", "longitude_column": "x"}
    }
    post = AsyncMock(return_value=MagicMock(status_code=201))
    with patch(
        "packages.tests.eval.harness.seed_fixtures.httpx.AsyncClient",
        return_value=_client_ctx(post),
    ):
        await seed_dataset(
            "http://xylem",
            "ws-1",
            "tok",
            "ds-1",
            "T",
            [{"y": 1, "x": 2}],
            dimensions=dims,
        )
    assert post.await_args.kwargs["json"]["dimensions"] == dims

    # Omitted → the key is absent (not dimensions=None), so the API default applies.
    post_none = AsyncMock(return_value=MagicMock(status_code=201))
    with patch(
        "packages.tests.eval.harness.seed_fixtures.httpx.AsyncClient",
        return_value=_client_ctx(post_none),
    ):
        await seed_dataset(
            "http://xylem", "ws-1", "tok", "ds-1", "T", [{"y": 1, "x": 2}]
        )
    assert "dimensions" not in post_none.await_args.kwargs["json"]


def test_unknown_fixture_raises_value_error():
    with pytest.raises(ValueError, match="Unknown fixture 'unknown'"):
        build_fixture("unknown")


# ── document fixtures (BLOB uploads for the text-analysis tools) ──────────


def test_single_page_pdf_fixture_is_a_valid_one_page_pdf():
    content, mime_type = build_document_fixture("single_page_pdf")

    assert mime_type == "application/pdf"
    assert content.startswith(b"%PDF-")
    assert content.rstrip().endswith(b"%%EOF")
    # One /Page plus the single /Pages tree node.
    assert content.count(b"/Type /Page") == 2


def test_multi_page_pdf_fixture_has_several_pages():
    content, _ = build_document_fixture("multi_page_pdf")

    assert content.startswith(b"%PDF-")
    # A multi-page PDF is the whole point of this fixture: AnalyzeDocument has
    # to split it and keep the original page numbers. If this ever renders a
    # single page, documents_analyze_multi_page_pdf silently stops testing the
    # split and starts passing for the wrong reason.
    assert content.count(b"/Type /Page") > 2


def test_oversized_pdf_fixture_is_over_the_sync_source_cap():
    content, mime_type = build_document_fixture("oversized_pdf")

    assert mime_type == "application/pdf"
    assert content.startswith(b"%PDF-")
    # documents_oversized_requires_async_pair only forces the async pair while
    # the file stays above AnalyzeDocument's source-document limit (25 MiB by
    # default). If this shrinks, the scenario starts passing via AnalyzeDocument.
    assert len(content) > 25 * 1024 * 1024


def test_unknown_document_fixture_raises_value_error():
    with pytest.raises(ValueError, match="Unknown document fixture 'nope'"):
        build_document_fixture("nope")


@pytest.mark.asyncio
async def test_seed_document_presigns_uploads_then_completes():
    """The three-step upload, in order: mime_type declared once at presign,
    then the object completed by its ref id alone."""
    from packages.tests.eval.harness.seed_fixtures import seed_document

    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)

    presign_response = MagicMock(status_code=201)
    presign_response.json = MagicMock(
        return_value={
            "upload_url": "https://s3.example/put",
            "expires_in": 3600,
            "s3_key": "ws-1/upload-abc123",
            "ref": {"id": "upload-abc123"},
        }
    )
    client.post = AsyncMock(side_effect=[presign_response, MagicMock(status_code=200)])
    client.put = AsyncMock(return_value=MagicMock(status_code=200))

    with patch(
        "packages.tests.eval.harness.seed_fixtures.httpx.AsyncClient",
        return_value=client,
    ):
        object_id = await seed_document(
            "http://xylem",
            "ws-1",
            "tok",
            "Fixture doc",
            b"%PDF-1.4 fake",
            "application/pdf",
        )

    assert object_id == "upload-abc123"

    presign_call, complete_call = client.post.await_args_list
    assert presign_call.args[0].endswith("/api/v1/upload/presign")
    assert presign_call.kwargs["json"]["mime_type"] == "application/pdf"
    assert presign_call.kwargs["json"]["structure"] == "blob"

    # Bytes go to the presigned URL itself, not through the API, and without
    # an Authorization header — that would be a second signature and S3 would
    # reject it.
    put_call = client.put.await_args
    assert put_call.args[0] == "https://s3.example/put"
    assert put_call.kwargs["content"] == b"%PDF-1.4 fake"
    assert "Authorization" not in put_call.kwargs["headers"]

    # Complete takes the id and nothing else: the object was described at
    # presign, and xylem refuses a request that re-describes it.
    assert complete_call.args[0].endswith("/api/v1/upload/complete")
    assert complete_call.kwargs["json"] == {"id": "upload-abc123"}


@pytest.mark.asyncio
async def test_seed_document_raises_when_presign_rejected():
    from packages.tests.eval.harness.seed_fixtures import seed_document

    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = AsyncMock(return_value=MagicMock(status_code=403, text="forbidden"))

    with (
        patch(
            "packages.tests.eval.harness.seed_fixtures.httpx.AsyncClient",
            return_value=client,
        ),
        pytest.raises(RuntimeError, match="presign 'Fixture doc' failed"),
    ):
        await seed_document(
            "http://xylem", "ws-1", "tok", "Fixture doc", b"x", "application/pdf"
        )


@pytest.mark.asyncio
async def test_seed_workspace_skill_posts_to_entmoot_skills_and_raises_on_reject():
    from packages.tests.eval.harness.seed_fixtures import seed_workspace_skill

    def _client_ctx(post: AsyncMock) -> MagicMock:
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        client.post = post
        return client

    post = AsyncMock(return_value=MagicMock(status_code=201))
    with patch(
        "packages.tests.eval.harness.seed_fixtures.httpx.AsyncClient",
        return_value=_client_ctx(post),
    ):
        await seed_workspace_skill("http://entmoot", "ws-1", "tok", "s-1", "D", "I")
    assert post.await_args.args[0] == "http://entmoot/api/v1/skills"
    assert post.await_args.kwargs["headers"]["X-Fangorn-Workspace"] == "ws-1"
    assert post.await_args.kwargs["json"] == {
        "name": "s-1",
        "description": "D",
        "instructions": "I",
    }

    rejected = AsyncMock(return_value=MagicMock(status_code=403, text="forbidden"))
    with (
        patch(
            "packages.tests.eval.harness.seed_fixtures.httpx.AsyncClient",
            return_value=_client_ctx(rejected),
        ),
        pytest.raises(RuntimeError, match="403"),
    ):
        await seed_workspace_skill("http://entmoot", "ws-1", "tok", "s-1", "D", "I")
