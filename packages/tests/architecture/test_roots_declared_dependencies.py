"""Every Roots package declares exactly the distributions its code imports.

Roots used to be one distribution with one dependency list, the union of what
any server needed, so nothing said which server needed what. Each package now
lists its own (docs/adrs/2026/q4/roots-domain-packages.md), and this keeps the
lists honest in both directions:

- an import whose distribution the package does not declare fails — the package
  would work only because a sibling in the shared venv installed it;
- a declared distribution nothing imports fails — the list would drift back
  into a union.

Distributions needed at runtime without an import (database drivers loaded by
DSN, libraries agent-written training code imports) are named in
``_RUNTIME_ONLY`` with the reason; nothing else is exempt. Test code is not
scanned: test-only dependencies come from the workspace's ``test`` group.
"""

from __future__ import annotations

import ast
import pathlib
import sys
import tomllib
from functools import cache
from importlib.metadata import packages_distributions

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

_REPO = pathlib.Path(__file__).resolve().parents[3]

#: Each Roots project directory (its ``pyproject.toml`` lives there).
_PROJECTS = sorted([
    _REPO / "src/roots",
    _REPO / "packages/roots/geospatial/science",
    *(p.parent for p in _REPO.glob("packages/roots/*/pyproject.toml")),
])

#: Declared but never imported — each needed at runtime by something else.
_RUNTIME_ONLY: dict[str, dict[str, str]] = {
    "fangorn-roots-core": {
        "psycopg": "PyIceberg's SqlCatalog loads it for a driverless postgresql:// DSN",
        "psycopg2-binary": "pyiceberg's sql-postgres extra still declares it",
    },
    "fangorn-roots-mlops": {
        "geopandas": "agent-written training code imports it (model-building skill)",
        "shapely": "agent-written training code imports it (model-building skill)",
        "pillow": "agent-written training code and PIL-backed models import it",
        "scipy": "agent-written training code imports it (model-building skill)",
        "xgboost": "training code, ScoreDataset and the predictor unpickle xgboost",
    },
}

#: The namespace every first-party import package lives under.
_NAMESPACE = "fangorn"


def _find(project: pathlib.Path) -> dict:
    """The project's ``[tool.setuptools.packages.find]`` table."""
    data = tomllib.loads((project / "pyproject.toml").read_text())
    return data["tool"]["setuptools"]["packages"]["find"]


def _package_dirs(project: pathlib.Path) -> tuple[list[pathlib.Path], list[str]]:
    """The import packages a project ships, and the subpackages it excludes.

    ``include = ["fangorn.roots.platform*"]`` ships the directory
    ``fangorn/roots/platform``; an exclude is returned as a relative path prefix.
    """
    find = _find(project)
    dirs = [
        project.joinpath(*pattern.rstrip("*").split(".")) for pattern in find["include"]
    ]
    missing = [str(d.relative_to(_REPO)) for d in dirs if not d.is_dir()]
    assert not missing, f"include patterns name no directory: {missing}"
    excluded = [p.rstrip("*").replace(".", "/") for p in find.get("exclude", [])]
    return dirs, excluded


@cache
def _first_party() -> dict[str, str]:
    """First-party import package -> the distribution that ships it.

    Read from every workspace member under ``src/`` and ``packages/roots/``, so a
    module maps to its distribution by its longest matching package prefix.
    """
    mapping: dict[str, str] = {}
    for pyproject in (
        *_REPO.glob("src/*/pyproject.toml"),
        *_REPO.glob("packages/roots/**/pyproject.toml"),
    ):
        name = canonicalize_name(
            tomllib.loads(pyproject.read_text())["project"]["name"]
        )
        for pattern in _find(pyproject.parent)["include"]:
            mapping[pattern.rstrip("*")] = name
    return mapping


def _first_party_provider(module: str) -> str | None:
    """The distribution shipping ``module``, by its longest package prefix."""
    parts = module.split(".")
    for length in range(len(parts), 0, -1):
        dist = _first_party().get(".".join(parts[:length]))
        if dist is not None:
            return dist
    return None


