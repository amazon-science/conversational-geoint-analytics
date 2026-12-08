"""Unit tests for the UIAction MCP tool validation (#529).

The UIAction tool must parse/validate the action array, look up
dataset-bearing map actions against authoritative workspace metadata,
reject missing/non-spatial objects with action/object-specific reasons,
report accepted and rejected items in input order, and never claim
"Executed" — the browser applies actions independently.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp import types

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import Dimensions, SpatialInfo, TabularInfo
from fangorn.heartwood.models.document import TEXT_EXTRACTION_TRANSFORMATION
from fangorn.xylem.api.mcp.server import create_mcp_app
from fangorn.xylem.domain.models import CitationLimits, WorkspaceObjectMeta
from fangorn.xylem.domain.services import ObjectCatalogueService


@pytest.fixture
def datastore() -> MagicMock:
    """Create a mock datastore with metadata lookup."""
    store = MagicMock(spec=ObjectCatalogueService)
    store.get_meta_hydrated = AsyncMock(return_value=None)
    return store


@pytest.fixture
def mcp_app(datastore: MagicMock):
    """Create an MCP app with the mock datastore."""
    gateway_service = MagicMock()
    warden_client = AsyncMock()
    return create_mcp_app(
        citation_limits=CitationLimits(),
        datastore=datastore,
        query_service=MagicMock(),
        metadata_store=MagicMock(),
        gateway_service=gateway_service,
        warden_client=warden_client,
        server_name="test-xylem",
    )


def make_meta(
    dataset_id: str,
    workspace_id: str = "ws-1",
    spatial: bool = True,
    title: str | None = None,
) -> WorkspaceObjectMeta:
    """Build a workspace object meta with or without spatial capability."""
    return WorkspaceObjectMeta(
        id=dataset_id,
        workspace_id=workspace_id,
        structure=DataStructure.STRUCTURED,
        source="test",
        title=title or dataset_id,
        location=f"s3://bucket/{dataset_id}.parquet",
        dimensions=Dimensions(spatial=SpatialInfo()) if spatial else None,
    )


def make_request_context(workspace_id: str = "ws-1") -> MagicMock:
    """Create a mock RequestContext for patching require_request_context."""
    ctx = MagicMock()
    ctx.workspace_id = workspace_id
    return ctx


def text_of(result: list[types.TextContent]) -> str:
    assert len(result) == 1
    assert isinstance(result[0], types.TextContent)
    return result[0].text


async def call_tool(mcp_app, actions: str) -> str:
    tool = mcp_app._tool_manager._tools["UIAction"]
    ctx = MagicMock()
    ctx.request_context = MagicMock()
    ctx.request_context.meta = {}
    return text_of(await tool.fn(ctx, actions))


class TestMalformedInput:
    """Malformed action arrays return explicit tool errors."""

    @pytest.mark.asyncio
    async def test_invalid_json_is_rejected(self, mcp_app):
        text = await call_tool(mcp_app, "not json at all")
        assert "Error" in text
        assert "No UI actions were requested" in text

    @pytest.mark.asyncio
    async def test_non_array_json_is_rejected(self, mcp_app):
        text = await call_tool(mcp_app, '{"action": "clear_selection"}')
        assert "Error" in text
        assert "array" in text
        assert "No UI actions were requested" in text

    @pytest.mark.asyncio
    async def test_empty_array_is_rejected(self, mcp_app):
        text = await call_tool(mcp_app, "[]")
        assert "Error" in text
        assert "empty" in text

    @pytest.mark.asyncio
    async def test_non_object_item_is_rejected_in_place(self, mcp_app):
        text = await call_tool(mcp_app, '["clear_selection"]')
        assert "1. REJECTED" in text
        assert "not an action object" in text

    @pytest.mark.asyncio
    async def test_missing_action_field_is_rejected(self, mcp_app):
        text = await call_tool(mcp_app, '[{"dataset_id": "ds-1"}]')
        assert "1. REJECTED" in text
        assert "'action'" in text


class TestDatasetMapActionValidation:
    """Dataset-bearing map actions are checked against workspace metadata."""

    @pytest.mark.asyncio
    async def test_spatial_dataset_is_accepted(self, mcp_app, datastore):
        datastore.get_meta_hydrated = AsyncMock(return_value=make_meta("ds-spatial"))
        actions = json.dumps([
            {"action": "set_active_dataset", "dataset_id": "ds-spatial"}
        ])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            text = await call_tool(mcp_app, actions)

        assert "1 requested, 0 rejected" in text
        assert "set_active_dataset — UI action requested" in text
        # Lookup uses the authenticated workspace only
        datastore.get_meta_hydrated.assert_awaited_once_with("ws-1", "ds-spatial")

    @pytest.mark.asyncio
    async def test_non_spatial_dataset_is_rejected_with_reason(
        self, mcp_app, datastore
    ):
        datastore.get_meta_hydrated = AsyncMock(
            return_value=make_meta("ds-table", spatial=False, title="Sales Table")
        )
        actions = json.dumps([
            {"action": "set_active_dataset", "dataset_id": "ds-table"}
        ])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            text = await call_tool(mcp_app, actions)

        assert "0 requested, 1 rejected" in text
        assert "REJECTED" in text
        assert "no spatial dimension" in text
        assert "ds-table" in text
        assert "Sales Table" in text

    @pytest.mark.asyncio
    async def test_spatial_blob_is_rejected_as_not_a_layer(self, mcp_app, datastore):
        """A harvested raster BLOB has a footprint extent but nothing to draw."""
        meta = make_meta("ds-tif", title="Scene B04").model_copy(
            update={"structure": DataStructure.BLOB, "mime_type": "image/tiff"}
        )
        assert meta.is_spatial  # the trap: footprint makes it look mappable
        datastore.get_meta_hydrated = AsyncMock(return_value=meta)
        actions = json.dumps([{"action": "set_active_dataset", "dataset_id": "ds-tif"}])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            text = await call_tool(mcp_app, actions)

        assert "0 requested, 1 rejected" in text
        assert "opaque binary file (image/tiff), not a map layer" in text
        assert "Scene B04" in text

    @pytest.mark.asyncio
    async def test_missing_dataset_is_rejected_with_reason(self, mcp_app, datastore):
        datastore.get_meta_hydrated = AsyncMock(return_value=None)
        actions = json.dumps([
            {"action": "set_layer_style", "dataset_id": "ds-gone", "style": "heatmap"}
        ])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            text = await call_tool(mcp_app, actions)

        assert "REJECTED" in text
        assert "not found" in text
        assert "ds-gone" in text
        assert "ListWorkspaceDatasets" in text

    @pytest.mark.asyncio
    async def test_missing_dataset_id_param_is_rejected(self, mcp_app):
        actions = json.dumps([{"action": "filter_dataset", "column": "x"}])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            text = await call_tool(mcp_app, actions)

        assert "REJECTED" in text
        assert "'dataset_id'" in text

    @pytest.mark.asyncio
    async def test_lookup_failure_is_rejected_not_crashed(self, mcp_app, datastore):
        datastore.get_meta_hydrated = AsyncMock(side_effect=RuntimeError("db down"))
        actions = json.dumps([{"action": "set_active_dataset", "dataset_id": "ds-1"}])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            text = await call_tool(mcp_app, actions)

        assert "REJECTED" in text
        assert "failed to verify" in text

    @pytest.mark.asyncio
    async def test_no_auth_context_errors_for_dataset_actions(self, mcp_app):
        from fangorn.heartwood.exceptions import AuthenticationRequiredError

        actions = json.dumps([{"action": "set_active_dataset", "dataset_id": "ds-1"}])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            side_effect=AuthenticationRequiredError("No context"),
        ):
            text = await call_tool(mcp_app, actions)

        assert "Error" in text
        assert "Authentication required" in text


def make_meta_with_columns(dataset_id: str, columns: list[str]) -> WorkspaceObjectMeta:
    """A spatial dataset whose column schema Xylem recorded."""
    meta = make_meta(dataset_id)
    meta.dimensions = Dimensions(
        spatial=SpatialInfo(),
        tabular=TabularInfo(columns=[{"name": c, "type": "VARCHAR"} for c in columns]),
    )
    return meta


class TestSetLayerStyle:
    """set_layer_style only accepts what the map draws (#1190, #1194).

    The map renders anything it does not recognise as plain points, so an
    accepted ``color_by`` or ``hex`` changed nothing while the agent told the
    user it had.
    """

    async def style(self, mcp_app, datastore, meta=None, **params) -> str:
        datastore.get_meta_hydrated = AsyncMock(return_value=meta or make_meta("ds-1"))
        actions = json.dumps([
            {"action": "set_layer_style", "dataset_id": "ds-1", **params}
        ])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            return await call_tool(mcp_app, actions)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "params",
        [
            {"style": "points"},
            {"style": "heatmap"},
            {"style": "heatmap", "weight_field": "hostility_d"},
            {"style": "boundaries"},
            {"style": "points", "color_field": "hostility_d"},
            {"style": "boundaries", "color_field": "cluster_id"},
        ],
    )
    async def test_rendered_styles_are_accepted(self, mcp_app, datastore, params):
        text = await self.style(mcp_app, datastore, **params)

        assert "1 requested, 0 rejected" in text
        assert "1. set_layer_style — UI action requested." in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("style", ["hex", "cluster", "choropleth", 3])
    async def test_a_style_the_map_does_not_draw_is_rejected(
        self, mcp_app, datastore, style
    ):
        text = await self.style(mcp_app, datastore, style=style)

        assert "0 requested, 1 rejected" in text
        assert "1. set_layer_style — REJECTED:" in text
        assert f"style {style!r} is not one the map renders" in text
        assert "Supported styles: 'points', 'heatmap', 'boundaries'." in text
        datastore.get_meta_hydrated.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_missing_style_is_rejected(self, mcp_app, datastore):
        text = await self.style(mcp_app, datastore)

        assert "0 requested, 1 rejected" in text
        assert "needs a 'style' or at least one of color, opacity" in text
        assert "'points', 'heatmap', 'boundaries'" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("style", ["points", "boundaries"])
    async def test_weight_field_on_a_style_that_ignores_it_is_rejected(
        self, mcp_app, datastore, style
    ):
        text = await self.style(
            mcp_app, datastore, style=style, weight_field="hostility_d"
        )

        assert "0 requested, 1 rejected" in text
        assert "'weight_field' only applies to the 'heatmap' style" in text
        assert f"the '{style}' style ignores it" in text

    @pytest.mark.asyncio
    async def test_a_blank_weight_field_is_rejected(self, mcp_app, datastore):
        text = await self.style(mcp_app, datastore, style="heatmap", weight_field="")

        assert "0 requested, 1 rejected" in text
        assert "'weight_field' must be the name of a numeric column" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("param", ["color_by", "colour"])
    async def test_an_unrecognised_coloring_parameter_names_color_field(
        self, mcp_app, datastore, param
    ):
        """The reported bug: "color the points by hostility_d", sent as color_by."""
        text = await self.style(
            mcp_app, datastore, style="points", **{param: "hostility_d"}
        )

        assert "0 requested, 1 rejected" in text
        assert f"unrecognised parameter(s) '{param}'" in text
        assert "color_field ('points', 'boundaries' only" in text

    @pytest.mark.asyncio
    async def test_color_field_on_the_heatmap_is_rejected(self, mcp_app, datastore):
        text = await self.style(
            mcp_app, datastore, style="heatmap", color_field="hostility_d"
        )

        assert "0 requested, 1 rejected" in text
        assert "'color_field' only applies to the 'points', 'boundaries'" in text
        assert "the 'heatmap' style ignores it" in text
        datastore.get_meta_hydrated.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", ["", 3])
    async def test_a_color_field_that_is_not_a_column_name_is_rejected(
        self, mcp_app, datastore, value
    ):
        text = await self.style(mcp_app, datastore, style="points", color_field=value)

        assert "0 requested, 1 rejected" in text
        assert "'color_field' must be the name of a column" in text

    @pytest.mark.asyncio
    async def test_color_field_must_be_a_recorded_column(self, mcp_app, datastore):
        meta = make_meta_with_columns("ds-1", ["mmsi", "hostility", "geometry"])

        text = await self.style(
            mcp_app, datastore, meta=meta, style="points", color_field="hostility_d"
        )

        assert "0 requested, 1 rejected" in text
        assert "has no column 'hostility_d'" in text
        assert "Its columns: mmsi, hostility, geometry." in text

    @pytest.mark.asyncio
    async def test_color_field_naming_a_recorded_column_is_accepted(
        self, mcp_app, datastore
    ):
        meta = make_meta_with_columns("ds-1", ["mmsi", "hostility_d"])

        text = await self.style(
            mcp_app, datastore, meta=meta, style="points", color_field="hostility_d"
        )

        assert "1 requested, 0 rejected" in text

    @pytest.mark.asyncio
    async def test_a_missing_dataset_id_is_still_reported_first(self, mcp_app):
        actions = json.dumps([{"action": "set_layer_style", "style": "hex"}])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            text = await call_tool(mcp_app, actions)

        assert "'dataset_id'" in text


class TestLayerAppearance:
    """set_layer_style patches a layer's color, opacity, width and label."""

    async def style(self, mcp_app, datastore, meta=None, **params) -> str:
        datastore.get_meta_hydrated = AsyncMock(return_value=meta or make_meta("ds-1"))
        actions = json.dumps([
            {"action": "set_layer_style", "dataset_id": "ds-1", **params}
        ])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            return await call_tool(mcp_app, actions)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "params",
        [
            {"color": "red", "width": 4},
            {"opacity": 0.2},
            {"color": "#e41a1c", "opacity": 1, "width": 6, "label_field": "mmsi"},
            {"style": "points", "color_field": "mmsi", "label_field": "mmsi"},
            {"color": "", "label_field": ""},
        ],
    )
    async def test_appearance_is_accepted(self, mcp_app, datastore, params):
        meta = make_meta_with_columns("ds-1", ["mmsi", "geometry"])
        text = await self.style(mcp_app, datastore, meta=meta, **params)

        assert "1 requested, 0 rejected" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("params", "fragment"),
        [
            ({"color": "chartreuse"}, "not a color the map can draw"),
            ({"opacity": 2}, "opacity 2 must be a number from 0"),
            ({"width": 50}, "width 50 must be a number of pixels from 1 to 20"),
            ({"color_field": "mmsi"}, "give 'style' with them"),
        ],
    )
    async def test_invalid_appearance_is_rejected_before_lookup(
        self, mcp_app, datastore, params, fragment
    ):
        text = await self.style(mcp_app, datastore, **params)

        assert "0 requested, 1 rejected" in text
        assert fragment in text
        datastore.get_meta_hydrated.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_label_field_must_be_a_recorded_column(self, mcp_app, datastore):
        meta = make_meta_with_columns("ds-1", ["mmsi", "geometry"])

        text = await self.style(mcp_app, datastore, meta=meta, label_field="name")

        assert "0 requested, 1 rejected" in text
        assert "has no column 'name', so it cannot be labelled by it" in text


