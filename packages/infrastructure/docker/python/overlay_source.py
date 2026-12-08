"""Build the platform's wheels from new source and install them over a shipped
fangorn-python image, offline.

Usage: python overlay_source.py <new tree> <shipped image's rebuild stamp>

See docs/deployment/build-from-source.md (Rebuilding on the shipped image).
"""

from __future__ import annotations

import configparser
import email
import importlib.metadata
import shutil
import subprocess  # nosec B404
import sys
import sysconfig
import tempfile
import tomllib
import zipfile
from pathlib import Path

try:
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.utils import canonicalize_name

    HAS_PACKAGING = True
except ImportError:
    HAS_PACKAGING = False

APP = Path("/app")
SITE = Path(sysconfig.get_paths()["purelib"])
STAMP = "packages/infrastructure/scripts/rebuild-stamp.sh"
FULL_BUILD = "docs/deployment/build-from-source.md"
BUILD_OUTPUT = ("build", "dist")
#: Where the platform's projects live: the services under src/, and the Roots
#: domain packages (one nested: fangorn.roots.geospatial.science inside the geospatial domain).
PROJECT_GLOBS = (
    "src/*/pyproject.toml",
    "packages/roots/*/pyproject.toml",
    "packages/roots/*/*/pyproject.toml",
)
PREDICTOR_SOURCES = (
    "packages/roots/geospatial/science",
    "packages/roots/mlops/fangorn/roots/mlops/predictor",
)


def _stamp(new: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # nosec B603 B607
        ["sh", str(new / STAMP), *args], capture_output=True, text=True, check=False
    )


def stamp_problems(new: Path, shipped: str) -> list[str]:
    """Why the new tree's rebuild stamp doesn't match the shipped image's."""
    if not shipped:
        return ["the shipped image has no fangorn.rebuild-stamp label"]
    stamp = _stamp(new, "python", str(new))
    if stamp.returncode != 0:
        return [f"its rebuild stamp can't be computed: {stamp.stderr.strip()}"]
    if stamp.stdout.strip() == shipped:
        return []
    inputs = ", ".join(_stamp(new, "--inputs", "python").stdout.split())
    return [f"one of these differs from the shipped image's: {inputs}"]


def _toml(path: Path) -> dict:
    return tomllib.loads(path.read_text())


def _unmet(specs: list[str], rel: str) -> list[str]:
    """The build requirements the image's own packages don't meet."""
    problems = []
    for spec in specs:
        requirement = Requirement(spec)
        try:
            version = importlib.metadata.version(requirement.name)
        except importlib.metadata.PackageNotFoundError:
            problems.append(f"{rel} needs {spec} to build; the image has none")
            continue
        if not requirement.specifier.contains(version, prereleases=True):
            problems.append(
                f"{rel} needs {spec} to build; the image has {requirement.name} "
                f"{version}"
            )
    return problems


def _build_system_problems(pyproject: Path, rel: str) -> list[str]:
    system = _toml(pyproject).get("build-system", {})
    backend = system.get("build-backend")
    if backend != "setuptools.build_meta":
        return [f"{rel} builds with {backend}, not setuptools.build_meta"]
    return _unmet(system.get("requires", []), rel)


def predictor_problems(new: Path, base: Path = APP) -> list[str]:
    """The predictor image runs this code too and keeps its own tag, so a change
    here would make serving differ from training."""
    problems = []
    for tree in PREDICTOR_SOURCES:
        changed, shipped = _tree_files(new / tree), _tree_files(base / tree)
        paths = sorted(
            path
            for path in changed.keys() | shipped.keys()
            if changed.get(path) != shipped.get(path)
        )
        if paths:
            problems.append(
                f"{tree} differs from the shipped image's "
                f"({', '.join(f'{tree}/{path}' for path in paths)}); the predictor "
                "image runs it too, so it needs the full build"
            )
    return problems


def _tree_files(root: Path) -> dict[str, bytes]:
    if not root.is_dir():
        return {}
    leftovers = {root / name for name in BUILD_OUTPUT} | set(root.glob("*.egg-info"))
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and "__pycache__" not in path.parts
        and not any(path.is_relative_to(leftover) for leftover in leftovers)
    }


def projects(root: Path) -> list[str]:
    """Each platform project's directory, relative to ``root``."""
    return sorted(
        str(p.parent.relative_to(root))
        for pattern in PROJECT_GLOBS
        for p in root.glob(pattern)
    )


def source_problems(new: Path, base: Path = APP) -> list[str]:
    """Why the new tree's projects can't be built and installed over the image's."""
    shipped = set(projects(base))
    present = set(projects(new))
    problems = [
        f"{name} is a package the image lacks" for name in sorted(present - shipped)
    ]
    problems += [
        f"{name} is gone from the new source" for name in sorted(shipped - present)
    ]
    common = sorted(shipped & present)
    for rel in ["pyproject.toml", *(f"{name}/pyproject.toml" for name in common)]:
        old = _toml(base / rel).get("tool", {}).get("uv", {})
        changed = _toml(new / rel).get("tool", {}).get("uv", {})
        problems += [
            f"{rel} changes [tool.uv.{key}]"
            for key in ("sources", "workspace")
            if old.get(key) != changed.get(key)
        ]
    for name in common:
        rel = f"{name}/pyproject.toml"
        problems += _build_system_problems(new / rel, rel)
    constraints = _toml(new / "pyproject.toml").get("tool", {}).get("uv", {})
    problems += _unmet(
        constraints.get("build-constraint-dependencies", []), "pyproject.toml"
    )
    return problems


