"""Loader for YAML-defined auditor dimensions."""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from packages.tests.eval.harness.auditor.models import DimensionDefinition

logger = logging.getLogger(__name__)

DIMENSIONS_DIR = Path(__file__).parent / "dimensions"

_REGISTRY: dict[str, DimensionDefinition] = {}


def load_dimension(
    dimension_id: str, dimensions_dir: Path | None = None
) -> DimensionDefinition:
    """Load a single dimension by ID (filename stem)."""
    directory = dimensions_dir or DIMENSIONS_DIR
    path = directory / f"{dimension_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Dimension '{dimension_id}' not found at {path}")
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"Dimension file {path} is not a valid YAML mapping")
    return DimensionDefinition.model_validate(raw)


def load_all_dimensions(
    dimensions_dir: Path | None = None,
) -> list[DimensionDefinition]:
    """Load all available dimensions from the directory."""
    directory = dimensions_dir or DIMENSIONS_DIR
    if not directory.exists():
        return []
    dimensions = []
    for path in sorted(directory.glob("*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text())
            dimensions.append(DimensionDefinition.model_validate(raw))
        except Exception as e:
            logger.warning(f"Skipping {path.name}: {e}")
    return dimensions


def list_dimensions(dimensions_dir: Path | None = None) -> list[str]:
    """Return available dimension IDs (filename stems)."""
    directory = dimensions_dir or DIMENSIONS_DIR
    if not directory.exists():
        return []
    return sorted(p.stem for p in directory.glob("*.yaml"))


def get_dimension(dimension_id: str) -> DimensionDefinition | None:
    """Get a dimension from the registry, loading all on first access."""
    if not _REGISTRY:
        for dimension in load_all_dimensions():
            _REGISTRY[dimension.id] = dimension
    return _REGISTRY.get(dimension_id)
