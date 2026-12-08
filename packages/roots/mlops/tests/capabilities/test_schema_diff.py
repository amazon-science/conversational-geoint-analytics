"""Tests for the interface hash and the compatible/breaking classification."""

import copy
from collections.abc import Callable
from typing import Any

import pytest

from fangorn.heartwood.enums import CapabilityKind
from fangorn.heartwood.models import CapabilityInfo
from fangorn.roots.mlops.capabilities.schema_diff import (
    schema_report,
    with_inherited_input_keys,
)

INPUT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "temperature": {"type": "number", "description": "Celsius."},
        "humidity": {"type": "integer"},
        "season": {"type": "string", "enum": ["summer", "winter"]},
    },
    "required": ["temperature", "humidity"],
    "x-fangorn-feature-order": ["temperature", "humidity", "season"],
}
OUTPUT: dict[str, Any] = {
    "type": "object",
    "required": ["predictions"],
    "properties": {
        "predictions": {"type": "array", "items": {"enum": ["clear", "rain"]}}
    },
}

Edit = Callable[[dict[str, Any]], Any]


def _info(
    input_schema: dict[str, Any] = INPUT,
    output_schema: dict[str, Any] = OUTPUT,
    kind: CapabilityKind = CapabilityKind.TABULAR,
) -> CapabilityInfo:
    return CapabilityInfo(
        name="weather",
        endpoint_name="ep",
        model_name="m",
        description="d",
        instructions="i",
        input_schema=input_schema,
        output_schema=output_schema,
        kind=kind,
    )


def _report(
    edit_input: Edit | None = None,
    edit_output: Edit | None = None,
    *,
    kind: CapabilityKind = CapabilityKind.TABULAR,
    new_kind: CapabilityKind | None = None,
):
    new_input, new_output = copy.deepcopy(INPUT), copy.deepcopy(OUTPUT)
    for edit, schema in ((edit_input, new_input), (edit_output, new_output)):
        if edit is not None:
            edit(schema)
    return schema_report(
        _info(kind=kind), _info(new_input, new_output, new_kind or kind)
    )


def _document_output(s: dict[str, Any]) -> None:
    s["description"] = "The forecast."
    items = s["properties"]["predictions"]["items"]
    items["title"] = "Label"
    items["enum"].reverse()


def _add_optional(s: dict[str, Any]) -> None:
    s["properties"]["wind"] = {"type": "number"}


class TestSchemaReport:
    def test_with_no_active_version_it_is_new(self):
        report = schema_report(None, _info())

        assert (report.change, report.reasons) == ("new", [])
        assert len(report.hash) == 64

    @pytest.mark.parametrize(
        "edit",
        [
            lambda s: s["properties"]["temperature"].update(description="Kelvin."),
            lambda s: s.update(title="Weather", examples=[{}], **{"$comment": "c"}),
            lambda s: s["required"].reverse(),
            lambda s: s["properties"]["season"]["enum"].reverse(),
            lambda s: s.update(properties=dict(reversed(s["properties"].items()))),
        ],
    )
    def test_documentation_and_unordered_arrays_change_nothing(self, edit):
        report = _report(edit, _document_output)

        assert (report.change, report.hash) == (
            "none",
            schema_report(None, _info()).hash,
        )

    @pytest.mark.parametrize(
        "edit, kind, reason",
        [
            (_add_optional, CapabilityKind.TEXT, "optional input 'wind' was added"),
            (
                lambda s: s["required"].remove("humidity"),
                CapabilityKind.TABULAR,
                "'humidity' became optional",
            ),
            (
                lambda s: s["x-fangorn-feature-order"].reverse(),
                CapabilityKind.TABULAR,
                "feature order",
            ),
        ],
    )
    def test_a_change_every_call_survives_is_compatible(self, edit, kind, reason):
        report = _report(edit, kind=kind)

        assert report.change == "compatible"
        assert any(reason in r for r in report.reasons)

    @pytest.mark.parametrize(
        "edit_input, edit_output, reason",
        [
            (lambda s: s["properties"].pop("season"), None, "'season' was removed"),
            (
                lambda s: (_add_optional(s), s["required"].append("wind")),
                None,
                "required input 'wind' was added",
            ),
            (_add_optional, None, "'wind' was added to a tabular model"),
            (
                lambda s: s["properties"]["humidity"].update(type="number"),
                None,
                "'humidity' changed",
            ),
            (
                lambda s: s["properties"]["season"].update(default="summer"),
                None,
                "'season' changed",
            ),
            (
                lambda s: s["required"].append("season"),
                None,
                "'season' became required",
            ),
            (lambda s: s.update(additionalProperties=False), None, "outside"),
            (
                None,
                lambda s: s["properties"]["predictions"]["items"]["enum"].append(
                    "snow"
                ),
                "output_schema",
            ),
        ],
    )
    def test_any_other_change_is_breaking(self, edit_input, edit_output, reason):
        report = _report(edit_input, edit_output)

        assert report.change == "breaking"
        assert any(reason in r for r in report.reasons)

    @pytest.mark.parametrize(
        "edit, reason",
        [
            (lambda s: s.pop("type"), "'type' was \"object\", now absent"),
            (
                lambda s: s.update(additionalProperties=False),
                "'additionalProperties' was absent, now false",
            ),
            (
                lambda s: s.update(**{"x-note": "x" * 80}),
                f"'x-note' was absent, now \"{'x' * 56}...",
            ),
        ],
    )
    def test_a_change_outside_properties_names_the_key(self, edit, reason):
        report = _report(edit)

        assert report.change == "breaking"
        assert report.reasons == [
            f"input_schema changed outside its properties: {reason}"
        ]

    def test_a_kind_change_is_breaking(self):
        report = _report(new_kind=CapabilityKind.TEXT)

        assert report.change == "breaking"
        assert report.reasons == ["kind changed from tabular to text"]

    def test_a_property_named_like_an_annotation_is_kept(self):
        def add_description_feature(s: dict[str, Any]) -> None:
            s["properties"]["description"] = {"type": "string"}

        report = _report(add_description_feature, kind=CapabilityKind.TEXT)

        assert report.change == "compatible"


class TestInheritedInputKeys:
    def test_only_omitted_keys_outside_the_classified_ones_are_inherited(self):
        active = {
            **INPUT,
            "additionalProperties": False,
            "$defs": {"celsius": {"type": "number"}},
        }
        candidate = {
            "properties": {"temperature": {"type": "number"}},
            "$defs": {"kelvin": {"type": "number"}},
        }

        assert with_inherited_input_keys(candidate, active) == {
            "type": "object",
            "additionalProperties": False,
            # The candidate's own keys win, and properties, required and the
            # feature order are never inherited.
            "properties": {"temperature": {"type": "number"}},
            "$defs": {"kelvin": {"type": "number"}},
        }
