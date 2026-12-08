"""Tests for the pure toolConfig token-accounting core.

These functions are deterministic and stdlib-only (the module is explicitly
designed to run offline against a captured toolConfig dump), so they are cheap,
high-value coverage.
"""

from __future__ import annotations

import pytest

from fangorn.entmoot.infrastructure.observability.toolconfig import (
    ToolConfigReport,
    _normalize_specs,
    estimate_tokens,
    measure_tool_specs,
)


def _spec(name: str, desc: str = "d") -> dict:
    return {
        "name": name,
        "description": desc,
        "inputSchema": {"json": {"type": "object", "properties": {}}},
    }


class TestEstimateTokens:
    def test_empty_is_zero(self):
        assert estimate_tokens("") == 0

    def test_nonempty_is_positive(self):
        assert estimate_tokens("hello world") > 0

    def test_longer_text_costs_more(self):
        assert estimate_tokens("a b c d e f g") > estimate_tokens("a b")


class TestNormalizeSpecs:
    def test_name_to_toolspec_mapping(self):
        out = _normalize_specs({"foo": _spec("foo")})
        assert set(out) == {"foo"}

    def test_bare_list_of_inner_specs(self):
        out = _normalize_specs([_spec("a"), _spec("b")])
        assert set(out) == {"a", "b"}

    def test_bedrock_wire_list(self):
        out = _normalize_specs([{"toolSpec": _spec("a")}, {"toolSpec": _spec("b")}])
        assert set(out) == {"a", "b"}

    def test_tools_key(self):
        out = _normalize_specs({"tools": [{"toolSpec": _spec("a")}]})
        assert set(out) == {"a"}

    def test_nested_toolconfig_key(self):
        out = _normalize_specs({"toolConfig": {"tools": [{"toolSpec": _spec("a")}]}})
        assert set(out) == {"a"}

    def test_unsupported_shape_raises_typeerror(self):
        with pytest.raises(TypeError):
            _normalize_specs(42)


class TestMeasureToolSpecs:
    def test_total_and_count_and_ordering(self):
        specs = {
            "small": _spec("small", "x"),
            "big": _spec("big", "a much longer description " * 20),
        }
        report = measure_tool_specs(specs)
        assert report.tool_count == 2
        assert report.total_tokens == sum(t.total_tokens for t in report.tools)
        # largest-first ordering
        assert report.tools[0].name == "big"
        assert report.tools[0].total_tokens >= report.tools[1].total_tokens


class TestToolConfigReport:
    def test_window_fraction_zero_window_is_safe(self):
        r = ToolConfigReport(
            tokenizer="heuristic", tool_count=1, total_tokens=100, context_window=0
        )
        assert r.window_fraction == 0.0

    def test_window_fraction_normal(self):
        r = ToolConfigReport(
            tokenizer="heuristic",
            tool_count=1,
            total_tokens=1000,
            context_window=200_000,
        )
        assert r.window_fraction == pytest.approx(0.005)

    def test_format_table_truncates_to_top(self):
        report = measure_tool_specs({f"t{i}": _spec(f"t{i}") for i in range(10)})
        table = report.format_table(top=3)
        assert "… and 7 more" in table
