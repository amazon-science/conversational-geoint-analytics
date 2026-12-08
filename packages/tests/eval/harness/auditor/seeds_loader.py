"""Loader for YAML-defined auditor seeds."""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from packages.tests.eval.harness.auditor.models import SeedDefinition

logger = logging.getLogger(__name__)

SEEDS_DIR = Path(__file__).parent / "seeds"

_REGISTRY: dict[str, SeedDefinition] = {}


def load_seed(seed_id: str, seeds_dir: Path | None = None) -> SeedDefinition:
    """Load a single seed by ID (filename stem)."""
    directory = seeds_dir or SEEDS_DIR
    path = directory / f"{seed_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Seed '{seed_id}' not found at {path}")
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"Seed file {path} is not a valid YAML mapping")
    return SeedDefinition.model_validate(raw)


def load_all_seeds(seeds_dir: Path | None = None) -> list[SeedDefinition]:
    """Load all available seeds from the directory."""
    directory = seeds_dir or SEEDS_DIR
    if not directory.exists():
        return []
    seeds = []
    for path in sorted(directory.glob("*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text())
            seeds.append(SeedDefinition.model_validate(raw))
        except Exception as e:
            logger.warning(f"Skipping {path.name}: {e}")
    return seeds


def list_seeds(seeds_dir: Path | None = None) -> list[str]:
    """Return available seed IDs (filename stems)."""
    directory = seeds_dir or SEEDS_DIR
    if not directory.exists():
        return []
    return sorted(p.stem for p in directory.glob("*.yaml"))


def get_seed(seed_id: str) -> SeedDefinition | None:
    """Get a seed from the registry, loading all on first access."""
    if not _REGISTRY:
        for seed in load_all_seeds():
            _REGISTRY[seed.id] = seed
    return _REGISTRY.get(seed_id)
