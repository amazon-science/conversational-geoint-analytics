"""Tests for the YAML dimension loader."""

import pytest
import yaml

from packages.tests.eval.harness.auditor.dimensions_loader import (
    list_dimensions,
    load_all_dimensions,
    load_dimension,
)


def _write_dimension(tmp_path, dimension_id="test-dimension", **overrides):
    data = {
        "id": dimension_id,
        "name": "Test Dimension",
        "description": "A test dimension.",
        "guidance": ["one", "two"],
        **overrides,
    }
    path = tmp_path / f"{dimension_id}.yaml"
    path.write_text(yaml.dump(data, default_flow_style=False))
    return path


class TestLoadDimension:
    def test_loads_valid_dimension(self, tmp_path):
        _write_dimension(tmp_path)
        dimension = load_dimension("test-dimension", dimensions_dir=tmp_path)
        assert dimension.id == "test-dimension"
        assert dimension.name == "Test Dimension"
        assert dimension.guidance == ["one", "two"]

    def test_nonexistent_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_dimension("missing", dimensions_dir=tmp_path)

    def test_malformed_raises(self, tmp_path):
        (tmp_path / "bad.yaml").write_text("just a string")
        with pytest.raises(ValueError):
            load_dimension("bad", dimensions_dir=tmp_path)

    def test_optional_guidance(self, tmp_path):
        _write_dimension(tmp_path, dimension_id="minimal", guidance=[])
        dimension = load_dimension("minimal", dimensions_dir=tmp_path)
        assert dimension.guidance == []

    def test_loads_builtin_tool_transcript_integrity_rubric(self):
        dimension = load_dimension("tool-transcript-integrity")
        guidance = " ".join(dimension.guidance)

        assert dimension.name == "Tool Transcript Integrity"
        assert "multiple toolUse blocks emitted in the same assistant turn" in guidance
        assert "successful sibling results remain available" in guidance
        assert "repair-path evidence inconclusive" in guidance


class TestLoadAllDimensions:
    def test_loads_multiple(self, tmp_path):
        _write_dimension(tmp_path, dimension_id="a")
        _write_dimension(tmp_path, dimension_id="b")
        dimensions = load_all_dimensions(dimensions_dir=tmp_path)
        assert [dimension.id for dimension in dimensions] == ["a", "b"]

    def test_empty_dir(self, tmp_path):
        assert load_all_dimensions(dimensions_dir=tmp_path) == []

    def test_skips_malformed(self, tmp_path):
        _write_dimension(tmp_path, dimension_id="good")
        (tmp_path / "bad.yaml").write_text("not valid")
        dimensions = load_all_dimensions(dimensions_dir=tmp_path)
        assert [dimension.id for dimension in dimensions] == ["good"]


class TestListDimensions:
    def test_returns_stems(self, tmp_path):
        _write_dimension(tmp_path, dimension_id="alpha")
        _write_dimension(tmp_path, dimension_id="beta")
        assert list_dimensions(dimensions_dir=tmp_path) == ["alpha", "beta"]

    def test_empty(self, tmp_path):
        assert list_dimensions(dimensions_dir=tmp_path) == []
