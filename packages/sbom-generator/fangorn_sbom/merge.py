"""The merged top-level BOM that references every per-artifact sub-BOM."""

from __future__ import annotations

import json
from pathlib import Path

from .models import Bom, Component, Dependency, Property, application, metadata

ROOT_NAME = "fangorn"
ROOT_DESCRIPTION = "Fangorn geospatial intelligence analytics platform"

# filename -> (component name, description)
PARTS: dict[str, tuple[str, str]] = {
    "python-runtime.cdx.json": (
        "fangorn-python-runtime",
        "Python service runtime closure",
    ),
    "python-spark-iceberg.cdx.json": (
        "fangorn-spark-iceberg",
        "Spark Iceberg compaction image",
    ),
    "python-predictor.cdx.json": (
        "fangorn-predictor",
        "KServe predictor serving image",
    ),
    "ui-runtime.cdx.json": ("fangorn-ui-runtime", "Next.js UI runtime closure"),
    "cdk.cdx.json": ("fangorn-cdk", "AWS CDK synth toolchain (build-time)"),
    "containers.cdx.json": (
        "fangorn-containers",
        "Container base images and pinned components",
    ),
}


def _component_key(component: dict) -> str:
    """Identity for de-duplication across sub-BOMs."""
    return (
        component.get("purl") or f"{component.get('name')}@{component.get('version')}"
    )


def build_bom(
    out_dir: Path, version: str, commit: str, timestamp: str
) -> tuple[Bom, int]:
    """Merge every present sub-BOM into one document.

    The same artifact can legitimately appear in more than one sub-BOM (the UI and
    CDK closures share npm packages). CycloneDX requires components to be unique,
    so entries are keyed by purl and the dependency graph points at the survivor.

    Args:
        out_dir: Directory holding the generated sub-BOMs.
        version: Version to stamp.
        commit: Commit the BOM describes.
        timestamp: Commit timestamp, for reproducibility.

    Returns:
        (merged BOM, total component count including cross-artifact duplicates).
    """
    components: list[Component] = []
    dependencies: list[Dependency] = []
    refs: list[str] = []
    by_key: dict[str, str] = {}
    total = 0

    for filename, (name, description) in PARTS.items():
        path = out_dir / filename
        if not path.exists():
            continue

        sub_components = json.loads(path.read_text()).get("components", [])
        total += len(sub_components)
        refs.append(name)

        summary = application(name, version, description)
        summary.properties = [
            Property(name="fangorn:sbom-file", value=filename),
            Property(name="fangorn:component-count", value=str(len(sub_components))),
        ]
        components.append(summary)

        depends_on: set[str] = set()
        for raw in sub_components:
            key = _component_key(raw)
            existing = by_key.get(key)
            if existing:
                depends_on.add(existing)
                continue
            # Prefer the purl as the stable bom-ref so cross-artifact references
            # resolve; cyclonedx-py emits positional refs like "requirements-L1".
            component = Component.model_validate(raw)
            component.bom_ref = component.purl or component.bom_ref or key
            by_key[key] = component.bom_ref
            depends_on.add(component.bom_ref)
            components.append(component)

        dependencies.append(Dependency(ref=name, depends_on=sorted(depends_on)))

    root = metadata(ROOT_NAME, version, commit, timestamp, ROOT_DESCRIPTION)
    root.properties = [
        Property(name="fangorn:commit", value=commit),
        Property(name="fangorn:total-components", value=str(len(by_key))),
    ]

    bom = Bom(
        metadata=root,
        components=components,
        dependencies=[
            Dependency(ref=ROOT_NAME, depends_on=sorted(refs)),
            *dependencies,
        ],
    )
    return bom, total
