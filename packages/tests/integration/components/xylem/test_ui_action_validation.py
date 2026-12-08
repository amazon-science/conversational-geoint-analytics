"""Integration tests for Xylem UIAction batch validation (#529).

The UIAction MCP tool validates the requested action batch server-side:
malformed input gets an explicit error (never a success claim),
dataset-bearing map actions are checked against authenticated workspace
metadata (existence + spatial capability), and the per-item report lists
accepted/rejected results in input order so the agent can correct itself.
Xylem cannot observe browser state, so accepted items say "requested",
never "executed".

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/xylem/test_ui_action_validation.py -v
"""

import json
from collections.abc import AsyncGenerator

import httpx
import pytest
from conftest import create_mcp_session, get_mcp_text

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


async def _create_dataset(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    dataset_id: str,
    data: dict | list,
    dimensions: dict | None = None,
) -> None:
    body = {
        "dataset_id": dataset_id,
        "source": "integration-test",
        "title": f"UIAction fixture {dataset_id}",
        "data": data,
    }
    if dimensions is not None:
        body["dimensions"] = dimensions
    response = await client.post(
        f"{xylem_url}/datasets",
        json=body,
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 201, (
        f"Fixture dataset create failed: {response.status_code} {response.text}"
    )


@pytest.fixture
async def spatial_dataset_id(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
    sample_geojson: dict,
) -> AsyncGenerator[str, None]:
    """A GeoJSON (spatial) dataset — valid target for map actions."""
    dataset_id = f"test-uiaction-spatial-{unique_id}"
    await _create_dataset(
        authenticated_client, xylem_url, workspace_id, dataset_id, sample_geojson
    )
    yield dataset_id
    await authenticated_client.delete(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


def _duckdb_type(value: object) -> str:
    return {int: "BIGINT", float: "DOUBLE"}.get(type(value), "VARCHAR")


def _tabular(row: dict, identity: str | None = None) -> dict:
    """A ``dimensions`` body declaring ``row``'s columns, as a connector records."""
    columns = [
        {"name": name, "type": _duckdb_type(value)} for name, value in row.items()
    ]
    return {"tabular": {"columns": columns, "identity_column": identity}}


@pytest.fixture
async def summary_table_id(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
) -> AsyncGenerator[str, None]:
    """A table with a recorded schema that has none of the block columns."""
    dataset_id = f"test-uiaction-summary-{unique_id}"
    row = {"region": "north", "vessels": "12"}
    await _create_dataset(
        authenticated_client,
        xylem_url,
        workspace_id,
        dataset_id,
        [row, {"region": "south", "vessels": "7"}],
        dimensions=_tabular(row),
    )
    yield dataset_id
    await authenticated_client.delete(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


@pytest.fixture
async def uploaded_pdf_id(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
) -> AsyncGenerator[str, None]:
    """A real uploaded PDF: presigned PUT to storage, then completed.

    Unit tests hand-build the metadata ``open_document`` reads. Only a real
    upload shows that Xylem hydrates it with ``structure=BLOB`` and the
    ``mime_type`` the viewer needs.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    presign = await authenticated_client.post(
        f"{xylem_url}/upload/presign",
        headers=headers,
        json={
            "title": f"UIAction document {unique_id}.pdf",
            "mime_type": "application/pdf",
            "structure": "blob",
            "description": "Fixture for open_document validation.",
        },
    )
    assert presign.status_code == 201, presign.text
    minted = presign.json()
    document_id = minted["ref"]["id"]
    try:
        # No auth headers: the signed URL carries its own credentials.
        async with httpx.AsyncClient(timeout=60.0) as anonymous:
            put = await anonymous.put(
                minted["upload_url"],
                content=b"%PDF-1.4\n%%EOF\n",
                headers={"Content-Type": "application/pdf"},
            )
        assert put.status_code in (200, 204), f"PUT failed: {put.status_code}"
        complete = await authenticated_client.post(
            f"{xylem_url}/upload/complete", headers=headers, json={"id": document_id}
        )
        assert complete.status_code == 200, complete.text
        yield document_id
    finally:
        await authenticated_client.delete(
            f"{xylem_url}/datasets/{document_id}", headers=headers
        )


@pytest.fixture
async def extracted_text_table_id(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
    uploaded_pdf_id: str,
) -> AsyncGenerator[str, None]:
    """A table with the columns an extraction persists, so ``open_document`` can
    place blocks with it. Real parquet and a real catalogue entry.

    The column schema is declared on registration, as Roots' persist does for the
    tables the platform produces (extractions, query results, saved datasets).
    ``POST /datasets`` records only what it is told, so without ``dimensions`` the
    entry has no schema and ``open_document`` rightly refuses it."""
    dataset_id = f"test-uiaction-chunks-{unique_id}"
    rows = [
        {
            "block_id": f"b{i}",
            "block_type": "LAYOUT_TEXT",
            "document_id": uploaded_pdf_id,
            "page": 1,
            "text": f"block {i}",
            "bbox_left": 0.1,
            "bbox_top": 0.1 * i,
            "bbox_width": 0.5,
            "bbox_height": 0.05,
        }
        for i in range(1, 4)
    ]
    await _create_dataset(
        authenticated_client,
        xylem_url,
        workspace_id,
        dataset_id,
        rows,
        dimensions=_tabular(rows[0], identity="block_id"),
    )
    yield dataset_id
    await authenticated_client.delete(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


@pytest.fixture
async def tabular_dataset_id(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
    sample_tabular_data: list[dict],
) -> AsyncGenerator[str, None]:
    """A tabular (non-spatial) dataset — must be rejected for map actions."""
    dataset_id = f"test-uiaction-tabular-{unique_id}"
    await _create_dataset(
        authenticated_client,
        xylem_url,
        workspace_id,
        dataset_id,
        sample_tabular_data,
    )
    yield dataset_id
    await authenticated_client.delete(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


async def _call_ui_action(
    xylem_mcp_url: str,
    auth_token: str,
    workspace_id: str,
    timeout: float,
    actions: str,
) -> str:
    """Call the UIAction tool and return its report text."""
    auth_headers = {
        "Authorization": f"Bearer {auth_token}",
        "X-Fangorn-Workspace": workspace_id,
    }
    async with create_mcp_session(xylem_mcp_url, auth_headers, timeout) as session:
        result = await session.call_tool(
            name="UIAction",
            arguments={"actions": actions},
        )
        assert not result.isError, f"UIAction transport error: {result}"
        return get_mcp_text(result)


def _report_lines(text: str) -> list[str]:
    """Extract the numbered per-item report lines in input order."""
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and line.strip()[0].isdigit()
    ]
    return lines


@pytest.mark.usefixtures("require_xylem")
class TestUIActionMalformedBatches:
    """Malformed input must produce an explicit error, never a success claim."""

    @pytest.mark.failure_mode
    @pytest.mark.parametrize(
        ("actions", "label"),
        [
            ("this is not json", "unparseable string"),
            ('{"action": "set_map_view"}', "object instead of array"),
            ("[]", "empty array"),
        ],
    )
    async def test_malformed_input_reports_error_and_no_request(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        actions: str,
        label: str,
    ) -> None:
        """Bad shapes get 'Error:' plus 'No UI actions were requested'."""
        text = await _call_ui_action(
            xylem_mcp_url, auth_token, workspace_id, mcp_timeout_standard, actions
        )
        assert text.startswith("Error:"), (
            f"{label}: expected an explicit error, got: {text!r}"
        )
        assert "No UI actions were requested" in text, (
            f"{label}: the agent must learn nothing was requested: {text!r}"
        )
        # The old behavior claimed success on garbage — that exact phrasing
        # must never come back for malformed input.
        assert "Executed UI actions" not in text

    @pytest.mark.failure_mode
    async def test_non_object_items_are_rejected_per_item(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Non-dict array items are rejected individually, in input order."""
        text = await _call_ui_action(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            json.dumps(["a string", {"no_action_field": True}]),
        )
        assert "0 requested, 2 rejected" in text, text
        lines = _report_lines(text)
        assert len(lines) == 2, f"Expected 2 report lines: {text!r}"
        assert lines[0].startswith("1.") and "REJECTED" in lines[0]
        assert "not an action object" in lines[0]
        assert lines[1].startswith("2.") and "REJECTED" in lines[1]
        assert "missing or invalid 'action'" in lines[1]


@pytest.mark.usefixtures("require_xylem")
class TestUIActionDatasetValidation:
    """Dataset-bearing map actions are checked against workspace metadata."""

    async def test_spatial_dataset_action_is_requested(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        spatial_dataset_id: str,
    ) -> None:
        """A spatial dataset passes validation and is requested (not executed)."""
        text = await _call_ui_action(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            json.dumps([
                {"action": "set_active_dataset", "dataset_id": spatial_dataset_id}
            ]),
        )
        assert "1 requested, 0 rejected" in text, text
        lines = _report_lines(text)
        assert lines[0].startswith("1. set_active_dataset")
        assert "UI action requested" in lines[0]
        # Xylem cannot observe the browser — it must never claim execution.
        assert "Executed" not in text

    @pytest.mark.failure_mode
    async def test_non_spatial_dataset_action_is_rejected_with_reason(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        tabular_dataset_id: str,
    ) -> None:
        """A non-spatial dataset is rejected with a correctable reason."""
        text = await _call_ui_action(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            json.dumps([
                {"action": "set_active_dataset", "dataset_id": tabular_dataset_id}
            ]),
        )
        assert "0 requested, 1 rejected" in text, text
        lines = _report_lines(text)
        assert "REJECTED" in lines[0]
        assert "no spatial dimension" in lines[0], (
            f"Rejection must name the actual problem: {lines[0]!r}"
        )
        assert tabular_dataset_id in lines[0]

    @pytest.mark.failure_mode
    async def test_missing_dataset_action_is_rejected(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        unique_id: str,
    ) -> None:
        """An unknown dataset ID is rejected and points at discovery."""
        missing_id = f"does-not-exist-{unique_id}"
        text = await _call_ui_action(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            json.dumps([{"action": "filter_dataset", "dataset_id": missing_id}]),
        )
        assert "0 requested, 1 rejected" in text, text
        lines = _report_lines(text)
        assert "REJECTED" in lines[0]
        assert "not found in the workspace" in lines[0], lines[0]
        assert "ListWorkspaceDatasets" in lines[0], (
            f"Rejection should steer the agent to discovery: {lines[0]!r}"
        )

    @pytest.mark.failure_mode
    async def test_dataset_action_without_dataset_id_is_rejected(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """A dataset-bearing action missing dataset_id is rejected."""
        text = await _call_ui_action(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            json.dumps([{"action": "set_layer_style", "style": "heatmap"}]),
        )
        assert "0 requested, 1 rejected" in text, text
        lines = _report_lines(text)
        assert "REJECTED" in lines[0]
        assert "'dataset_id'" in lines[0], lines[0]


@pytest.mark.usefixtures("require_xylem")
class TestUIActionMixedBatches:
    """Mixed batches are best-effort with per-item results in input order."""

    async def test_mixed_batch_reports_each_item_in_input_order(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        spatial_dataset_id: str,
        tabular_dataset_id: str,
    ) -> None:
        """Valid, non-spatial, malformed, and non-dataset items coexist.

        The report must preserve input order (1..4) and classify each item
        independently — one bad item must not sink the batch.
        """
        batch = [
            {
                "action": "set_map_view",
                "longitude": -122.4,
                "latitude": 37.8,
                "zoom": 10,
            },
            {"action": "set_active_dataset", "dataset_id": tabular_dataset_id},
            {"not_an_action": True},
            {
                "action": "set_layer_style",
                "dataset_id": spatial_dataset_id,
                "style": "heatmap",
            },
        ]
        text = await _call_ui_action(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            json.dumps(batch),
        )
        assert "2 requested, 2 rejected" in text, text

        lines = _report_lines(text)
        assert len(lines) == 4, f"Expected 4 report lines in order: {text!r}"

        # 1: non-dataset action passes through unchanged.
        assert lines[0].startswith("1. set_map_view")
        assert "UI action requested" in lines[0]
        # 2: non-spatial dataset rejected with the spatial reason.
        assert lines[1].startswith("2. set_active_dataset")
        assert "REJECTED" in lines[1]
        assert "no spatial dimension" in lines[1]
        # 3: malformed item rejected for its missing action field.
        assert lines[2].startswith("3.")
        assert "REJECTED" in lines[2]
        assert "missing or invalid 'action'" in lines[2]
        # 4: spatial dataset style change accepted.
        assert lines[3].startswith("4. set_layer_style")
        assert "UI action requested" in lines[3]


@pytest.fixture
async def schema_spatial_dataset_id(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
    sample_geojson: dict,
) -> AsyncGenerator[str, None]:
    """A spatial dataset with a recorded column schema, so Xylem can check
    ``color_field`` / ``label_field`` against real columns."""
    dataset_id = f"test-uiaction-schema-{unique_id}"
    dimensions = {
        "spatial": {"extent": [-122.5, 37.7, -122.3, 37.9]},
        **_tabular({"id": 1, "name": "Test Point", "geometry": "POINT"}),
    }
    await _create_dataset(
        authenticated_client,
        xylem_url,
        workspace_id,
        dataset_id,
        sample_geojson,
        dimensions=dimensions,
    )
    yield dataset_id
    await authenticated_client.delete(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


@pytest.mark.usefixtures("require_xylem")
class TestUIActionLayerControls:
    """Layer appearance and the hide/remove/solo/clear actions, against real
    catalogue metadata."""

    async def _run(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        timeout: float,
        *actions: dict,
    ) -> str:
        return await _call_ui_action(
            xylem_mcp_url, auth_token, workspace_id, timeout, json.dumps(list(actions))
        )

    async def test_each_layer_action_is_accepted_for_a_spatial_dataset(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        spatial_dataset_id: str,
    ) -> None:
        ds = spatial_dataset_id
        text = await self._run(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            {"action": "set_layer_style", "dataset_id": ds, "color": "#e41a1c"},
            {"action": "set_layer_style", "dataset_id": ds, "opacity": 0.3, "width": 4},
            {"action": "set_layer_visibility", "dataset_id": ds, "visible": False},
            {"action": "hide_other_layers", "dataset_id": ds},
            {"action": "remove_layer", "dataset_id": ds},
            {"action": "clear_layers", "keep_dataset_id": ds},
            {"action": "clear_layers"},
        )
        assert "7 requested, 0 rejected" in text, text

    @pytest.mark.failure_mode
    async def test_layer_actions_on_missing_or_non_spatial_datasets_are_rejected(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        tabular_dataset_id: str,
        unique_id: str,
    ) -> None:
        missing = f"test-uiaction-missing-{unique_id}"
        text = await self._run(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            {"action": "hide_other_layers", "dataset_id": tabular_dataset_id},
            {"action": "remove_layer", "dataset_id": missing},
            {"action": "clear_layers", "keep_dataset_id": missing},
        )
        assert "0 requested, 3 rejected" in text, text
        lines = _report_lines(text)
        assert "no spatial dimension" in lines[0], lines[0]
        assert "was not found in the workspace" in lines[1], lines[1]
        assert "cannot be kept on the map" in lines[2], lines[2]

    @pytest.mark.failure_mode
    async def test_malformed_layer_actions_are_rejected(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        spatial_dataset_id: str,
    ) -> None:
        ds = spatial_dataset_id
        text = await self._run(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            {"action": "set_layer_visibility", "dataset_id": ds, "visible": "no"},
            {"action": "set_layer_style", "dataset_id": ds, "color": "chartreuse"},
            {"action": "set_layer_style", "dataset_id": ds, "width": 50},
        )
        assert "0 requested, 3 rejected" in text, text
        lines = _report_lines(text)
        assert "true or false" in lines[0], lines[0]
        assert "not a color the map can draw" in lines[1], lines[1]
        assert "width 50" in lines[2], lines[2]

    async def test_label_field_is_checked_against_the_recorded_schema(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        schema_spatial_dataset_id: str,
    ) -> None:
        ds = schema_spatial_dataset_id
        text = await self._run(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            {"action": "set_layer_style", "dataset_id": ds, "label_field": "name"},
            {"action": "set_layer_style", "dataset_id": ds, "label_field": "mmsi"},
        )
        assert "1 requested, 1 rejected" in text, text
        lines = _report_lines(text)
        assert "UI action requested" in lines[0], lines[0]
        assert "has no column 'mmsi', so it cannot be labelled by it" in lines[1]


class TestUIActionOpenDocument:
    """``open_document`` against real uploads and real persisted tables.

    The unit tests build the metadata by hand. These check that what Xylem
    actually hydrates for an upload (structure, mime type) and for a persisted
    table (its column list) is what the validation reads, and that a table which
    cannot place blocks is rejected with a reason instead of "accepted" and then
    outlining nothing in the browser.
    """

    async def _open(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        timeout: float,
        **action,
    ) -> str:
        return await _call_ui_action(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            timeout,
            json.dumps([{"action": "open_document", **action}]),
        )

    async def test_a_real_upload_is_accepted_as_a_document(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        uploaded_pdf_id: str,
    ) -> None:
        text = await self._open(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            document_id=uploaded_pdf_id,
            page=1,
        )

        assert "1 requested, 0 rejected" in text, text
        assert "open_document — UI action requested" in text
        assert "Executed" not in text

    async def test_a_persisted_table_with_the_block_columns_is_accepted(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        uploaded_pdf_id: str,
        extracted_text_table_id: str,
    ) -> None:
        text = await self._open(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            document_id=uploaded_pdf_id,
            dataset_id=extracted_text_table_id,
            block_ids=["b1", "b2"],
        )

        assert "1 requested, 0 rejected" in text, text

    @pytest.mark.failure_mode
    async def test_a_table_without_the_block_columns_is_rejected_with_its_columns_named(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        uploaded_pdf_id: str,
        summary_table_id: str,
    ) -> None:
        """A table that records its schema, with none of the block columns."""
        text = await self._open(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            document_id=uploaded_pdf_id,
            dataset_id=summary_table_id,
        )

        assert "0 requested, 1 rejected" in text, text
        assert "REJECTED" in text
        assert "has no block_id, page, bbox_left" in text
        assert "AnalyzeDocument" in text

    @pytest.mark.failure_mode
    async def test_a_table_registered_without_a_schema_is_refused_with_that_reason(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        uploaded_pdf_id: str,
        tabular_dataset_id: str,
    ) -> None:
        """``POST /datasets`` records no schema unless told to. Xylem cannot tell
        such a table holds blocks, so it refuses it, and says why rather than
        calling it "not a table"."""
        text = await self._open(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            document_id=uploaded_pdf_id,
            dataset_id=tabular_dataset_id,
        )

        assert "0 requested, 1 rejected" in text, text
        assert "no recorded column schema" in text
        assert "is not a table" not in text

    @pytest.mark.failure_mode
    async def test_a_spatial_layer_is_rejected(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        uploaded_pdf_id: str,
        spatial_dataset_id: str,
    ) -> None:
        text = await self._open(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            document_id=uploaded_pdf_id,
            dataset_id=spatial_dataset_id,
        )

        assert "0 requested, 1 rejected" in text, text
        assert "AnalyzeDocument" in text

    @pytest.mark.failure_mode
    async def test_the_upload_itself_is_not_a_table(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        uploaded_pdf_id: str,
    ) -> None:
        text = await self._open(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            document_id=uploaded_pdf_id,
            dataset_id=uploaded_pdf_id,
        )

        assert "0 requested, 1 rejected" in text, text
        assert "is not a table" in text

    @pytest.mark.failure_mode
    async def test_a_table_is_not_a_document(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
        extracted_text_table_id: str,
    ) -> None:
        text = await self._open(
            xylem_mcp_url,
            auth_token,
            workspace_id,
            mcp_timeout_standard,
            document_id=extracted_text_table_id,
        )

        assert "0 requested, 1 rejected" in text, text
        assert "not an uploaded file" in text
