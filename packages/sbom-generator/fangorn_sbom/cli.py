"""Command-line entry point for the Fangorn SBOM generator.

Produces one CycloneDX BOM per shipped artifact plus a merged top-level BOM:

    python-runtime.cdx.json  the service packages' runtime closure, matching
                             `uv sync --no-dev` in the prod image stage
    ui-runtime.cdx.json      npm production closure for the Next.js UI image
    cdk.cdx.json             npm closure for the CDK synth toolchain (build-time)
    containers.cdx.json      base images + pinned build-arg component versions
    fangorn.cdx.json         merged BOM referencing all of the above

Requirements: uv, git. Optional: syft (adds OS-package layers with --images).
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from cyclonedx.schema import SchemaVersion
from cyclonedx.validation.json import JsonStrictValidator

from . import containers, merge, npm_deps, python_deps
from .licenses import read_installed_licenses
from .models import SPEC_VERSION

# Floors that catch a silently broken parser. A restructured Dockerfile or npm
# layout that makes a collector return (almost) nothing is the real regression
# risk here, and it would otherwise ship as a valid-but-empty BOM. Set well below
# current counts so legitimate dependency removal does not trip them.
MINIMUM_COMPONENTS = {
    "python-runtime.cdx.json": 100,
    "python-predictor.cdx.json": 5,
    "python-spark-iceberg.cdx.json": 5,
    "ui-runtime.cdx.json": 300,
    "cdk.cdx.json": 200,
    "containers.cdx.json": 20,
    "fangorn.cdx.json": 800,
}

IMAGE_SCAN_TARGETS = ("fangorn-python:local", "fangorn-ui:local")


def _say(message: str) -> None:
    """Emit progress to stdout."""
    print(message, flush=True)


def _warn(message: str) -> None:
    """Emit a warning to stderr."""
    print(message, file=sys.stderr, flush=True)


def _git(repo_root: Path, *args: str) -> str:
    """Run a read-only git command and return stripped stdout."""
    result = subprocess.run(
        ["git", *args], cwd=repo_root, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _resolve_version(repo_root: Path) -> str:
    """Resolve the version to stamp, honouring VERSION_OVERRIDE."""
    override = os.environ.get("VERSION_OVERRIDE")
    if override:
        return override
    script = repo_root / "packages/infrastructure/scripts/version.sh"
    result = subprocess.run(
        ["bash", str(script), "--full"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _write_bom(path: Path, bom, label: str) -> None:
    """Write a BOM and report its component count."""
    path.write_text(bom.to_json())
    _say(f"    {path.name} — {len(bom.components)} {label}")


def _generate_python(
    repo_root: Path, out_dir: Path, work: Path, with_dev: bool
) -> None:
    """Generate every Python BOM, then backfill license metadata."""
    _say(f"--> python runtime ({len(python_deps.SERVICE_PACKAGES)} packages, --no-dev)")
    runtime_reqs = work / "runtime.txt"
    lines = python_deps.export_requirements(repo_root, python_deps.SERVICE_PACKAGES)
    runtime_reqs.write_text("\n".join(lines) + "\n")
    _say(f"    {len(lines)} distinct runtime packages")
    python_deps.run_cyclonedx(
        runtime_reqs,
        out_dir / "python-runtime.cdx.json",
        repo_root=repo_root,
        pyproject=repo_root / "pyproject.toml",
        main_component_type="application",
    )

    _say("--> python auxiliary images (spark, predictor)")
    for package in python_deps.AUX_PACKAGES:
        aux_reqs = work / f"{package}.txt"
        aux_lines = python_deps.export_requirements(repo_root, (package,))
        aux_reqs.write_text("\n".join(aux_lines) + "\n")
        _say(f"    {package}: {len(aux_lines)} packages")
        python_deps.run_cyclonedx(
            aux_reqs,
            out_dir / f"python-{package}.cdx.json",
            repo_root=repo_root,
        )

    predictor = repo_root / python_deps.PREDICTOR_REQUIREMENTS
    python_deps.run_cyclonedx(
        predictor, out_dir / "python-predictor.cdx.json", repo_root=repo_root
    )
    _say(f"    predictor: {python_deps.count_pinned(predictor)} packages")

    if with_dev:
        _say("--> python all groups (build-time surface)")
        all_reqs = work / "all.txt"
        all_lines = python_deps.export_requirements(repo_root, all_groups=True)
        all_reqs.write_text("\n".join(all_lines) + "\n")
        python_deps.run_cyclonedx(
            all_reqs, out_dir / "python-all.cdx.json", repo_root=repo_root
        )

    # cyclonedx-py's `requirements` mode has only name==version to work from, so
    # it emits no license data. Enrich from installed dist-info METADATA when a
    # synced .venv is present — license compliance is half of why this exists.
    _say("--> enriching python license metadata")
    installed = read_installed_licenses(repo_root / ".venv")
    if not installed:
        _warn("!!  no .venv found — python SBOMs will carry no license data.")
        _warn("!!  run `uv sync --all-packages --all-groups` first for full fidelity.")
        return

    for name in (
        "python-runtime",
        "python-all",
        "python-spark-iceberg",
        "python-predictor",
    ):
        path = out_dir / f"{name}.cdx.json"
        if not path.exists():
            continue
        enriched, total = python_deps.enrich_licenses(path, installed)
        _say(f"    {name}: {enriched}/{total} licenses resolved")


def _generate_npm(
    repo_root: Path, out_dir: Path, version: str, commit: str, timestamp: str
) -> None:
    """Generate the UI runtime and CDK toolchain BOMs."""
    _say("--> npm closures (ui runtime, cdk toolchain)")
    graph = npm_deps.LockfileGraph.from_path(repo_root / "package-lock.json")

    _write_bom(
        out_dir / "ui-runtime.cdx.json",
        npm_deps.build_bom(
            graph,
            list(npm_deps.UI_WORKSPACES),
            include_dev=False,
            name="fangorn-ui-runtime",
            description="Next.js UI runtime closure (npm, production only)",
            version=version,
            commit=commit,
            timestamp=timestamp,
        ),
        "packages",
    )
    # The CDK workspace's devDependencies were centralised to the repo root.
    # Include the root ("") as a dev root so the hoisted build toolchain
    # (aws-cdk, typescript, tsx, …) is still captured in this BOM.
    _write_bom(
        out_dir / "cdk.cdx.json",
        npm_deps.build_bom(
            graph,
            ["", *npm_deps.CDK_WORKSPACES],
            include_dev=True,
            name="fangorn-cdk",
            description="AWS CDK synth toolchain (npm, build-time)",
            version=version,
            commit=commit,
            timestamp=timestamp,
        ),
        "packages",
    )


def _scan_images(out_dir: Path) -> None:
    """Add OS-package layers by scanning locally built images with syft."""
    if not shutil.which("syft"):
        _warn("!!  --images requested but syft is not installed; skipping")
        return
    for image in IMAGE_SCAN_TARGETS:
        name = image.split(":", 1)[0]
        _say(f"--> syft {image} (OS + language packages)")
        output = out_dir / f"{name}-image.cdx.json"
        result = subprocess.run(
            ["syft", "scan", f"docker:{image}", "-o", f"cyclonedx-json={output}", "-q"],
            check=False,
        )
        if result.returncode != 0:
            _warn(f"!!  {image} not present locally; skipping")


def validate(out_dir: Path) -> list[str]:
    """Validate every generated BOM against the CycloneDX schema and floors.

    Args:
        out_dir: Directory holding the generated BOMs.

    Returns:
        Human-readable failure messages; empty when everything passed.
    """
    validator = JsonStrictValidator(SchemaVersion.V1_6)
    failures: list[str] = []

    for path in sorted(out_dir.glob("*.cdx.json")):
        error = validator.validate_str(path.read_text())
        if error is not None:
            failures.append(f"{path.name}: schema invalid — {error}")
            continue

        floor = MINIMUM_COMPONENTS.get(path.name)
        if floor is None:
            continue
        count = python_deps.count_components(path)
        if count < floor:
            failures.append(
                f"{path.name}: {count} components, expected at least {floor} — "
                "a collector is probably no longer matching what it parses"
            )

    return failures


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser."""
    parser = argparse.ArgumentParser(
        prog="fangorn-sbom",
        description=f"Generate CycloneDX {SPEC_VERSION} SBOMs for Fangorn.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="output directory (default: <repo>/sbom)",
    )
    parser.add_argument(
        "--with-dev",
        action="store_true",
        help="also emit python-all.cdx.json covering every dependency group",
    )
    parser.add_argument(
        "--images",
        action="store_true",
        help="scan locally built images with syft for OS-level packages",
    )
    parser.add_argument(
        "--no-validate",
        action="store_true",
        help="skip schema validation and component-count floors",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Generate the SBOMs.

    Returns:
        Process exit status: 0 on success, 1 when validation fails.
    """
    args = build_parser().parse_args(argv)

    repo_root = Path(
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )
    out_dir = args.out or repo_root / "sbom"
    out_dir.mkdir(parents=True, exist_ok=True)

    version = _resolve_version(repo_root)
    commit = _git(repo_root, "rev-parse", "HEAD")
    # Reproducible: the commit timestamp, never wall clock.
    timestamp = _git(repo_root, "show", "-s", "--format=%cI", "HEAD")

    _say(f"==> Fangorn SBOM {version} ({commit[:8]})")

    with tempfile.TemporaryDirectory(prefix="fangorn-sbom-") as tmp:
        _generate_python(repo_root, out_dir, Path(tmp), args.with_dev)

    _generate_npm(repo_root, out_dir, version, commit, timestamp)

    _say("--> container base images")
    _write_bom(
        out_dir / "containers.cdx.json",
        containers.build_bom(repo_root, version, commit, timestamp),
        "base images / pinned components",
    )

    if args.images:
        _scan_images(out_dir)

    _say("--> merging")
    merged, total = merge.build_bom(out_dir, version, commit, timestamp)
    (out_dir / "fangorn.cdx.json").write_text(merged.to_json())
    distinct = len(merged.components) - len(merge.PARTS)
    _say(
        f"    fangorn.cdx.json — {distinct} distinct components "
        f"({total} incl. cross-artifact duplicates)"
    )

    if not args.no_validate:
        _say("--> validating")
        failures = validate(out_dir)
        if failures:
            for failure in failures:
                _warn(f"!!  {failure}")
            return 1
        _say("    all BOMs valid")

    _say(f"\n==> Wrote to {out_dir}/")
    for path in sorted(out_dir.glob("*.cdx.json")):
        _say(f"    {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
