"""Every demo dataset definition passes the register endpoint's validation.

``prepare-dataset.sh`` posts these files through ``register-datasets.sh`` to
``POST /datasets/register``. A file that declares its schema in a shape the
endpoint refuses fails only when someone runs the demo, against a live cluster.

Run with:
    uv run pytest packages/tests/architecture/
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fangorn.xylem.api.rest.routes.datasets import DatasetRegisterRequest
from fangorn.xylem.api.rest.tabular import registration_dimensions

REPO_ROOT = Path(__file__).resolve().parents[3]
DATASET_FILES = sorted((REPO_ROOT / "packages/demos/datasets").glob("*.json"))

_COPIED_FIELDS = (
    "title",
    "description",
    "dimensions",
    "columns",
    "annotations",
    "latitude_column",
    "longitude_column",
)


def _definitions() -> list[tuple[str, dict]]:
    return [
        (f"{path.name}:{dataset['dataset_id']}", dataset)
        for path in DATASET_FILES
        for entry in json.loads(path.read_text())
        for dataset in entry["datasets"]
    ]


def _request_body(definition: dict) -> dict:
    """The body register-datasets.sh sends for one definition.

    The script copies ``_COPIED_FIELDS`` from the definition as they are, and
    drops the flat coordinate columns when ``dimensions`` is declared.
    """
    body = {
        "dataset_id": definition["dataset_id"],
        "source": definition["source"],
        "structure": definition.get("structure", "structured"),
        "location": f"s3://bucket/ws-demo/{definition['pathPrefix']}/**/*.parquet",
        "fill_pattern": definition.get("fill_pattern", "snapshot"),
        "table_format": definition.get("table_format", "parquet"),
    }
    body.update({k: definition[k] for k in _COPIED_FIELDS if k in definition})
    if "dimensions" in definition:
        body.pop("latitude_column", None)
        body.pop("longitude_column", None)
    return body


def _dimensions(request: DatasetRegisterRequest):
    """The fold the register route applies to a validated request."""
    return registration_dimensions(
        request.dimensions,
        extent=request.extent,
        latitude_column=request.latitude_column,
        longitude_column=request.longitude_column,
        columns=request.columns,
        identity_column=request.identity_column,
    )


DEFINITIONS = [pytest.param(d, id=name) for name, d in _definitions()]


@pytest.mark.parametrize("definition", DEFINITIONS)
def test_the_register_endpoint_accepts_the_definition(definition) -> None:
    _dimensions(DatasetRegisterRequest.model_validate(_request_body(definition)))


@pytest.mark.parametrize("definition", DEFINITIONS)
def test_every_demo_dataset_is_mappable(definition) -> None:
    """The demos plot vessel tracks, so each one must land with a spatial axis."""
    dimensions = _dimensions(
        DatasetRegisterRequest.model_validate(_request_body(definition))
    )

    assert dimensions is not None and dimensions.spatial is not None


def test_there_are_demo_datasets_to_check() -> None:
    assert DATASET_FILES
