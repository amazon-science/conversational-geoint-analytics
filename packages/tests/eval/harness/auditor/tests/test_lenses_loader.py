"""Tests for the YAML lens loader."""

import pytest
import yaml

from packages.tests.eval.harness.auditor.lenses_loader import (
    append_discovered,
    list_lenses,
    load_all_lenses,
    load_lens,
)
from packages.tests.eval.harness.auditor.models import DiscoveredArea


def _write_lens(tmp_path, lens_id="test-lens", **overrides):
    data = {
        "id": lens_id,
        "name": "Test Lens",
        "description": "A test lens.",
        "focus_areas": ["area one", "area two"],
        **overrides,
    }
    path = tmp_path / f"{lens_id}.yaml"
    path.write_text(yaml.dump(data, default_flow_style=False))
    return path


class TestLoadLens:
    def test_loads_valid_lens(self, tmp_path):
        _write_lens(tmp_path)
        lens = load_lens("test-lens", lenses_dir=tmp_path)
        assert lens.id == "test-lens"
        assert lens.name == "Test Lens"
        assert lens.focus_areas == ["area one", "area two"]

    def test_nonexistent_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_lens("nonexistent", lenses_dir=tmp_path)

    def test_malformed_raises(self, tmp_path):
        path = tmp_path / "bad.yaml"
        path.write_text("just a string")
        with pytest.raises(ValueError):
            load_lens("bad", lenses_dir=tmp_path)

    def test_optional_focus_areas(self, tmp_path):
        _write_lens(tmp_path, lens_id="minimal", focus_areas=[])
        lens = load_lens("minimal", lenses_dir=tmp_path)
        assert lens.focus_areas == []

    def test_with_discovered(self, tmp_path):
        _write_lens(
            tmp_path,
            lens_id="with-disc",
            discovered=[{"area": "something", "audit": "abc123"}],
        )
        lens = load_lens("with-disc", lenses_dir=tmp_path)
        assert len(lens.discovered) == 1
        assert lens.discovered[0].area == "something"
        assert lens.discovered[0].audit == "abc123"


class TestLoadAllLenses:
    def test_loads_multiple(self, tmp_path):
        _write_lens(tmp_path, lens_id="a")
        _write_lens(tmp_path, lens_id="b")
        lenses = load_all_lenses(lenses_dir=tmp_path)
        assert len(lenses) == 2

    def test_empty_dir(self, tmp_path):
        assert load_all_lenses(lenses_dir=tmp_path) == []

    def test_skips_malformed(self, tmp_path):
        _write_lens(tmp_path, lens_id="good")
        (tmp_path / "bad.yaml").write_text("not valid")
        lenses = load_all_lenses(lenses_dir=tmp_path)
        assert len(lenses) == 1


class TestListLenses:
    def test_returns_stems(self, tmp_path):
        _write_lens(tmp_path, lens_id="alpha")
        _write_lens(tmp_path, lens_id="beta")
        ids = list_lenses(lenses_dir=tmp_path)
        assert ids == ["alpha", "beta"]

    def test_empty(self, tmp_path):
        assert list_lenses(lenses_dir=tmp_path) == []


class TestAppendDiscovered:
    def test_appends_new_area(self, tmp_path):
        _write_lens(tmp_path, lens_id="target")
        append_discovered(
            "target",
            [DiscoveredArea(area="new finding", audit="audit1")],
            lenses_dir=tmp_path,
        )
        lens = load_lens("target", lenses_dir=tmp_path)
        assert len(lens.discovered) == 1
        assert lens.discovered[0].area == "new finding"

    def test_deduplicates(self, tmp_path):
        _write_lens(tmp_path, lens_id="target")
        areas = [DiscoveredArea(area="same thing", audit="a1")]
        append_discovered("target", areas, lenses_dir=tmp_path)
        append_discovered("target", areas, lenses_dir=tmp_path)
        lens = load_lens("target", lenses_dir=tmp_path)
        assert len(lens.discovered) == 1

    def test_case_insensitive_dedup(self, tmp_path):
        _write_lens(tmp_path, lens_id="target")
        append_discovered(
            "target",
            [DiscoveredArea(area="Phantom Tools", audit="a1")],
            lenses_dir=tmp_path,
        )
        append_discovered(
            "target",
            [DiscoveredArea(area="phantom tools", audit="a2")],
            lenses_dir=tmp_path,
        )
        lens = load_lens("target", lenses_dir=tmp_path)
        assert len(lens.discovered) == 1

    def test_missing_file_no_crash(self, tmp_path):
        append_discovered(
            "nonexistent",
            [DiscoveredArea(area="x", audit="a1")],
            lenses_dir=tmp_path,
        )

    def test_creates_discovered_section(self, tmp_path):
        data = {"id": "bare", "name": "Bare", "description": "No discovered yet."}
        (tmp_path / "bare.yaml").write_text(yaml.dump(data))
        append_discovered(
            "bare",
            [DiscoveredArea(area="first one", audit="a1")],
            lenses_dir=tmp_path,
        )
        lens = load_lens("bare", lenses_dir=tmp_path)
        assert len(lens.discovered) == 1
