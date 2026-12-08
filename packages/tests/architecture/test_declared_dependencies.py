"""A package declares every third-party library its code imports.

A library reached only through someone else's requirements disappears the day
that requirement drops it, and the import fails at runtime in an image that
built cleanly. What a package may import is what its own ``pyproject.toml``
declares, plus what the first-party packages it declares declare in turn
(with the extras it asks for): those are part of the same repo and move with
it. A third party's transitive requirements never count.

Run with:
    uv run pytest packages/tests/architecture/test_declared_dependencies.py
"""

from __future__ import annotations

import ast
import sys
import tomllib
from functools import cache
from importlib.metadata import packages_distributions
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO_ROOT = Path(__file__).resolve().parents[3]

CHECKED = ("src/xylem",)
#: The namespace every first-party import package lives under.
NAMESPACE = "fangorn"


@cache
def _workspace() -> dict[str, Path]:
    """Every first-party distribution name -> the directory holding its pyproject."""
    found: dict[str, Path] = {}
    for pyproject in (
        *REPO_ROOT.glob("src/*/pyproject.toml"),
        *REPO_ROOT.glob("packages/**/pyproject.toml"),
    ):
        if "node_modules" in pyproject.parts:
            continue
        project = tomllib.loads(pyproject.read_text()).get("project")
        if project and project.get("name"):
            found[canonicalize_name(project["name"])] = pyproject.parent
    return found


def _requirements(home: Path, extras: frozenset[str]) -> list[Requirement]:
    project = tomllib.loads((home / "pyproject.toml").read_text())["project"]
    declared = [Requirement(r) for r in project.get("dependencies", [])]
    optional = project.get("optional-dependencies", {})
    for extra in extras:
        declared.extend(Requirement(r) for r in optional.get(extra, []))
    return declared


def _closure(home: Path) -> tuple[set[str], set[Path]]:
    """What ``home`` declares, directly or through first-party packages.

    Returns:
        The canonical names of the third-party distributions in the closure,
        and the directories of the first-party packages in it, ``home``
        included.
    """
    workspace = _workspace()
    third_party: set[str] = set()
    first_party: set[Path] = {home}
    seen: set[tuple[str, frozenset[str]]] = set()
    pending = [(home, frozenset())]
    while pending:
        package, extras = pending.pop()
        for requirement in _requirements(package, extras):
            name = canonicalize_name(requirement.name)
            if name not in workspace:
                third_party.add(name)
                continue
            key = (name, frozenset(requirement.extras))
            if key not in seen:
                seen.add(key)
                first_party.add(workspace[name])
                pending.append((workspace[name], frozenset(requirement.extras)))
    return third_party, first_party


def _shipped_packages(home: Path) -> set[str]:
    """Dotted names of the import packages ``home`` ships.

    Read from its setuptools ``include`` patterns (``fangorn.xylem*`` ships
    ``fangorn.xylem``); a project without them ships its top-level regular
    packages.
    """
    data = tomllib.loads((home / "pyproject.toml").read_text())
    find = data.get("tool", {}).get("setuptools", {}).get("packages", {})
    include = find.get("find", {}).get("include") if isinstance(find, dict) else None
    if include:
        return {pattern.rstrip("*") for pattern in include}
    return {
        p.name for p in home.iterdir() if p.is_dir() and (p / "__init__.py").is_file()
    }


def _importable(home: Path) -> tuple[set[str], set[str]]:
    """What ``home`` may import beyond the standard library.

    Returns:
        The top-level modules its third-party closure provides, and the dotted
        first-party packages its first-party closure ships, ``home``'s own
        included. ``fangorn`` is never a third-party top: it is the namespace
        every first-party distribution shares.
    """
    third_party, first_party = _closure(home)
    provided = {
        module
        for module, dists in packages_distributions().items()
        if third_party & {canonicalize_name(d) for d in dists}
    } - {NAMESPACE}
    ours = {name for package in first_party for name in _shipped_packages(package)}
    return provided, ours


def _covered(module: str, provided: set[str], ours: set[str]) -> bool:
    """Whether ``module`` lies in a shipped first-party package or a provided top."""
    if any(module == p or module.startswith(p + ".") for p in ours):
        return True
    return module.split(".")[0] in provided


