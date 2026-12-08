"""Tests for scenario loading and registry."""

from pathlib import Path

import pytest

from packages.tests.eval.harness.scenarios.loader import (
    list_datasets,
    load_dataset,
)
from packages.tests.eval.harness.scenarios.models import EvalDataset, EvalScenario

DATASETS_DIR = Path(__file__).parents[2] / "datasets"


class TestEvalScenario:
    def test_minimal_scenario(self):
        s = EvalScenario(id="test", name="Test", query="What?")
        assert s.id == "test"
        assert s.difficulty == "medium"
        assert s.tier == 1
        assert s.prompt_level == "L1"
        assert s.tags == []

    def test_full_scenario(self):
        s = EvalScenario(
            id="full",
            name="Full test",
            query="Find X",
            category="geospatial",
            difficulty="hard",
            tier=3,
            prompt_level="L2",
            tags=["maritime", "multi_vessel"],
            topology="single-ml",
            expected_tools=["tool_a", "tool_b"],
            ground_truth={"pattern_type": "rendezvous"},
        )
        assert s.tier == 3
        assert s.ground_truth["pattern_type"] == "rendezvous"


class TestDatasetLoading:
    def test_load_geospatial_basic(self):
        ds = load_dataset("geospatial_basic", datasets_dir=DATASETS_DIR)
        assert isinstance(ds, EvalDataset)
        assert ds.name == "geospatial_basic"
        assert len(ds.scenarios) > 0

    def test_load_maritime_patterns(self):
        ds = load_dataset("maritime_patterns", datasets_dir=DATASETS_DIR)
        assert ds.name == "maritime_patterns"
        tiers = {s.tier for s in ds.scenarios}
        assert tiers == {1, 2, 3, 4}

    def test_load_capability_building(self):
        ds = load_dataset("capability_building", datasets_dir=DATASETS_DIR)
        assert ds.name == "capability_building"
        assert all(s.topology == "single-ml" for s in ds.scenarios)

    def test_load_smoke1(self):
        """requires_tools is the field that makes --require-attempt fail a
        zero-tool (expired-credential) run; without it the gate is inert."""
        ds = load_dataset("smoke1", datasets_dir=DATASETS_DIR)
        assert len(ds.scenarios) == 1
        assert ds.scenarios[0].ground_truth["requires_tools"] is True
        # The CI merge gate is `--all --tag smoke` over every dataset here; the
        # `smoke` tag must stay off this live row-count scenario or it enlists in
        # the blocking gate (which is the golden smoke scenarios only).
        assert "smoke" not in ds.scenarios[0].tags

    def test_list_datasets(self):
        names = list_datasets(datasets_dir=DATASETS_DIR)
        assert "geospatial_basic" in names
        assert "maritime_patterns" in names
        assert "capability_building" in names

    def test_missing_dataset_raises(self):
        with pytest.raises(FileNotFoundError):
            load_dataset("nonexistent", datasets_dir=DATASETS_DIR)

    def test_all_scenarios_have_unique_ids(self):
        all_ids = []
        for name in list_datasets(datasets_dir=DATASETS_DIR):
            ds = load_dataset(name, datasets_dir=DATASETS_DIR)
            for s in ds.scenarios:
                all_ids.append(s.id)
        assert len(all_ids) == len(set(all_ids)), "Duplicate scenario IDs found"