class TestLayerActions:
    """Hide/show, remove, hide-others and clear layer actions."""

    async def run(self, mcp_app, datastore, *actions, lookup=None) -> str:
        datastore.get_meta_hydrated = AsyncMock(
            side_effect=lookup or (lambda _ws, ds_id: make_meta(ds_id))
        )
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            return await call_tool(mcp_app, json.dumps(list(actions)))

    @pytest.mark.asyncio
    async def test_well_formed_layer_actions_are_accepted(self, mcp_app, datastore):
        text = await self.run(
            mcp_app,
            datastore,
            {"action": "set_layer_visibility", "dataset_id": "a", "visible": False},
            {"action": "remove_layer", "dataset_id": "b"},
            {"action": "hide_other_layers", "dataset_id": "c"},
            {"action": "clear_layers", "keep_dataset_id": "c"},
        )

        assert "4 requested, 0 rejected" in text
        looked_up = [c.args[1] for c in datastore.get_meta_hydrated.await_args_list]
        assert looked_up == ["a", "b", "c", "c"]

    @pytest.mark.asyncio
    async def test_clear_layers_without_keep_needs_no_lookup(self, mcp_app, datastore):
        text = await self.run(mcp_app, datastore, {"action": "clear_layers"})

        assert "1 requested, 0 rejected" in text
        assert "1. clear_layers — UI action requested." in text
        datastore.get_meta_hydrated.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_visibility_needs_a_bool(self, mcp_app, datastore):
        text = await self.run(
            mcp_app,
            datastore,
            {"action": "set_layer_visibility", "dataset_id": "a", "visible": "no"},
        )

        assert "0 requested, 1 rejected" in text
        assert "'visible': true or false" in text
        datastore.get_meta_hydrated.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "action", ["set_layer_visibility", "remove_layer", "hide_other_layers"]
    )
    async def test_a_missing_dataset_id_is_rejected(self, mcp_app, datastore, action):
        item = {"action": action}
        if action == "set_layer_visibility":
            item["visible"] = True
        text = await self.run(mcp_app, datastore, item)

        assert "0 requested, 1 rejected" in text
        assert f"'{action}' requires a 'dataset_id'" in text

    @pytest.mark.asyncio
    async def test_unknown_keys_are_rejected(self, mcp_app, datastore):
        text = await self.run(
            mcp_app, datastore, {"action": "clear_layers", "except": "a"}
        )

        assert "0 requested, 1 rejected" in text
        assert "unrecognised parameter(s) 'except'" in text
        assert "accepts only 'keep_dataset_id'" in text

    @pytest.mark.asyncio
    async def test_an_unknown_kept_dataset_is_rejected(self, mcp_app, datastore):
        async def lookup(_ws, _ds_id):
            return None

        text = await self.run(
            mcp_app,
            datastore,
            {"action": "clear_layers", "keep_dataset_id": "gone"},
            lookup=lookup,
        )

        assert "0 requested, 1 rejected" in text
        assert "dataset 'gone' was not found in the workspace" in text
        assert "cannot be kept on the map" in text