def _imported_modules(project: pathlib.Path) -> set[str]:
    """Full dotted names of the non-stdlib modules the shipped code imports.

    A module of the project's own distribution is left out; a module of a
    sibling distribution in the same namespace (the science library under
    ``fangorn.roots.geospatial``) is not.
    """
    dirs, excluded = _package_dirs(project)
    own, _ = _declared(project)
    modules: set[str] = set()
    for package in dirs:
        for path in package.rglob("*.py"):
            rel = path.relative_to(project).as_posix()
            if any(rel.startswith(e) for e in excluded):
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    modules.update(a.name for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    modules.add(node.module or "")
    return {
        m
        for m in modules - {"", "__future__"}
        if m.split(".")[0] not in sys.stdlib_module_names
        and _first_party_provider(m) != own
    }


def _declared(project: pathlib.Path) -> tuple[str, set[str]]:
    data = tomllib.loads((project / "pyproject.toml").read_text())["project"]
    names = {canonicalize_name(Requirement(r).name) for r in data["dependencies"]}
    return canonicalize_name(data["name"]), names


@cache
def _distributions() -> dict[str, list[str]]:
    return packages_distributions()


def _providers(module: str) -> set[str]:
    """Distributions that can provide the imported module ``module``.

    A ``fangorn.*`` module is first-party and resolves only by package prefix:
    ``packages_distributions()`` maps the namespace ``fangorn`` to every
    first-party distribution, so falling back to it would declare anything.
    """
    if module.split(".")[0] == _NAMESPACE:
        dist = _first_party_provider(module)
        return {dist} if dist else set()
    top = module.split(".")[0]
    return {canonicalize_name(d) for d in _distributions().get(top, [])}


@pytest.mark.parametrize("project", _PROJECTS, ids=lambda p: str(p.relative_to(_REPO)))
class TestDeclaredDependencies:
    def test_every_import_is_declared(self, project: pathlib.Path) -> None:
        name, declared = _declared(project)
        missing = {
            module: sorted(_providers(module)) or ["<not installed>"]
            for module in sorted(_imported_modules(project))
            if not _providers(module) & declared
        }
        assert not missing, (
            f"{name} imports distributions it does not declare in "
            f"{project.relative_to(_REPO)}/pyproject.toml: {missing}"
        )

    def test_every_declaration_is_imported(self, project: pathlib.Path) -> None:
        name, declared = _declared(project)
        used = set().union(*(_providers(t) for t in _imported_modules(project)))
        allowed = {canonicalize_name(n) for n in _RUNTIME_ONLY.get(name, {})}
        unused = sorted(declared - used - allowed)
        assert not unused, (
            f"{name} declares distributions its code never imports: {unused}. "
            "Remove them, or, if something needs them at runtime without an "
            "import, add them to _RUNTIME_ONLY with the reason."
        )


def test_projects_are_discovered() -> None:
    """Guard against a vacuous pass if the layout changes."""
    names = {_declared(p)[0] for p in _PROJECTS}
    assert {
        "fangorn-roots-core",
        "fangorn-roots-geospatial-science",
        "fangorn-roots-platform",
        "fangorn-roots-geospatial",
        "fangorn-roots-mlops",
    } <= names


def test_every_project_is_scanned() -> None:
    """Each project imports something, or its include pattern matched nothing."""
    assert all(_imported_modules(p) for p in _PROJECTS)


class TestFirstPartyModulesMapByLongestPrefix:
    def test_science_is_not_geospatial(self) -> None:
        assert (
            _first_party_provider("fangorn.roots.geospatial.science.stats")
            == "fangorn-roots-geospatial-science"
        )
        assert (
            _first_party_provider("fangorn.roots.geospatial.ogc.server")
            == "fangorn-roots-geospatial"
        )

    def test_the_namespace_alone_names_no_distribution(self) -> None:
        assert _providers("fangorn") == set()
        assert _providers("fangorn.roots") == set()
        assert _providers("fangorn.nonexistent.module") == set()

    def test_contracts_map_to_core(self) -> None:
        assert _providers("fangorn.roots.core.geometry") == {"fangorn-roots-core"}

    def test_geospatial_sees_its_science_import(self) -> None:
        project = _REPO / "packages/roots/geospatial"
        assert any(
            _providers(m) == {"fangorn-roots-geospatial-science"}
            for m in _imported_modules(project)
        )
