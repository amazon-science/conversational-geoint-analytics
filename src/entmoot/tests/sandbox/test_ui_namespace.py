"""Tests for SDK UI actions over exact workspace handles."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.entmoot.infrastructure.sandbox.sdk.ui import (
    UIActionRejected,
    UINamespace,
    _accepted_action_indexes,
    _dataset_extent,
    _extract_dataset_id,
    _validate_bbox,
    _warn_if_bbox_outside_extent,
)
from fangorn.heartwood.mcp import layer_style_rejection

# The shared report builders live in heartwood. The CI dev image bakes a `src/`
# snapshot and re-syncs the venv from it, so a heartwood module added in this
# same change can be absent at import time — skip the contract tests there
# rather than erroring collection for the whole file.
accepted_action_line = pytest.importorskip(
    "fangorn.heartwood.mcp.ui_action_report"
).accepted_action_line
rejected_action_line = pytest.importorskip(
    "fangorn.heartwood.mcp.ui_action_report"
).rejected_action_line


class _Handle:
    def __init__(self, dataset_id: str) -> None:
        self.id = dataset_id


class _Spatial:
    def __init__(self, extent: list[float] | None) -> None:
        self.extent = extent


class _Dimensions:
    def __init__(self, spatial: _Spatial | None) -> None:
        self.spatial = spatial


class _SpatialHandle:
    """A handle carrying dimensions.spatial.extent, like a WorkspaceObject."""

    def __init__(self, dataset_id: str, extent: list[float] | None) -> None:
        self.id = dataset_id
        self.dimensions = _Dimensions(_Spatial(extent))


def _report(*lines: str) -> dict[str, str]:
    return {
        "text": ("UI action request processed: report follows.\n" + "\n".join(lines))
    }


def _namespace(result: dict[str, str]) -> tuple[UINamespace, MagicMock]:
    invoker = MagicMock(spec=SDKToolInvoker)
    invoker.invoke.return_value = result
    return UINamespace(invoker), invoker


class TestShow:
    def test_uses_exact_handle_id_and_emits_only_accepted_actions(self):
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — UI action requested.",
                "2. fit_to_data — UI action requested.",
            )
        )
        handle = _Handle("tooluse_exact-workspace-id")

        namespace.show(handle)

        tool_name, arguments = invoker.invoke.call_args.args
        assert tool_name == "xylem-workspace_UIAction"
        sent = json.loads(arguments["actions"])
        assert sent == [
            {
                "action": "set_active_dataset",
                "dataset_id": "tooluse_exact-workspace-id",
            },
            {"action": "fit_to_data"},
        ]
        assert invoker.emit_ui_action.call_args_list[0].args == (
            "set_active_dataset",
            {"dataset_id": "tooluse_exact-workspace-id"},
        )
        assert invoker.emit_ui_action.call_args_list[1].args == ("fit_to_data", {})

    def test_rejected_dataset_action_does_not_emit(self):
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — REJECTED: dataset was not found.",
            )
        )

        with pytest.raises(UIActionRejected):
            namespace.show(_Handle("invented-id"), fit=False)

        invoker.emit_ui_action.assert_not_called()

    def test_total_rejection_raises_with_the_server_reason(self):
        """A call that changed nothing must not read as success.

        Returning the report let the model narrate "the map now shows X" after
        Xylem rejected everything — the user saw an unchanged workspace while
        the agent claimed otherwise. The raise carries Xylem's reason so the
        model can correct course instead of guessing.
        """
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — REJECTED: dataset 'ds-1' has no "
                "spatial dimension, so it cannot be shown as the active map "
                "dataset.",
            )
        )

        with pytest.raises(UIActionRejected) as excinfo:
            namespace.show(_Handle("ds-1"), fit=False)

        message = str(excinfo.value)
        assert "no spatial dimension" in message
        # The model must be told explicitly not to claim success.
        assert "Do not tell the user the workspace changed" in message
        invoker.emit_ui_action.assert_not_called()

    def test_partial_success_returns_without_raising(self):
        """A partial success still returns — some effect did reach the browser.

        Raising here would discard the accepted effect's report and misdescribe
        a real (if incomplete) change as a total failure.
        """
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — REJECTED: dataset was not found.",
                "2. fit_to_data — UI action requested.",
            )
        )

        result = namespace.request([
            {"action": "set_active_dataset", "dataset": _Handle("bad-id")},
            {"action": "fit_to_data"},
        ])

        assert result is not None
        invoker.emit_ui_action.assert_called_once_with("fit_to_data", {})

    def test_unparseable_report_raises_rather_than_claiming_success(self):
        """An unrecognized report means nothing was confirmed applied.

        The accepted-index parser is strict by design, so a malformed report
        yields zero confirmations. That has to surface as a failure: silently
        returning would emit no effect while reading as success.
        """
        namespace, invoker = _namespace({"text": "something entirely unexpected"})

        with pytest.raises(UIActionRejected):
            namespace.show(_Handle("ds-1"), fit=False)

        invoker.emit_ui_action.assert_not_called()

    def test_mixed_result_emits_only_confirmed_positions(self):
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — REJECTED: dataset was not found.",
                "2. fit_to_data — UI action requested.",
                "3. open_viewport — REJECTED: invalid viewport.",
            )
        )

        # One acceptance is enough to return (see partial-success test above).
        namespace.request([
            {"action": "set_active_dataset", "dataset": _Handle("bad-id")},
            {"action": "fit_to_data"},
            {"action": "open_viewport", "viewport_type": "invalid"},
        ])

        invoker.emit_ui_action.assert_called_once_with("fit_to_data", {})

    def test_generic_dataset_action_rejects_hand_written_id(self):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match="not a hand-written `dataset_id`"):
            namespace.request({
                "action": "set_active_dataset",
                "dataset_id": "model-invented-id",
            })

        invoker.invoke.assert_not_called()


class TestAcceptanceParsing:
    """The report parse is the sole authorization for a browser effect.

    ``_accepted_action_indexes`` binds acceptance to BOTH the numbered position
    and the action name, and the line format is a cross-service contract with
    Xylem. Both invariants are load-bearing and neither fails loudly, so they
    are pinned directly here.
    """

    def test_name_index_mismatch_is_not_an_acceptance(self):
        """A report line naming a DIFFERENT action must not authorize an effect.

        Guards the position/name binding: if acceptance were keyed on the index
        alone, a malformed or unexpected report could emit an effect for an
        action Xylem never confirmed — the hallucination class this hardens
        against. Position 1 was requested as set_active_dataset; the report
        confirms open_viewport there instead.
        """
        namespace, invoker = _namespace(
            _report("1. open_viewport — UI action requested.")
        )

        with pytest.raises(UIActionRejected):
            namespace.show(_Handle("ds-1"), fit=False)

        invoker.emit_ui_action.assert_not_called()

    def test_mismatch_within_a_batch_emits_only_the_matching_action(self):
        """Same binding, exercised through the generic request() path."""
        namespace, invoker = _namespace(
            _report(
                # Position 1 confirms a name we did not request there.
                "1. open_viewport — UI action requested.",
                "2. fit_to_data — UI action requested.",
            )
        )

        namespace.request([
            {"action": "set_active_dataset", "dataset": _Handle("ds-1")},
            {"action": "fit_to_data"},
        ])

        invoker.emit_ui_action.assert_called_once_with("fit_to_data", {})

    def test_parses_the_line_format_xylem_actually_produces(self):
        """Pins the SDK↔Xylem wire contract to the shared builder.

        Both sides go through ``fangorn.heartwood.mcp.ui_action_report``, so this feeds
        the PRODUCER's output into the CONSUMER's parser instead of a
        hand-written copy of the string. If the format ever changes in a way
        the pattern can't read, this fails — rather than every action silently
        parsing as rejected (no UI effect, latch never set, auto-surface net
        firing spuriously).
        """
        actions = [{"action": "set_active_dataset", "dataset_id": "ds-1"}]
        report = "\n".join([
            "UI action request processed: 1 requested, 0 rejected.",
            accepted_action_line(1, "set_active_dataset"),
        ])

        assert _accepted_action_indexes(report, actions) == {0}

    def test_a_rejected_line_never_parses_as_accepted(self):
        """The rejected format must not satisfy the acceptance pattern."""
        actions = [{"action": "set_active_dataset", "dataset_id": "ds-1"}]
        report = rejected_action_line(1, "set_active_dataset", "not found.")

        assert _accepted_action_indexes(report, actions) == set()


class TestFitBounds:
    def test_fit_bounds_emits_the_explicit_extent(self):
        namespace, invoker = _namespace(
            _report("1. fit_to_bounds — UI action requested.")
        )

        namespace.fit_bounds([-10, -5, 10, 5])

        _tool_name, arguments = invoker.invoke.call_args.args
        sent = json.loads(arguments["actions"])
        assert sent == [{"action": "fit_to_bounds", "bbox": [-10.0, -5.0, 10.0, 5.0]}]
        invoker.emit_ui_action.assert_called_once_with(
            "fit_to_bounds", {"bbox": [-10.0, -5.0, 10.0, 5.0]}
        )

    def test_show_with_bbox_supersedes_the_layer_fit(self):
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — UI action requested.",
                "2. fit_to_bounds — UI action requested.",
            )
        )

        namespace.show(_Handle("ds-1"), bbox=[1, 2, 3, 4])

        _tool_name, arguments = invoker.invoke.call_args.args
        sent = json.loads(arguments["actions"])
        # fit_to_bounds replaces the default fit_to_data.
        assert sent == [
            {"action": "set_active_dataset", "dataset_id": "ds-1"},
            {"action": "fit_to_bounds", "bbox": [1.0, 2.0, 3.0, 4.0]},
        ]
        assert not any(a["action"] == "fit_to_data" for a in sent)

    def test_invalid_bbox_raises_before_any_invoke(self):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match="exactly four values"):
            namespace.fit_bounds([1, 2, 3])

        invoker.invoke.assert_not_called()


class TestValidateBbox:
    def test_accepts_and_floats_a_well_formed_box(self):
        assert _validate_bbox([-1, -2, 3, 4]) == [-1.0, -2.0, 3.0, 4.0]

    def test_accepts_a_degenerate_box_with_equal_min_and_max(self):
        assert _validate_bbox([5, 5, 5, 5]) == [5.0, 5.0, 5.0, 5.0]

    @pytest.mark.parametrize(
        "bad",
        [
            [1, 2, 3],  # too few
            [1, 2, 3, 4, 5],  # too many
            [3, 0, 1, 5],  # min_lon > max_lon
            [0, 9, 5, 1],  # min_lat > max_lat
            ["a", "b", "c", "d"],  # non-numeric
            [-181, 0, 10, 5],  # min_lon out of range
            [0, 0, 181, 5],  # max_lon out of range
            [0, -91, 10, 5],  # min_lat out of range
            [0, 0, 10, 91],  # max_lat out of range
            [40, 100, 41, 110],
        ],
    )
    def test_rejects_malformed_boxes(self, bad):
        with pytest.raises(ValueError):
            _validate_bbox(bad)


class TestDatasetExtent:
    def test_reads_a_well_formed_spatial_extent(self):
        handle = _SpatialHandle("ds-1", [-10, -5, 10, 5])
        assert _dataset_extent(handle) == [-10.0, -5.0, 10.0, 5.0]

    @pytest.mark.parametrize(
        "handle",
        [
            _Handle("ds-1"),  # no dimensions attr at all
            _SpatialHandle("ds-1", None),  # spatial present, extent None
            _SpatialHandle("ds-1", [1, 2, 3]),  # malformed extent (3 values)
            "typed-id",  # not a handle
            None,
        ],
    )
    def test_returns_none_when_extent_absent_or_malformed(self, handle):
        assert _dataset_extent(handle) is None

    def test_reads_extent_from_a_dict_shaped_handle(self):
        handle = {"id": "ds-1", "dimensions": {"spatial": {"extent": [0, 0, 1, 1]}}}
        assert _dataset_extent(handle) == [0.0, 0.0, 1.0, 1.0]


class TestBboxExtentGuard:
    def test_warns_when_bbox_falls_outside_data_extent(self):
        handle = _SpatialHandle("ds-1", [-10, -5, 10, 50])
        with patch("fangorn.entmoot.infrastructure.sandbox.sdk.ui.logger") as log:
            _warn_if_bbox_outside_extent([-10.0, -5.0, 10.0, 60.0], handle)
        assert log.warning.called

    def test_silent_when_bbox_within_data_extent(self):
        handle = _SpatialHandle("ds-1", [-10, -5, 10, 50])
        with patch("fangorn.entmoot.infrastructure.sandbox.sdk.ui.logger") as log:
            _warn_if_bbox_outside_extent([-5.0, 0.0, 5.0, 20.0], handle)
        assert not log.warning.called

    def test_silent_when_extent_absent(self):
        with patch("fangorn.entmoot.infrastructure.sandbox.sdk.ui.logger") as log:
            _warn_if_bbox_outside_extent([0.0, 0.0, 1.0, 1.0], _Handle("ds-1"))
        assert not log.warning.called

    def test_show_with_outside_bbox_still_emits_the_action(self):
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — UI action requested.",
                "2. fit_to_bounds — UI action requested.",
            )
        )
        handle = _SpatialHandle("ds-1", [-10, -5, 10, 50])

        with patch("fangorn.entmoot.infrastructure.sandbox.sdk.ui.logger") as log:
            namespace.show(handle, bbox=[-10, -5, 10, 60])

        _tool_name, arguments = invoker.invoke.call_args.args
        sent = json.loads(arguments["actions"])
        assert {"action": "fit_to_bounds", "bbox": [-10.0, -5.0, 10.0, 60.0]} in sent
        assert log.warning.called

    def test_fit_bounds_accepts_optional_dataset_and_warns(self):
        namespace, invoker = _namespace(
            _report("1. fit_to_bounds — UI action requested.")
        )
        handle = _SpatialHandle("ds-1", [-10, -5, 10, 50])

        with patch("fangorn.entmoot.infrastructure.sandbox.sdk.ui.logger") as log:
            namespace.fit_bounds([-10, -5, 10, 60], dataset=handle)

        _tool_name, arguments = invoker.invoke.call_args.args
        sent = json.loads(arguments["actions"])
        assert sent == [{"action": "fit_to_bounds", "bbox": [-10.0, -5.0, 10.0, 60.0]}]
        assert log.warning.called

    def test_fit_bounds_without_dataset_does_not_warn(self):
        namespace, _invoker = _namespace(
            _report("1. fit_to_bounds — UI action requested.")
        )
        with patch("fangorn.entmoot.infrastructure.sandbox.sdk.ui.logger") as log:
            namespace.fit_bounds([-10, -5, 10, 60])
        assert not log.warning.called


class TestDatasetIdExtraction:
    def test_reference_dict_is_supported(self):
        assert _extract_dataset_id({"id": "dataset-1"}) == "dataset-1"

    @pytest.mark.parametrize("bad", [None, {}, {"id": ""}, object(), "typed-id"])
    def test_missing_id_is_rejected_with_handle_guidance(self, bad):
        with pytest.raises(ValueError, match="WorkspaceObject handle"):
            _extract_dataset_id(bad)


class TestStyle:
    """``ui.style`` / ``ui.show(style=...)`` fail fast on a style the map can't draw.

    The reason is Xylem's own (#1190), so the model reads one message whichever
    path it took.
    """

    @pytest.mark.parametrize(
        ("style", "weight_field"),
        [
            ("points", None),
            ("heatmap", None),
            ("heatmap", "hostility_d"),
            ("boundaries", None),
        ],
    )
    def test_rendered_styles_are_sent(self, style, weight_field):
        namespace, invoker = _namespace(
            _report("1. set_layer_style — UI action requested.")
        )

        namespace.style(_Handle("ds-1"), style, weight_field=weight_field)

        _tool_name, arguments = invoker.invoke.call_args.args
        expected = {"action": "set_layer_style", "dataset_id": "ds-1", "style": style}
        if weight_field is not None:
            expected["weight_field"] = weight_field
        assert json.loads(arguments["actions"]) == [expected]

    @pytest.mark.parametrize("style", ["hex", "cluster"])
    def test_an_unrendered_style_raises_with_xylems_reason(self, style):
        namespace, invoker = _namespace(_report())
        expected = layer_style_rejection({"style": style})

        with pytest.raises(ValueError) as raised:
            namespace.style(_Handle("ds-1"), style)

        assert str(raised.value) == expected
        assert "Supported styles: 'points', 'heatmap', 'boundaries'." in expected
        invoker.invoke.assert_not_called()

    def test_weight_field_on_points_raises(self):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match="only applies to the 'heatmap' style"):
            namespace.style(_Handle("ds-1"), "points", weight_field="hostility_d")

        invoker.invoke.assert_not_called()

    def test_show_with_an_unrendered_style_raises_before_any_invoke(self):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match="'hex' is not one the map renders"):
            namespace.show(_Handle("ds-1"), style="hex")

        invoker.invoke.assert_not_called()

    def test_show_with_weight_field_but_no_style_raises(self):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match='needs `style="heatmap"`'):
            namespace.show(_Handle("ds-1"), weight_field="hostility_d")

        invoker.invoke.assert_not_called()

    def test_show_sends_a_heatmap_with_its_weight(self):
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — UI action requested.",
                "2. set_layer_style — UI action requested.",
            )
        )

        namespace.show(
            _Handle("ds-1"), fit=False, style="heatmap", weight_field="hostility_d"
        )

        _tool_name, arguments = invoker.invoke.call_args.args
        assert json.loads(arguments["actions"])[1] == {
            "action": "set_layer_style",
            "dataset_id": "ds-1",
            "style": "heatmap",
            "weight_field": "hostility_d",
        }

    @pytest.mark.parametrize("style", ["points", "boundaries"])
    def test_color_field_is_sent_for_the_styles_that_read_it(self, style):
        namespace, invoker = _namespace(
            _report("1. set_layer_style — UI action requested.")
        )

        namespace.style(_Handle("ds-1"), style, color_field="cluster_id")

        _tool_name, arguments = invoker.invoke.call_args.args
        assert json.loads(arguments["actions"]) == [
            {
                "action": "set_layer_style",
                "dataset_id": "ds-1",
                "style": style,
                "color_field": "cluster_id",
            }
        ]

    def test_color_field_on_the_heatmap_raises_with_xylems_reason(self):
        namespace, invoker = _namespace(_report())
        expected = layer_style_rejection({"style": "heatmap", "color_field": "c"})

        with pytest.raises(ValueError) as raised:
            namespace.style(_Handle("ds-1"), "heatmap", color_field="c")

        assert str(raised.value) == expected
        assert "the 'heatmap' style ignores it" in expected
        invoker.invoke.assert_not_called()

    def test_show_with_color_field_but_no_style_raises(self):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match='`color_field` needs `style="points"`'):
            namespace.show(_Handle("ds-1"), color_field="cluster_id")

        invoker.invoke.assert_not_called()

    def test_show_sends_colored_points(self):
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — UI action requested.",
                "2. set_layer_style — UI action requested.",
            )
        )

        namespace.show(
            _Handle("ds-1"), fit=False, style="points", color_field="hostility_d"
        )

        _tool_name, arguments = invoker.invoke.call_args.args
        assert json.loads(arguments["actions"])[1] == {
            "action": "set_layer_style",
            "dataset_id": "ds-1",
            "style": "points",
            "color_field": "hostility_d",
        }


class TestOpenDocument:
    """``ui.open_document`` shows an uploaded file with extracted blocks outlined.

    The model passes live handles and block ids, never ids typed by hand and
    never geometry; Xylem validates, and only an accepted action reaches the
    browser.
    """

    ACCEPTED = _report("1. open_document — UI action requested.")

    def test_sends_exact_ids_page_and_blocks_and_emits_on_accept(self):
        namespace, invoker = _namespace(self.ACCEPTED)

        namespace.open_document(
            _Handle("doc-1"),
            page=4,
            blocks=_Handle("chunks-1"),
            block_ids=["b1", "b2"],
        )

        tool_name, arguments = invoker.invoke.call_args.args
        assert tool_name == "xylem-workspace_UIAction"
        assert json.loads(arguments["actions"]) == [
            {
                "action": "open_document",
                "document_id": "doc-1",
                "page": 4,
                "dataset_id": "chunks-1",
                "block_ids": ["b1", "b2"],
            }
        ]
        invoker.emit_ui_action.assert_called_once_with(
            "open_document",
            {
                "document_id": "doc-1",
                "page": 4,
                "dataset_id": "chunks-1",
                "block_ids": ["b1", "b2"],
            },
        )

    def test_document_alone_sends_only_the_document(self):
        namespace, invoker = _namespace(self.ACCEPTED)

        namespace.open_document(_Handle("doc-1"))

        _, arguments = invoker.invoke.call_args.args
        assert json.loads(arguments["actions"]) == [
            {"action": "open_document", "document_id": "doc-1"}
        ]

    def test_table_without_block_ids_outlines_the_whole_document(self):
        namespace, invoker = _namespace(self.ACCEPTED)

        namespace.open_document(_Handle("doc-1"), blocks=_Handle("chunks-1"))

        _, arguments = invoker.invoke.call_args.args
        action = json.loads(arguments["actions"])[0]
        assert action["dataset_id"] == "chunks-1"
        assert "block_ids" not in action

    @pytest.mark.parametrize("handle_arg", ["document", "blocks"])
    def test_rejects_a_hand_typed_id_string(self, handle_arg):
        namespace, invoker = _namespace(self.ACCEPTED)
        kwargs = {"blocks": _Handle("chunks-1")}
        document: object = _Handle("doc-1")
        if handle_arg == "document":
            document = "doc-1"
        else:
            kwargs["blocks"] = "chunks-1"

        with pytest.raises(ValueError, match="not an id string"):
            namespace.open_document(document, **kwargs)

        invoker.invoke.assert_not_called()

    def test_block_ids_require_a_table(self):
        namespace, invoker = _namespace(self.ACCEPTED)

        with pytest.raises(ValueError, match="needs `blocks`"):
            namespace.open_document(_Handle("doc-1"), block_ids=["b1"])

        invoker.invoke.assert_not_called()

    @pytest.mark.parametrize("block_ids", ["b1", [1], [""], ("b1",)])
    def test_block_ids_must_be_a_list_of_strings(self, block_ids):
        namespace, invoker = _namespace(self.ACCEPTED)

        with pytest.raises(ValueError, match="list of block_id strings"):
            namespace.open_document(
                _Handle("doc-1"), blocks=_Handle("chunks-1"), block_ids=block_ids
            )

        invoker.invoke.assert_not_called()

    def test_rejection_raises_and_emits_nothing(self):
        namespace, invoker = _namespace(
            _report(
                rejected_action_line(
                    1, "open_document", "'doc-1' is not an uploaded file"
                )
            )
        )

        with pytest.raises(UIActionRejected, match="not an uploaded file"):
            namespace.open_document(_Handle("doc-1"))

        invoker.emit_ui_action.assert_not_called()


def _sent_actions(invoker: MagicMock) -> list[dict]:
    _tool_name, arguments = invoker.invoke.call_args.args
    return json.loads(arguments["actions"])


class TestLayerAppearance:
    """``ui.style`` patches color, opacity, width and label."""

    def test_appearance_without_a_style_is_sent_as_a_patch(self):
        namespace, invoker = _namespace(
            _report("1. set_layer_style — UI action requested.")
        )

        namespace.style(_Handle("ds-1"), color="Red", width=4, label_field="mmsi")

        assert _sent_actions(invoker) == [
            {
                "action": "set_layer_style",
                "dataset_id": "ds-1",
                "color": "#e41a1c",
                "width": 4,
                "label_field": "mmsi",
            }
        ]
        invoker.emit_ui_action.assert_called_once_with(
            "set_layer_style",
            {
                "dataset_id": "ds-1",
                "color": "#e41a1c",
                "width": 4,
                "label_field": "mmsi",
            },
        )

    def test_style_and_appearance_travel_together(self):
        namespace, invoker = _namespace(
            _report("1. set_layer_style — UI action requested.")
        )

        namespace.style(_Handle("ds-1"), "points", color_field="mmsi", opacity=0.3)

        assert _sent_actions(invoker) == [
            {
                "action": "set_layer_style",
                "dataset_id": "ds-1",
                "style": "points",
                "color_field": "mmsi",
                "opacity": 0.3,
            }
        ]

    @pytest.mark.parametrize(
        ("kwargs", "fragment"),
        [
            ({}, "needs a 'style' or at least one of"),
            ({"color": "chartreuse"}, "not a color the map can draw"),
            ({"opacity": 1.5}, "opacity"),
            ({"width": 0}, "width"),
            ({"color_field": "mmsi"}, "give 'style' with them"),
        ],
    )
    def test_invalid_requests_raise_before_any_invoke(self, kwargs, fragment):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match=fragment):
            namespace.style(_Handle("ds-1"), **kwargs)

        invoker.invoke.assert_not_called()

    def test_show_with_appearance_appends_a_style_patch(self):
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — UI action requested.",
                "2. set_layer_style — UI action requested.",
                "3. fit_to_data — UI action requested.",
            )
        )

        namespace.show(_Handle("ds-1"), color="red", width=5)

        assert _sent_actions(invoker) == [
            {"action": "set_active_dataset", "dataset_id": "ds-1"},
            {
                "action": "set_layer_style",
                "dataset_id": "ds-1",
                "color": "#e41a1c",
                "width": 5,
            },
            {"action": "fit_to_data"},
        ]

    @pytest.mark.parametrize(
        ("color", "expected"), [("red", "#e41a1c"), ("#F00", "#ff0000")]
    )
    def test_request_sends_named_and_short_hex_colors_as_hex(self, color, expected):
        namespace, invoker = _namespace(
            _report("1. set_layer_style — UI action requested.")
        )

        namespace.request({
            "action": "set_layer_style",
            "dataset": _Handle("ds-1"),
            "color": color,
        })

        assert _sent_actions(invoker)[0]["color"] == expected
        invoker.emit_ui_action.assert_called_once_with(
            "set_layer_style", {"dataset_id": "ds-1", "color": expected}
        )

    def test_request_leaves_an_invalid_color_for_xylem_to_reject(self):
        namespace, invoker = _namespace(
            _report("1. set_layer_style — REJECTED: not a color the map can draw.")
        )

        with pytest.raises(UIActionRejected):
            namespace.request({
                "action": "set_layer_style",
                "dataset": _Handle("ds-1"),
                "color": "x",
            })

        assert _sent_actions(invoker)[0]["color"] == "x"

    def test_show_with_appearance_and_color_field_but_no_style_raises(self):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match="need `style`"):
            namespace.show(_Handle("ds-1"), color="red", color_field="mmsi")

        invoker.invoke.assert_not_called()


class TestLayerActions:
    """``ui.hide`` / ``hide_others`` / ``remove`` / ``clear_layers``."""

    @pytest.mark.parametrize(
        ("method", "expected"),
        [
            (
                "hide",
                {
                    "action": "set_layer_visibility",
                    "dataset_id": "ds-1",
                    "visible": False,
                },
            ),
            ("hide_others", {"action": "hide_other_layers", "dataset_id": "ds-1"}),
            ("remove", {"action": "remove_layer", "dataset_id": "ds-1"}),
            ("clear_layers", {"action": "clear_layers", "keep_dataset_id": "ds-1"}),
        ],
    )
    def test_each_helper_sends_its_action_with_the_handle_id(self, method, expected):
        namespace, invoker = _namespace(
            _report(f"1. {expected['action']} — UI action requested.")
        )

        getattr(namespace, method)(_Handle("ds-1"))

        assert _sent_actions(invoker) == [expected]
        invoker.emit_ui_action.assert_called_once_with(
            expected["action"],
            {key: value for key, value in expected.items() if key != "action"},
        )

    def test_clear_layers_without_keep_clears_everything(self):
        namespace, invoker = _namespace(
            _report("1. clear_layers — UI action requested.")
        )

        namespace.clear_layers()

        assert _sent_actions(invoker) == [{"action": "clear_layers"}]

    @pytest.mark.parametrize("method", ["hide", "hide_others", "remove"])
    def test_a_transcribed_id_string_is_refused(self, method):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match="not an id string"):
            getattr(namespace, method)("ds-1")

        invoker.invoke.assert_not_called()

    def test_a_rejected_layer_action_raises(self):
        namespace, _invoker = _namespace(
            _report("1. remove_layer — REJECTED: dataset 'ds-1' was not found.")
        )

        with pytest.raises(UIActionRejected, match="not found"):
            namespace.remove(_Handle("ds-1"))

    def test_request_needs_a_handle_for_layer_actions(self):
        namespace, invoker = _namespace(_report())

        with pytest.raises(ValueError, match="requires a `dataset` WorkspaceObject"):
            namespace.request({"action": "remove_layer", "dataset_id": "ds-1"})

        invoker.invoke.assert_not_called()


class TestMapState:
    def test_state_waits_for_every_action_this_turn_emitted(self):
        namespace, invoker = _namespace(
            _report(
                "1. set_active_dataset — UI action requested.",
                "2. fit_to_data — UI action requested.",
            )
        )
        namespace.show(_Handle("ds"))
        invoker.invoke.return_value = {"text": "<map_state/>", "current": True}

        result = namespace.state()

        tool_name, arguments = invoker.invoke.call_args.args
        assert tool_name == "entmoot-local_GetMapState"
        assert arguments["min_applied"] == 2
        # No wait sent: the server waits its configured map_state_wait_s.
        assert "wait_seconds" not in arguments
        assert result == {"text": "<map_state/>", "current": True}

    def test_rejected_actions_are_not_waited_for(self):
        namespace, invoker = _namespace(
            _report("1. set_active_dataset — REJECTED: dataset was not found.")
        )
        with pytest.raises(UIActionRejected):
            namespace.show(_Handle("ds"), fit=False)
        invoker.invoke.return_value = {"text": "", "current": True}

        namespace.state(wait=False)

        arguments = invoker.invoke.call_args.args[1]
        assert arguments == {"min_applied": 0, "wait_seconds": 0}