class TestNonDatasetActions:
    """Non-dataset actions pass through unchanged, without metadata lookup."""

    @pytest.mark.asyncio
    async def test_non_dataset_actions_accepted_without_lookup(
        self, mcp_app, datastore
    ):
        actions = json.dumps([
            {"action": "set_map_view", "longitude": -122.4, "latitude": 37.8},
            {"action": "clear_selection"},
            {"action": "open_viewport", "viewport_type": "map"},
        ])
        text = await call_tool(mcp_app, actions)

        assert "3 requested, 0 rejected" in text
        datastore.get_meta_hydrated.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_result_never_claims_executed(self, mcp_app):
        actions = json.dumps([{"action": "clear_selection"}])
        text = await call_tool(mcp_app, actions)
        assert "Executed" not in text
        assert "UI action requested" in text


class TestMixedBatches:
    """Mixed batches are best-effort and report items in input order."""

    @pytest.mark.asyncio
    async def test_mixed_batch_reports_in_input_order(self, mcp_app, datastore):
        async def lookup(workspace_id, dataset_id):
            if dataset_id == "ds-spatial":
                return make_meta("ds-spatial")
            if dataset_id == "ds-table":
                return make_meta("ds-table", spatial=False)
            return None

        datastore.get_meta_hydrated = AsyncMock(side_effect=lookup)
        actions = json.dumps([
            {"action": "set_active_dataset", "dataset_id": "ds-table"},
            {"action": "set_map_view", "longitude": 1.0, "latitude": 2.0},
            {"action": "set_active_dataset", "dataset_id": "ds-spatial"},
            {"action": "set_layer_style", "dataset_id": "ds-missing"},
        ])
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            text = await call_tool(mcp_app, actions)

        assert "2 requested, 2 rejected" in text
        lines = text.splitlines()
        item_lines = [ln for ln in lines if ln[:2] in ("1.", "2.", "3.", "4.")]
        assert len(item_lines) == 4
        assert "REJECTED" in item_lines[0]  # non-spatial
        assert "UI action requested" in item_lines[1]  # set_map_view
        assert "UI action requested" in item_lines[2]  # spatial
        assert "REJECTED" in item_lines[3]  # missing


