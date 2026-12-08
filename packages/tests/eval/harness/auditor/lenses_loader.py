"""Loader for YAML-defined auditor lenses."""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from packages.tests.eval.harness.auditor.models import DiscoveredArea, LensDefinition

logger = logging.getLogger(__name__)

LENSES_DIR = Path(__file__).parent / "lenses"

_REGISTRY: dict[str, LensDefinition] = {}


def load_lens(lens_id: str, lenses_dir: Path | None = None) -> LensDefinition:
    """Load a single lens by ID (filename stem)."""
    directory = lenses_dir or LENSES_DIR
    path = directory / f"{lens_id}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Lens '{lens_id}' not found at {path}")
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"Lens file {path} is not a valid YAML mapping")
    return LensDefinition.model_validate(raw)


def load_all_lenses(lenses_dir: Path | None = None) -> list[LensDefinition]:
    """Load all available lenses from the directory."""
    directory = lenses_dir or LENSES_DIR
    if not directory.exists():
        return []
    lenses = []
    for path in sorted(directory.glob("*.yaml")):
        try:
            raw = yaml.safe_load(path.read_text())
            lenses.append(LensDefinition.model_validate(raw))
        except Exception as e:
            logger.warning(f"Skipping {path.name}: {e}")
    return lenses


def list_lenses(lenses_dir: Path | None = None) -> list[str]:
    """Return available lens IDs (filename stems)."""
    directory = lenses_dir or LENSES_DIR
    if not directory.exists():
        return []
    return sorted(p.stem for p in directory.glob("*.yaml"))


def get_lens(lens_id: str) -> LensDefinition | None:
    """Get a lens from the registry, loading all on first access."""
    if not _REGISTRY:
        for lens in load_all_lenses():
            _REGISTRY[lens.id] = lens
    return _REGISTRY.get(lens_id)


def append_discovered(
    lens_id: str,
    areas: list[DiscoveredArea],
    lenses_dir: Path | None = None,
) -> None:
    """Append discovered focus areas to a lens YAML file."""
    directory = lenses_dir or LENSES_DIR
    path = directory / f"{lens_id}.yaml"
    if not path.exists():
        logger.warning(f"Cannot append discovered areas: lens '{lens_id}' not found")
        return

    raw = yaml.safe_load(path.read_text()) or {}
    existing = raw.get("discovered", [])
    existing_areas = {entry.get("area", "").lower() for entry in existing}

    added = 0
    for area in areas:
        if area.area.lower() not in existing_areas:
            existing.append({"area": area.area, "audit": area.audit})
            existing_areas.add(area.area.lower())
            added += 1

    if added > 0:
        raw["discovered"] = existing
        path.write_text(yaml.dump(raw, default_flow_style=False, sort_keys=False))