def _imported(path: Path) -> list[tuple[str, int]]:
    """Absolute modules (full dotted names) imported in a file, with their lines."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((a.name, node.lineno) for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.append((node.module, node.lineno))
    return found


def _production_sources(home: Path) -> list[Path]:
    return [
        p
        for p in home.rglob("*.py")
        if "tests" not in p.relative_to(home).parts and ".venv" not in p.parts
    ]


def _undeclared(home: Path, root: Path) -> list[str]:
    """Each import in ``home`` that its declared closure does not provide."""
    provided, ours = _importable(home)
    return sorted(
        f"{path.relative_to(root)}:{line} imports {module}"
        for path in _production_sources(home)
        for module, line in _imported(path)
        if module.split(".")[0] not in sys.stdlib_module_names
        and not _covered(module, provided, ours)
    )


def _package(root: Path, dependencies: list[str], source: str) -> Path:
    """A first-party-shaped project shipping ``fangorn.pkg`` (no namespace init)."""
    home = root / "pkg"
    (home / "fangorn" / "pkg").mkdir(parents=True)
    (home / "fangorn" / "pkg" / "__init__.py").write_text("")
    (home / "fangorn" / "pkg" / "module.py").write_text(source)
    (home / "pyproject.toml").write_text(
        f'[project]\nname = "fangorn-pkg"\ndependencies = {dependencies!r}\n'
        '[tool.setuptools.packages.find]\ninclude = ["fangorn.pkg*"]\n'
    )
    return home


class TestAPackageDeclaresWhatItImports:
    """Every third-party import is in the package's own declared closure."""

    @pytest.mark.parametrize("package", CHECKED)
    def test_no_import_rides_on_a_third_partys_requirements(self, package: str):
        undeclared = _undeclared(REPO_ROOT / package, REPO_ROOT)
        assert not undeclared, (
            f"{package} imports libraries it does not declare; add each to its "
            "pyproject.toml dependencies:\n" + "\n".join(undeclared)
        )


class TestAnUndeclaredImportFailsTheCheck:
    """The check names every import the package's own declarations don't cover."""

    def test_an_import_nothing_declares_is_named_with_its_line(self, tmp_path: Path):
        home = _package(tmp_path, [], "import json\n\nimport shapely\n")
        assert _undeclared(home, tmp_path) == [
            "pkg/fangorn/pkg/module.py:3 imports shapely"
        ]

    def test_a_third_partys_own_requirement_does_not_count(self, tmp_path: Path):
        home = _package(tmp_path, ["geopandas"], "import geopandas\nimport shapely\n")
        assert _undeclared(home, tmp_path) == [
            "pkg/fangorn/pkg/module.py:2 imports shapely"
        ]

    def test_an_undeclared_first_party_package_is_named(self, tmp_path: Path):
        home = _package(tmp_path, ["fangorn-heartwood"], "import fangorn.roots.core\n")
        assert _undeclared(home, tmp_path) == [
            "pkg/fangorn/pkg/module.py:1 imports fangorn.roots.core"
        ]

    def test_a_declared_first_partys_declarations_count(self, tmp_path: Path):
        home = _package(
            tmp_path,
            ["fangorn-heartwood"],
            "import fangorn.heartwood\nimport pydantic\n",
        )
        assert _undeclared(home, tmp_path) == []

    def test_an_extra_asked_for_counts(self, tmp_path: Path):
        home = _package(tmp_path, ["fangorn-heartwood[duckdb]"], "import duckdb\n")
        assert _undeclared(home, tmp_path) == []

    def test_an_extra_not_asked_for_does_not_count(self, tmp_path: Path):
        home = _package(
            tmp_path, ["fangorn-heartwood"], "import fangorn.heartwood\nimport duckdb\n"
        )
        assert _undeclared(home, tmp_path) == [
            "pkg/fangorn/pkg/module.py:2 imports duckdb"
        ]

    def test_tests_are_not_checked(self, tmp_path: Path):
        home = _package(tmp_path, [], "")
        (home / "tests").mkdir()
        (home / "tests" / "test_module.py").write_text("import shapely\n")
        assert _undeclared(home, tmp_path) == []

    def test_the_namespace_alone_is_not_first_party(self, tmp_path: Path):
        home = _package(tmp_path, ["fangorn-heartwood"], "import fangorn\n")
        assert _undeclared(home, tmp_path) == [
            "pkg/fangorn/pkg/module.py:1 imports fangorn"
        ]

    def test_a_package_prefix_matches_whole_components(self, tmp_path: Path):
        home = _package(tmp_path, ["fangorn-heartwood"], "import fangorn.heartwoods\n")
        assert _undeclared(home, tmp_path) == [
            "pkg/fangorn/pkg/module.py:1 imports fangorn.heartwoods"
        ]


class TestTheCheckSeesTheRealPackage:
    """Guard against a vacuous pass if the layout changes."""

    @pytest.mark.parametrize("package", CHECKED)
    def test_it_ships_one_namespaced_package(self, package: str):
        name = Path(package).name
        assert _shipped_packages(REPO_ROOT / package) == {f"{NAMESPACE}.{name}"}

    @pytest.mark.parametrize("package", CHECKED)
    def test_it_scans_first_party_imports(self, package: str):
        modules = {
            module
            for path in _production_sources(REPO_ROOT / package)
            for module, _ in _imported(path)
        }
        assert len(_production_sources(REPO_ROOT / package)) > 50
        assert any(m.startswith(f"{NAMESPACE}.heartwood.") for m in modules)