def make_blob(
    object_id: str, mime_type: str | None = "application/pdf", title: str | None = None
) -> WorkspaceObjectMeta:
    """Build an uploaded-file (BLOB) workspace object."""
    return WorkspaceObjectMeta(
        id=object_id,
        workspace_id="ws-1",
        structure=DataStructure.BLOB,
        source="user-upload",
        title=title or object_id,
        location=f"s3://bucket/{object_id}",
        mime_type=mime_type,
    )


_CHUNK_COLUMNS = (
    "block_id",
    "block_type",
    "document_id",
    "page",
    "text",
    "bbox_left",
    "bbox_top",
    "bbox_width",
    "bbox_height",
)


def make_chunk_table(
    dataset_id: str,
    columns: tuple[str, ...] = _CHUNK_COLUMNS,
    *,
    parents: list[str] | None = None,
    transformation: str | None = None,
    title: str | None = None,
) -> WorkspaceObjectMeta:
    """A tabular object with the given columns, as persist records them."""
    return WorkspaceObjectMeta(
        id=dataset_id,
        workspace_id="ws-1",
        structure=DataStructure.STRUCTURED,
        source="roots-text-documents",
        title=title or dataset_id,
        location=f"s3://bucket/{dataset_id}.parquet",
        dimensions=Dimensions(
            tabular=TabularInfo(
                columns=[{"name": c, "type": "VARCHAR"} for c in columns],
                identity_column="block_id" if "block_id" in columns else None,
            )
        ),
        parent_dataset_ids=parents or [],
        transformation=transformation,
    )


