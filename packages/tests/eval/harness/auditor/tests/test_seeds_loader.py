"""Tests for the YAML seed loader."""

import pytest
import yaml

from packages.tests.eval.harness.auditor.seeds_loader import (
    list_seeds,
    load_all_seeds,
    load_seed,
)


def _write_seed(tmp_path, seed_id="test-seed", **overrides):
    data = {
        "id": seed_id,
        "name": "Test Seed",
        "description": "A test seed.",
        "auditor_goal": "Investigate the workflow.",
        "starting_points": ["start here"],
        "controls": ["control here"],
        "dimensions": ["tool-selection"],
        **overrides,
    }
    path = tmp_path / f"{seed_id}.yaml"
    path.write_text(yaml.dump(data, default_flow_style=False))
    return path


class TestLoadSeed:
    def test_loads_valid_seed(self, tmp_path):
        _write_seed(tmp_path)
        seed = load_seed("test-seed", seeds_dir=tmp_path)
        assert seed.id == "test-seed"
        assert seed.name == "Test Seed"
        assert seed.dimensions == ["tool-selection"]

    def test_nonexistent_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_seed("missing", seeds_dir=tmp_path)

    def test_malformed_raises(self, tmp_path):
        (tmp_path / "bad.yaml").write_text("just a string")
        with pytest.raises(ValueError):
            load_seed("bad", seeds_dir=tmp_path)

    def test_optional_lists(self, tmp_path):
        _write_seed(
            tmp_path,
            seed_id="minimal",
            starting_points=[],
            controls=[],
            dimensions=[],
        )
        seed = load_seed("minimal", seeds_dir=tmp_path)
        assert seed.starting_points == []
        assert seed.controls == []
        assert seed.dimensions == []

    def test_builtin_multi_tool_seed_references_transcript_dimension(self):
        seed = load_seed("multi-tool-transcript-integrity")

        assert seed.dimensions == [
            "tool-transcript-integrity",
            "robustness-routing",
            "synthesis-quality",
        ]
        assert len(seed.starting_points) == 3
        assert "same-turn tool calls" in seed.auditor_goal


class TestLoadAllSeeds:
    def test_loads_multiple(self, tmp_path):
        _write_seed(tmp_path, seed_id="a")
        _write_seed(tmp_path, seed_id="b")
        seeds = load_all_seeds(seeds_dir=tmp_path)
        assert [seed.id for seed in seeds] == ["a", "b"]

    def test_empty_dir(self, tmp_path):
        assert load_all_seeds(seeds_dir=tmp_path) == []

    def test_skips_malformed(self, tmp_path):
        _write_seed(tmp_path, seed_id="good")
        (tmp_path / "bad.yaml").write_text("not valid")
        seeds = load_all_seeds(seeds_dir=tmp_path)
        assert [seed.id for seed in seeds] == ["good"]


class TestListSeeds:
    def test_returns_stems(self, tmp_path):
        _write_seed(tmp_path, seed_id="alpha")
        _write_seed(tmp_path, seed_id="beta")
        assert list_seeds(seeds_dir=tmp_path) == ["alpha", "beta"]

    def test_empty(self, tmp_path):
        assert list_seeds(seeds_dir=tmp_path) == []
