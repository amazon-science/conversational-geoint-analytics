"""YAML dataset loader and scenario registry."""

from pathlib import Path

import yaml

from packages.tests.eval.harness.config import DATASETS_DIR
from packages.tests.eval.harness.scenarios.models import EvalDataset, EvalScenario

_REGISTRY: dict[str, EvalScenario] = {}
_DATASETS: dict[str, EvalDataset] = {}


def load_dataset(name: str, datasets_dir: Path | None = None) -> EvalDataset:
    """Load a dataset by name from the datasets directory.

    Args:
        name: Dataset name (filename without .yaml extension).
        datasets_dir: Override directory to load from.

    Returns:
        Parsed EvalDataset.

    Raises:
        FileNotFoundError: If dataset file does not exist.
        ValueError: If YAML is malformed.
    """
    dir_path = datasets_dir or DATASETS_DIR
    file_path = dir_path / f"{name}.yaml"

    if not file_path.exists():
        raise FileNotFoundError(f"Dataset not found: {file_path}")

    with open(file_path) as f:
        raw = yaml.safe_load(f)

    if not isinstance(raw, dict):
        raise ValueError(f"Dataset {name} must be a YAML mapping")

    dataset = EvalDataset.model_validate(raw)
    _DATASETS[name] = dataset

    for scenario in dataset.scenarios:
        _REGISTRY[scenario.id] = scenario

    return dataset


def load_all_datasets(datasets_dir: Path | None = None) -> list[EvalDataset]:
    """Load all .yaml dataset files from the datasets directory."""
    dir_path = datasets_dir or DATASETS_DIR
    datasets = []
    for file_path in sorted(dir_path.glob("*.yaml")):
        if file_path.name == "schema.yaml":
            continue
        dataset = load_dataset(file_path.stem, datasets_dir=dir_path)
        datasets.append(dataset)
    return datasets


def get_all_scenarios(datasets_dir: Path | None = None) -> list[EvalScenario]:
    """Get all scenarios across all datasets."""
    if not _REGISTRY:
        load_all_datasets(datasets_dir)
    return list(_REGISTRY.values())


def get_scenario(scenario_id: str) -> EvalScenario | None:
    """Get a scenario by ID."""
    return _REGISTRY.get(scenario_id)


def get_scenarios_by_category(category: str) -> list[EvalScenario]:
    """Filter scenarios by category."""
    return [s for s in _REGISTRY.values() if s.category == category]


def get_scenarios_by_tag(tag: str) -> list[EvalScenario]:
    """Filter scenarios by tag."""
    return [s for s in _REGISTRY.values() if tag in s.tags]


def list_datasets(datasets_dir: Path | None = None) -> list[str]:
    """List available dataset names."""
    dir_path = datasets_dir or DATASETS_DIR
    return [f.stem for f in sorted(dir_path.glob("*.yaml")) if f.name != "schema.yaml"]