class TestOpenDocument:
    """``open_document`` shows a source file in the artifacts viewport.

    Xylem checks the document exists and is a PDF/PNG/JPEG BLOB, and that any
    extracted-text table named exists. It never receives geometry: the browser
    reads each block's page and bounding box from the table's rows.
    """

    @staticmethod
    def metas(**by_id):
        async def lookup(_ws, object_id):
            return by_id.get(object_id)

        return AsyncMock(side_effect=lookup)

    async def run(self, mcp_app, datastore, action: dict, **metas) -> str:
        datastore.get_meta_hydrated = self.metas(**metas)
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            return await call_tool(mcp_app, json.dumps([action]))

    @pytest.mark.asyncio
    async def test_pdf_with_table_and_blocks_is_accepted(self, mcp_app, datastore):
        text = await self.run(
            mcp_app,
            datastore,
            {
                "action": "open_document",
                "document_id": "doc",
                "page": 3,
                "dataset_id": "chunks",
                "block_ids": ["b1", "b2"],
            },
            doc=make_blob("doc"),
            chunks=make_chunk_table("chunks"),
        )

        assert "1 requested, 0 rejected" in text
        assert "open_document — UI action requested" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mime", ["application/pdf", "image/png", "image/jpeg"])
    async def test_viewable_types_are_accepted(self, mcp_app, datastore, mime):
        text = await self.run(
            mcp_app,
            datastore,
            {"action": "open_document", "document_id": "doc"},
            doc=make_blob("doc", mime),
        )

        assert "1 requested, 0 rejected" in text

    @pytest.mark.asyncio
    async def test_document_id_is_required(self, mcp_app, datastore):
        text = await self.run(mcp_app, datastore, {"action": "open_document"})

        assert "0 requested, 1 rejected" in text
        assert "requires a 'document_id'" in text

    @pytest.mark.asyncio
    async def test_missing_document_is_rejected(self, mcp_app, datastore):
        text = await self.run(
            mcp_app, datastore, {"action": "open_document", "document_id": "gone"}
        )

        assert "REJECTED" in text
        assert "not found" in text
        assert "ListWorkspaceDatasets" in text

    @pytest.mark.asyncio
    async def test_extracted_text_table_is_not_a_document(self, mcp_app, datastore):
        text = await self.run(
            mcp_app,
            datastore,
            {"action": "open_document", "document_id": "chunks"},
            chunks=make_meta("chunks", spatial=False, title="Q3 text"),
        )

        assert "REJECTED" in text
        assert "not an uploaded file" in text
        assert "Q3 text" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mime", ["image/tiff", "text/csv", None])
    async def test_unviewable_types_are_rejected(self, mcp_app, datastore, mime):
        text = await self.run(
            mcp_app,
            datastore,
            {"action": "open_document", "document_id": "doc"},
            doc=make_blob("doc", mime),
        )

        assert "REJECTED" in text
        assert "cannot render" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("page", [0, -1, "3", 1.5, True])
    async def test_bad_page_is_rejected(self, mcp_app, datastore, page):
        text = await self.run(
            mcp_app,
            datastore,
            {"action": "open_document", "document_id": "doc", "page": page},
            doc=make_blob("doc"),
        )

        assert "REJECTED" in text
        assert "positive integer" in text

    @pytest.mark.asyncio
    async def test_block_ids_need_a_table(self, mcp_app, datastore):
        text = await self.run(
            mcp_app,
            datastore,
            {"action": "open_document", "document_id": "doc", "block_ids": ["b1"]},
            doc=make_blob("doc"),
        )

        assert "REJECTED" in text
        assert "needs 'dataset_id'" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("block_ids", ["b1", [1], [""], {"a": 1}])
    async def test_block_ids_must_be_strings(self, mcp_app, datastore, block_ids):
        text = await self.run(
            mcp_app,
            datastore,
            {
                "action": "open_document",
                "document_id": "doc",
                "dataset_id": "chunks",
                "block_ids": block_ids,
            },
            doc=make_blob("doc"),
            chunks=make_meta("chunks", spatial=False),
        )

        assert "REJECTED" in text
        assert "list of block_id strings" in text

    @pytest.mark.asyncio
    async def test_unknown_table_is_rejected(self, mcp_app, datastore):
        text = await self.run(
            mcp_app,
            datastore,
            {"action": "open_document", "document_id": "doc", "dataset_id": "nope"},
            doc=make_blob("doc"),
        )

        assert "REJECTED" in text
        assert "'nope' was not found" in text

    @pytest.mark.asyncio
    async def test_lookup_failure_is_reported_not_raised(self, mcp_app, datastore):
        datastore.get_meta_hydrated = AsyncMock(side_effect=RuntimeError("db down"))
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            text = await call_tool(
                mcp_app,
                json.dumps([{"action": "open_document", "document_id": "doc"}]),
            )

        assert "REJECTED" in text
        assert "db down" in text

    @pytest.mark.asyncio
    async def test_lookup_uses_the_callers_workspace(self, mcp_app, datastore):
        await self.run(
            mcp_app,
            datastore,
            {"action": "open_document", "document_id": "doc"},
            doc=make_blob("doc"),
        )

        datastore.get_meta_hydrated.assert_awaited_once_with("ws-1", "doc")