def build_wheel(source: Path, work: Path) -> Path:
    """Build a project's wheel from a clean copy of its source, with no network
    and the image's own setuptools."""
    tree = work / "src" / source.name
    shutil.copytree(source, tree, ignore=shutil.ignore_patterns("__pycache__"))
    for leftover in [*(tree / name for name in BUILD_OUTPUT), *tree.glob("*.egg-info")]:
        shutil.rmtree(leftover, ignore_errors=True)
    out = work / "wheels" / source.name
    out.mkdir(parents=True)
    result = subprocess.run(  # nosec B603
        [
            sys.executable,
            "-c",
            "import sys; from setuptools import build_meta; "
            "build_meta.build_wheel(sys.argv[1])",
            str(out),
        ],
        cwd=tree,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"Building the {source.name} wheel failed:\n{result.stdout}{result.stderr}"
        )
    (wheel,) = out.glob("*.whl")
    return wheel


def _dist_info(names: list[str]) -> str:
    return next(n.split("/")[0] for n in names if n.endswith(".dist-info/METADATA"))


def _requirements(metadata: str) -> dict:
    message = email.message_from_string(metadata)
    return {
        "Name": canonicalize_name(message["Name"] or ""),
        "Requires-Dist": {
            Requirement(r) for r in message.get_all("Requires-Dist") or []
        },
        "Provides-Extra": {
            canonicalize_name(extra)
            for extra in message.get_all("Provides-Extra") or []
        },
        "Requires-Python": SpecifierSet(message["Requires-Python"] or ""),
    }


def _entry_points(text: str) -> dict:
    parser = configparser.ConfigParser(delimiters=("=",), interpolation=None)
    parser.optionxform = str
    parser.read_string(text)
    return {section: dict(parser[section]) for section in parser.sections()}


def wheel_problems(
    project: str, wheel: Path, dist: importlib.metadata.Distribution
) -> list[str]:
    """Why a built wheel needs more than the installed distribution it replaces."""
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        info = _dist_info(names)
        metadata = archive.read(f"{info}/METADATA").decode()
        entry_points = f"{info}/entry_points.txt"
        built_entry_points = (
            archive.read(entry_points).decode() if entry_points in names else ""
        )
    problems = []
    if _requirements(metadata) != _requirements(dist.read_text("METADATA") or ""):
        problems.append(
            f"{project} changes its name, dependencies, extras or Python version"
        )
    if _entry_points(built_entry_points) != _entry_points(
        dist.read_text("entry_points.txt") or ""
    ):
        problems.append(f"{project} changes its console scripts or entry points")
    return problems


def _installed(name: str, site: Path) -> importlib.metadata.Distribution:
    found = list(importlib.metadata.distributions(name=name, path=[str(site)]))
    if not found:
        raise SystemExit(f"{name} is not installed in the image")
    return found[0]


def install(wheels: list[Path], python: str) -> None:
    """Reinstall the wheels with pip, which removes each old distribution as its
    RECORD lists it and writes the new RECORD."""
    subprocess.run(  # nosec B603
        [
            *(python, "-m", "pip", "install", "--no-deps", "--no-index"),
            *("--no-build-isolation", "--force-reinstall", "--no-compile"),
            "--disable-pip-version-check",
            *map(str, wheels),
        ],
        check=True,
    )


def rebuild(
    new: Path,
    shipped: str,
    base: Path = APP,
    site: Path = SITE,
    python: str = sys.executable,
) -> list[str]:
    """Install the new tree's wheels over the image, or return why it can't."""
    if not HAS_PACKAGING:
        return ["the image's Python has no packaging module, which the rebuild needs"]
    problems = (
        stamp_problems(new, shipped)
        + source_problems(new, base)
        + predictor_problems(new, base)
    )
    if problems:
        return problems
    names = {
        project: _toml(base / project / "pyproject.toml")["project"]["name"]
        for project in projects(base)
    }
    with tempfile.TemporaryDirectory() as work:
        wheels = []
        for project, name in names.items():
            wheel = build_wheel(new / project, Path(work))
            problems += wheel_problems(project, wheel, _installed(name, site))
            wheels.append(wheel)
        if problems:
            return problems
        install(wheels, python)
    # Outermost first, so a nested project (fangorn.roots.geospatial.science) is copied after the
    # project that contains it and is not deleted with it.
    for project in sorted(names, key=len):
        shutil.rmtree(base / project)
        shutil.copytree(
            new / project,
            base / project,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    return []


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    problems = rebuild(Path(argv[1]), argv[2])
    if not problems:
        return 0
    print(
        "\n".join([
            "Can't rebuild on top of the shipped image:",
            *(f"  - {problem}" for problem in problems),
            "These changes need the full image build, against your package "
            f"mirrors. See {FULL_BUILD}.",
        ]),
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
