"""Roots must not import private ``fangorn.roots.geospatial.science`` modules.

Four ``spatial_analytics`` production modules used to import
``resolve_col``/``resolve_cols`` from a module called ``_util``. The
underscore says the module is free to change; the imports said it was not. Either
the name or the dependency had to give, and the dependency is the real one —
column resolution is part of the science package's public vocabulary.

This is the durable half of that fix, and it scans the contracts and every Roots
domain package rather than the one subpackage that happened to violate the rule.
The rename is a one-off; this test is what stops the next private import from
being added, and it fails naming the file, the line and the offending module so
the fix is obvious.

If this fails because the symbol you need has no public path, the fix is to
export it from ``fangorn.roots.geospatial.science``, not to reach past the
underscore.
"""

from __future__ import annotations

import ast
import pathlib

_REPO = pathlib.Path(__file__).resolve().parents[3]
#: The science library's import package.
_SCIENCE = "fangorn.roots.geospatial.science"
#: Every Roots package that may import the science library: the contracts
#: (``src/roots/fangorn/roots/core``) and each domain package
#: (``packages/roots/<domain>/fangorn/roots/<domain>``). The science library's
#: own distribution (``packages/roots/geospatial/science``) is not one of them.
_ROOTS_PACKAGES = [
    _REPO / "src/roots/fangorn/roots/core",
    *(
        project / "fangorn/roots" / project.name
        for project in sorted(_REPO.glob("packages/roots/*"))
        if (project / "pyproject.toml").is_file()
    ),
]


def _imported_modules(tree: ast.AST) -> list[tuple[str, int]]:
    """Every module named by an import statement, with its line number."""
    modules: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.append((node.module, node.lineno))
    return modules


def _science_imports() -> list[tuple[pathlib.Path, str, int]]:
    """All science-library imports across the Roots production tree."""
    found: list[tuple[pathlib.Path, str, int]] = []
    paths = sorted(p for package in _ROOTS_PACKAGES for p in package.rglob("*.py"))
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found.extend(
            (path, module, lineno)
            for module, lineno in _imported_modules(tree)
            if module == _SCIENCE or module.startswith(f"{_SCIENCE}.")
        )
    return found


def test_no_private_science_modules_are_imported():
    """A dotted part starting with ``_`` means reaching into private API."""
    violations = [
        f"{path.relative_to(_REPO)}:{lineno} imports {module}"
        for path, module, lineno in _science_imports()
        if any(part.startswith("_") for part in module.split("."))
    ]
    assert not violations, (
        f"Roots imports private {_SCIENCE} modules:\n  "
        + "\n  ".join(violations)
        + f"\nExport the symbol from {_SCIENCE} instead of importing past "
        "the underscore."
    )


def test_the_scan_actually_sees_the_dependency():
    """Guard the guard: a scan that finds nothing would pass for the wrong reason.

    Roots genuinely depends on the science library in many modules. If this drops
    to zero, the scanner has broken (wrong path, parse failure) rather than
    the dependency having disappeared.
    """
    assert len(_science_imports()) > 10


def test_every_roots_package_is_scanned():
    """Each scanned directory exists, so a moved package cannot drop out silently."""
    missing = [str(p.relative_to(_REPO)) for p in _ROOTS_PACKAGES if not p.is_dir()]
    assert not missing, f"Roots packages not found: {missing}"
    assert len(_ROOTS_PACKAGES) >= 6