class TestOpenDocumentTable:
    """The table named for ``open_document`` must be able to place blocks.

    Existence alone let a spatial layer, a summary table or another document's
    extraction through as "accepted", after which the browser outlined nothing and
    the agent had no rejection to correct from. The columns come with the
    hydrated metadata, so the check costs no extra query.
    """

    async def run(self, mcp_app, datastore, **metas):
        datastore.get_meta_hydrated = TestOpenDocument.metas(**metas)
        action = {
            "action": "open_document",
            "document_id": "doc",
            "dataset_id": "t",
            "block_ids": ["b1"],
        }
        with patch(
            "fangorn.xylem.api.mcp.server.require_request_context",
            return_value=make_request_context(),
        ):
            return await call_tool(mcp_app, json.dumps([action]))

    @pytest.mark.asyncio
    async def test_an_extraction_is_accepted(self, mcp_app, datastore):
        text = await self.run(
            mcp_app,
            datastore,
            doc=make_blob("doc"),
            t=make_chunk_table(
                "t",
                parents=["doc"],
                transformation=TEXT_EXTRACTION_TRANSFORMATION,
            ),
        )

        assert "1 requested, 0 rejected" in text

    @pytest.mark.asyncio
    async def test_a_query_that_kept_the_geometry_is_accepted_without_document_id(
        self, mcp_app, datastore
    ):
        columns = tuple(c for c in _CHUNK_COLUMNS if c != "document_id")
        text = await self.run(
            mcp_app, datastore, doc=make_blob("doc"), t=make_chunk_table("t", columns)
        )

        assert "1 requested, 0 rejected" in text

    @pytest.mark.asyncio
    async def test_the_check_costs_no_extra_lookup(self, mcp_app, datastore):
        await self.run(
            mcp_app, datastore, doc=make_blob("doc"), t=make_chunk_table("t")
        )

        # One for the document, one for the table: the columns ride along.
        assert datastore.get_meta_hydrated.await_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "missing",
        ["block_id", "page", "bbox_left", "bbox_top", "bbox_width", "bbox_height"],
    )
    async def test_a_table_missing_any_needed_column_is_rejected(
        self, mcp_app, datastore, missing
    ):
        columns = tuple(c for c in _CHUNK_COLUMNS if c != missing)
        text = await self.run(
            mcp_app,
            datastore,
            doc=make_blob("doc"),
            t=make_chunk_table("t", columns, title="Sales summary"),
        )

        assert "0 requested, 1 rejected" in text
        assert f"has no {missing} column" in text
        assert "Sales summary" in text
        # The reason says what to pass instead, so the agent can correct itself.
        assert "AnalyzeDocument" in text
        assert "not a summary" in text

    @pytest.mark.asyncio
    async def test_every_missing_column_is_named(self, mcp_app, datastore):
        text = await self.run(
            mcp_app,
            datastore,
            doc=make_blob("doc"),
            t=make_chunk_table("t", ("name", "total")),
        )

        for column in ("block_id", "page", "bbox_left", "bbox_height"):
            assert column in text

    @pytest.mark.asyncio
    async def test_a_spatial_layer_with_a_recorded_schema_is_rejected_by_column(
        self, mcp_app, datastore
    ):
        """A connector-persisted layer records its columns; none are block columns."""
        layer = make_chunk_table(
            "t", ("objectid", "name", "geometry_wkt"), title="Vessel positions"
        )
        text = await self.run(mcp_app, datastore, doc=make_blob("doc"), t=layer)

        assert "0 requested, 1 rejected" in text
        assert "has no block_id, page, bbox_left" in text
        assert "Vessel positions" in text

    @pytest.mark.asyncio
    async def test_a_table_with_no_recorded_schema_is_refused_not_guessed(
        self, mcp_app, datastore
    ):
        """Registered without a column schema, it cannot be checked. Say that,
        instead of calling a structured table "not a table"."""
        text = await self.run(
            mcp_app,
            datastore,
            doc=make_blob("doc"),
            t=make_meta("t", spatial=True, title="Vessel positions"),
        )

        assert "0 requested, 1 rejected" in text
        assert "no recorded column schema" in text
        assert "is not a table" not in text
        assert "Vessel positions" in text
        assert "AnalyzeDocument" in text

    @pytest.mark.asyncio
    async def test_a_non_table_object_is_rejected(self, mcp_app, datastore):
        text = await self.run(
            mcp_app, datastore, doc=make_blob("doc"), t=make_blob("t")
        )

        assert "0 requested, 1 rejected" in text
        assert "is not a table" in text

    @pytest.mark.asyncio
    async def test_another_documents_extraction_is_rejected(self, mcp_app, datastore):
        text = await self.run(
            mcp_app,
            datastore,
            doc=make_blob("doc"),
            t=make_chunk_table(
                "t",
                parents=["some-other-doc"],
                transformation=TEXT_EXTRACTION_TRANSFORMATION,
            ),
        )

        assert "0 requested, 1 rejected" in text
        assert "extraction of a different document" in text
        assert "'doc'" in text

    @pytest.mark.asyncio
    async def test_an_extraction_with_no_recorded_parent_is_not_second_guessed(
        self, mcp_app, datastore
    ):
        """Unknown is not wrong: only a recorded, different parent is rejected."""
        text = await self.run(
            mcp_app,
            datastore,
            doc=make_blob("doc"),
            t=make_chunk_table("t", transformation=TEXT_EXTRACTION_TRANSFORMATION),
        )

        assert "1 requested, 0 rejected" in text

    @pytest.mark.asyncio
    async def test_a_derived_table_is_not_checked_for_its_parent(
        self, mcp_app, datastore
    ):
        """A query's parent is the extraction, not the document, so only an
        extraction itself is held to naming this document."""
        text = await self.run(
            mcp_app,
            datastore,
            doc=make_blob("doc"),
            t=make_chunk_table("t", parents=["the-extraction"]),
        )

        assert "1 requested, 0 rejected" in text


