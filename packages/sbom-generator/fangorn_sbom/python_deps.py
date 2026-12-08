"""Python dependency closures, resolved from `uv.lock` via `uv export`.

Dev/test/lint dependencies are excluded from the runtime BOMs by design: they are
not present in the images that get deployed. `--with-dev` emits an additional
`python-all.cdx.json` covering every group, for reviewers who need the full
build-time surface.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from .licenses import license_choice, normalize_project_name

# The exact package set installed into the prod Python image. Keep in sync with
# the `builder` stage in packages/infrastructure/docker/python/Dockerfile.
SERVICE_PACKAGES = (
    "fangorn-heartwood",
    "fangorn-warden",
    "fangorn-entmoot",
    "fangorn-xylem",
    "fangorn-roots-core",
    "fangorn-roots-geospatial-science",
    "fangorn-roots-platform",
    "fangorn-roots-connectors",
    "fangorn-roots-text",
    "fangorn-roots-geospatial",
    "fangorn-roots-mlops",
)

# The Spark compaction image ships a dependency set distinct from the service
# image, so it gets its own BOM.
AUX_PACKAGES = ("spark-iceberg",)

# The predictor image installs from a pinned requirements.txt rather than
# uv.lock: it must match the training environment's scikit-learn exactly.
PREDICTOR_REQUIREMENTS = "packages/infrastructure/docker/predictor/requirements.txt"

_UV_EXPORT_BASE = (
    "uv",
    "export",
    "--frozen",
    "--no-emit-workspace",
    "--no-hashes",
    "--no-annotate",
    "--no-header",
    "--format",
    "requirements-txt",
)


def _pinned_lines(raw: str) -> list[str]:
    """Keep only pinned requirements, stripping environment markers.

    `uv export` emits markers (`; python_version < "3.12"`) that `cyclonedx-py`
    does not need and that would otherwise split one package into several lines.
    """
    seen = set()
    for line in raw.splitlines():
        if "==" not in line:
            continue
        requirement = line.split(";", 1)[0].strip()
        if requirement:
            seen.add(requirement)
    return sorted(seen)


def export_requirements(
    repo_root: Path,
    packages: tuple[str, ...] | None = None,
    *,
    all_groups: bool = False,
) -> list[str]:
    """Export a pinned requirement list from the lockfile.

    Args:
        repo_root: Repository root.
        packages: Workspace packages to export. Ignored when `all_groups` is set.
        all_groups: Export every package and every dependency group instead.

    Returns:
        Sorted, de-duplicated `name==version` lines.

    Raises:
        subprocess.CalledProcessError: If `uv export` fails.
    """
    if all_groups:
        command = [*_UV_EXPORT_BASE, "--all-packages", "--all-groups"]
        result = subprocess.run(
            command, cwd=repo_root, capture_output=True, text=True, check=True
        )
        return _pinned_lines(result.stdout)

    collected = ""
    for package in packages or ():
        command = [*_UV_EXPORT_BASE, "--no-dev", "--package", package]
        result = subprocess.run(
            command, cwd=repo_root, capture_output=True, text=True, check=True
        )
        collected += result.stdout
    return _pinned_lines(collected)


def run_cyclonedx(
    requirements: Path,
    output: Path,
    *,
    repo_root: Path,
    pyproject: Path | None = None,
    main_component_type: str | None = None,
) -> None:
    """Convert a requirements file into a CycloneDX BOM.

    Invoked as a module against the *pinned* `cyclonedx-bom` from this package's
    dependencies, so the generator version is reproducible and resolvable from an
    offline mirror.

    Args:
        requirements: Path to a pinned requirements file.
        output: Where to write the BOM.
        repo_root: Working directory for the subprocess.
        pyproject: Optional pyproject supplying root component metadata.
        main_component_type: Optional CycloneDX type for the root component.

    Raises:
        subprocess.CalledProcessError: If generation fails.
    """
    command = [
        sys.executable,
        "-m",
        "cyclonedx_py",
        "requirements",
        str(requirements),
        "--output-format",
        "JSON",
        "--output-file",
        str(output),
        "--output-reproducible",
        "--spec-version",
        "1.6",
    ]
    if main_component_type:
        command += ["--mc-type", main_component_type]
    if pyproject:
        command += ["--pyproject", str(pyproject)]
    subprocess.run(command, cwd=repo_root, check=True)


def enrich_licenses(path: Path, installed: dict[str, str]) -> tuple[int, int]:
    """Backfill license data into a generated BOM, in place.

    Args:
        path: BOM file to enrich.
        installed: Normalized name -> license string, from `read_installed_licenses`.

    Returns:
        (enriched count, total component count).
    """
    bom = json.loads(path.read_text())
    components = bom.get("components", [])
    enriched = 0

    for component in components:
        if component.get("licenses"):
            continue
        value = installed.get(normalize_project_name(component.get("name", "")))
        if not value:
            continue
        choice = license_choice(value)
        if choice:
            component["licenses"] = [
                choice.model_dump(by_alias=True, exclude_none=True)
            ]
            enriched += 1

    path.write_text(json.dumps(bom, indent=2) + "\n")
    return enriched, len(components)


def count_pinned(path: Path) -> int:
    """Count pinned requirements in a plain requirements.txt."""
    return sum(1 for line in path.read_text().splitlines() if "==" in line)


def count_components(path: Path) -> int:
    """Count components in a BOM file.

    Reads raw JSON rather than parsing into `Bom`: this also runs against BOMs
    produced by `cyclonedx-py`, whose `--output-reproducible` mode omits
    `metadata.timestamp` (optional in the spec, required in what we emit).
    """
    return len(json.loads(path.read_text()).get("components", []))
