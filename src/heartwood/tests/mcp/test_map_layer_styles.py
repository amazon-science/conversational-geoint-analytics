"""Tests for the shared map layer rules Xylem and the sandbox SDK enforce."""

from __future__ import annotations

from typing import Any

import pytest

from fangorn.heartwood.mcp.map_layer_styles import (
    MAP_LAYER_NAMED_COLORS,
    color_field_rejection,
    label_field_rejection,
    layer_action_rejection,
    layer_style_rejection,
    normalize_layer_color,
)


class TestNormalizeLayerColor:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("#E41A1C", "#e41a1c"),
            ("#abc", "#aabbcc"),
            (" Red ", MAP_LAYER_NAMED_COLORS["red"]),
            ("grey", "#999999"),
            ("", ""),
        ],
    )
    def test_valid_colors_normalize_to_lowercase_hex(
        self, value: str, expected: str
    ) -> None:
        assert normalize_layer_color(value) == expected

    @pytest.mark.parametrize("value", ["#12345", "rgb(1,2,3)", "chartreuse", 3, None])
    def test_invalid_colors_are_none(self, value: Any) -> None:
        assert normalize_layer_color(value) is None

    def test_every_named_color_is_hex(self) -> None:
        assert all(
            normalize_layer_color(hex_value) == hex_value
            for hex_value in MAP_LAYER_NAMED_COLORS.values()
        )


class TestLayerStyleAppearance:
    def test_appearance_alone_is_accepted_without_a_style(self) -> None:
        params = {
            "dataset_id": "ds",
            "color": "red",
            "opacity": 0.5,
            "width": 4,
            "label_field": "MMSI",
        }
        assert layer_style_rejection(params) is None

    def test_style_with_appearance_is_accepted(self) -> None:
        params = {"style": "points", "color_field": "id", "width": 2, "opacity": 1}
        assert layer_style_rejection(params) is None

    def test_neither_style_nor_appearance_is_rejected(self) -> None:
        reason = layer_style_rejection({"dataset_id": "ds"})
        assert reason is not None
        assert "needs a 'style' or at least one of" in reason

    @pytest.mark.parametrize("key", ["color_field", "weight_field"])
    def test_style_fields_without_a_style_are_rejected(self, key: str) -> None:
        reason = layer_style_rejection({"dataset_id": "ds", key: "col"})
        assert reason is not None
        assert "part of the style" in reason

    @pytest.mark.parametrize(
        ("params", "fragment"),
        [
            ({"color": "chartreuse"}, "not a color the map can draw"),
            ({"opacity": 1.5}, "opacity"),
            ({"opacity": True}, "opacity"),
            ({"width": 0}, "width"),
            ({"width": 21}, "width"),
            ({"width": "4"}, "width"),
            ({"label_field": 7}, "label_field"),
        ],
    )
    def test_invalid_appearance_is_rejected(
        self, params: dict[str, Any], fragment: str
    ) -> None:
        reason = layer_style_rejection({"dataset_id": "ds", **params})
        assert reason is not None
        assert fragment in reason

    def test_invalid_appearance_is_rejected_with_a_style_too(self) -> None:
        reason = layer_style_rejection({"style": "points", "opacity": -0.1})
        assert reason is not None
        assert "opacity" in reason

    def test_empty_color_and_label_reset_the_layer(self) -> None:
        assert layer_style_rejection({"color": "", "label_field": ""}) is None

    def test_unknown_key_reason_names_the_appearance_keys(self) -> None:
        reason = layer_style_rejection({"style": "points", "size": 3})
        assert reason is not None
        assert "color, opacity, width and label_field" in reason


class TestLayerActionRejection:
    @pytest.mark.parametrize(
        "params",
        [
            {"action": "set_layer_visibility", "dataset_id": "ds", "visible": False},
            {"action": "remove_layer", "dataset_id": "ds"},
            {"action": "hide_other_layers", "dataset_id": "ds"},
            {"action": "clear_layers"},
            {"action": "clear_layers", "keep_dataset_id": "ds"},
        ],
    )
    def test_well_formed_actions_pass(self, params: dict[str, Any]) -> None:
        assert layer_action_rejection(params) is None

    @pytest.mark.parametrize("visible", [None, "false", 0])
    def test_visibility_needs_a_bool(self, visible: Any) -> None:
        params = {"action": "set_layer_visibility", "dataset_id": "d"}
        if visible is not None:
            params["visible"] = visible
        reason = layer_action_rejection(params)
        assert reason is not None
        assert "true or false" in reason

    def test_unknown_keys_are_rejected(self) -> None:
        reason = layer_action_rejection({
            "action": "remove_layer",
            "dataset_id": "d",
            "all": True,
        })
        assert reason is not None
        assert "'all'" in reason
        assert "'dataset_id'" in reason

    def test_clear_layers_keep_must_be_an_id(self) -> None:
        reason = layer_action_rejection({
            "action": "clear_layers",
            "keep_dataset_id": "",
        })
        assert reason is not None
        assert "keep_dataset_id" in reason


class TestColumnRejections:
    def test_label_field_must_be_a_column(self) -> None:
        reason = label_field_rejection("MMSI", ["id", "name"])
        assert reason is not None
        assert "cannot be labelled by it" in reason
        assert "id, name" in reason

    def test_label_field_present_or_cleared_passes(self) -> None:
        assert label_field_rejection("name", ["id", "name"]) is None
        assert label_field_rejection("", ["id"]) is None

    def test_color_field_reason_is_unchanged(self) -> None:
        reason = color_field_rejection("x", ["a"])
        assert reason == (
            "the dataset has no column 'x', so it cannot be colored by it. "
            "Its columns: a."
        )