class TestToolDescription:
    """The model reads the UIAction description before it calls the tool.

    It has to say which table ``open_document`` wants, or the agent picks one and
    learns it was wrong only from a rejection.
    """

    def description(self, mcp_app) -> str:
        return mcp_app._tool_manager._tools["UIAction"].description

    def test_it_says_which_table_open_document_needs(self, mcp_app):
        text = self.description(mcp_app)

        for column in ("block_id", "page", "bbox_"):
            assert column in text
        assert "AnalyzeDocument" in text
        assert "another document's extraction" in text

    def test_it_says_the_agent_never_supplies_coordinates(self, mcp_app):
        text = " ".join(self.description(mcp_app).split())

        assert "block_id values from a query you ran, never coordinates" in text

    def test_it_says_what_is_validated_for_the_document_and_the_table(self, mcp_app):
        text = " ".join(self.description(mcp_app).split())

        assert "viewable PDF/PNG/JPEG" in text
        assert "must carry block_id, page and the bbox_* columns" in text

    def test_it_lists_only_the_styles_the_map_renders(self, mcp_app):
        text = " ".join(self.description(mcp_app).split())

        assert 'styles: "points", "heatmap", "boundaries"' in text
        assert '"hex"' not in text
        assert '"cluster"' not in text

    def test_it_documents_color_field(self, mcp_app):
        text = " ".join(self.description(mcp_app).split())

        assert "{dataset_id, style?, weight_field?, color_field?, color?," in text
        assert 'applies to "points" and "boundaries" only' in text
        assert "the map shows a legend" in text

    def test_it_documents_layer_appearance_and_layer_actions(self, mcp_app):
        text = " ".join(self.description(mcp_app).split())

        assert "opacity?, width?, label_field?}" in text
        assert "style may be omitted to just recolor, dim or relabel" in text
        for action in (
            "set_layer_visibility: Hide or re-show a layer",
            "remove_layer:",
            "hide_other_layers:",
            "clear_layers:",
        ):
            assert action in text
