"""The ``fangorn`` namespace is laid out as one distribution per package.

Every first-party Python package lives under the PEP 420 namespace ``fangorn``
(docs/adrs/2026/q4/fangorn-namespace-packages.md). Two things keep that working:

- **No ``__init__.py`` at a namespace level** (``fangorn/``, ``fangorn/roots/``,
  ``fangorn/roots/<domain>/``). One stray file turns the level into a regular
  package and hides every other distribution contributing to it, with no error:
  ``fangorn/roots/geospatial/__init__.py`` would make the science library
  unimportable.
- **Distribution, directory and import package agree one-to-one.** Each
  workspace member ships exactly one ``fangorn.*`` package, named after it
  (``fangorn-roots-geospatial-science`` ships
  ``fangorn.roots.geospatial.science``), from ``<member>/<package as dirs>``, and
  holds nothing else in the namespace.
"""

from __future__ import annotations

import pathlib
import tomllib

_REPO = pathlib.Path(__file__).resolve().parents[3]
_NAMESPACE = "fangorn"
#: The Roots contracts: the one regular package directly under ``fangorn.roots``.
_ROOTS_CORE = "fangorn.roots.core"


def _members() -> list[pathlib.Path]:
    """Workspace members holding first-party packages.

    Those under ``src/`` and ``packages/roots/``.
    """
    workspace = tomllib.loads((_REPO / "pyproject.toml").read_text())["tool"]["uv"]
    return sorted(
        _REPO / member
        for member in workspace["workspace"]["members"]
        if member.startswith(("src/", "packages/roots/"))
    )


def _project(member: pathlib.Path) -> dict:
    return tomllib.loads((member / "pyproject.toml").read_text())


def _includes(member: pathlib.Path) -> list[str]:
    """The member's setuptools ``include`` patterns, without the trailing ``*``."""
    find = _project(member)["tool"]["setuptools"]["packages"]["find"]
    return [pattern.rstrip("*") for pattern in find["include"]]


def _as_dir(member: pathlib.Path, package: str) -> pathlib.Path:
    return member.joinpath(*package.split("."))


def _namespace_levels() -> set[str]:
    """Every dotted package that must stay a namespace.

    The proper prefixes of each shipped package (``fangorn``, ``fangorn.roots``,
    ``fangorn.roots.geospatial`` for the science library), and every
    ``fangorn.roots.<domain>``: a domain may gain a science library at any time.
    """
    levels: set[str] = set()
    for member in _members():
        for package in _includes(member):
            parts = package.split(".")
            levels |= {".".join(parts[:n]) for n in range(1, len(parts))}
            if package.startswith("fangorn.roots.") and package != _ROOTS_CORE:
                levels.add(".".join(parts[:3]))
    return levels


class TestNoInitAtANamespaceLevel:
    def test_no_namespace_level_has_an_init(self) -> None:
        stray = sorted(
            str((_as_dir(member, level) / "__init__.py").relative_to(_REPO))
            for member in _members()
            for level in _namespace_levels()
            if (_as_dir(member, level) / "__init__.py").exists()
        )
        assert not stray, (
            "an __init__.py at a namespace level hides every other distribution "
            f"contributing to it; delete: {stray}"
        )

    def test_the_levels_are_the_namespace(self) -> None:
        """Guard the guard: the levels checked are the ones the ADR names."""
        levels = _namespace_levels()
        assert {"fangorn", "fangorn.roots", "fangorn.roots.geospatial"} <= levels
        assert {
            f"fangorn.roots.{d}"
            for d in ("platform", "connectors", "text", "geospatial", "mlops")
        } <= levels
        assert _ROOTS_CORE not in levels

    def test_the_levels_exist_on_disk(self) -> None:
        """Every member has a ``fangorn/`` directory, so the check above looks."""
        assert all((member / _NAMESPACE).is_dir() for member in _members())
        roots = [m for m in _members() if (m / _NAMESPACE / "roots").is_dir()]
        assert len(roots) >= 7


class TestOneDistributionOnePackage:
    def test_members_are_discovered(self) -> None:
        names = {_project(m)["project"]["name"] for m in _members()}
        assert {
            "fangorn-heartwood",
            "fangorn-warden",
            "fangorn-xylem",
            "fangorn-entmoot",
            "fangorn-roots-core",
            "fangorn-roots-geospatial-science",
        } <= names
        assert len(names) == len(_members()) >= 11

    def test_each_member_ships_one_fangorn_package(self) -> None:
        wrong = {
            str(member.relative_to(_REPO)): _includes(member)
            for member in _members()
            if len(_includes(member)) != 1
            or not _includes(member)[0].startswith(f"{_NAMESPACE}.")
        }
        assert not wrong, f"each member includes exactly one fangorn.* package: {wrong}"

    def test_the_package_is_on_disk_where_the_member_ships_it(self) -> None:
        missing = sorted(
            str(_as_dir(member, package).relative_to(_REPO))
            for member in _members()
            for package in _includes(member)
            if not _as_dir(member, package).is_dir()
        )
        assert not missing, f"include patterns name no directory: {missing}"

    def test_the_distribution_is_named_after_its_package(self) -> None:
        wrong = {
            _project(member)["project"]["name"]: package
            for member in _members()
            for package in _includes(member)
            if _project(member)["project"]["name"] != package.replace(".", "-")
        }
        assert not wrong, f"name each distribution after its package: {wrong}"

    def test_no_package_is_shipped_twice(self) -> None:
        packages = [p for member in _members() for p in _includes(member)]
        assert len(packages) == len(set(packages))

    def test_a_member_holds_nothing_else_in_the_namespace(self) -> None:
        """Each namespace level holds only the next level towards the package.

        A module at ``src/xylem/fangorn/`` or a second package beside
        ``fangorn/xylem/`` would ship with no distribution owning it.
        """
        extra = []
        for member in _members():
            (package,) = _includes(member)
            parts = package.split(".")
            for depth in range(1, len(parts)):
                level = member.joinpath(*parts[:depth])
                extra += [
                    str(child.relative_to(_REPO))
                    for child in level.iterdir()
                    if child.name not in (parts[depth], "__pycache__")
                ]
        assert not extra, f"outside the member's own package: {sorted(extra)}"
