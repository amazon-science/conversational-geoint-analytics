"""Every test in the tree is collected.

A test that never runs looks like coverage and isn't. Each check below closes a
way that has happened, or can, while the suite stays green:

1. **pytest won't collect the file.** ``python_files = ["test_*.py"]``, so
   ``helpers_test.py`` full of ``test_*`` functions runs nothing.
2. **A later definition shadows a test.** Two ``def test_x`` in one scope: only
   the last is collected, silently.
3. **A ``Test*`` class defines ``__init__``.** pytest skips collecting the class
   with only a warning.

All checks are static (AST), so they need no cluster or DB.

Run with:
    uv run pytest packages/tests/architecture/
"""

from __future__ import annotations

import ast
import os
from functools import cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
# Pruned while walking. Not every dot-dir: .agents/ holds tests.
SKIPPED_DIRS = {
    ".git",
    ".venv",
    ".next",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
}
NOT_TEST_MODULES = {"conftest.py", "__init__.py"}


@cache
def _test_modules() -> tuple[Path, ...]:
    """Every Python file under a ``tests`` directory or ``packages/tests``."""
    found = []
    for root, dirs, files in os.walk(REPO_ROOT):
        dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS]
        if "tests" not in Path(root).relative_to(REPO_ROOT).parts:
            continue
        found += [
            Path(root, name)
            for name in files
            if name.endswith(".py") and name not in NOT_TEST_MODULES
        ]
    return tuple(sorted(found))


@cache
def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text())


def _is_test(node: ast.AST) -> bool:
    return (
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test")
        and not any("fixture" in ast.unparse(d) for d in node.decorator_list)
    )


def _scopes(tree: ast.Module) -> list[list[ast.stmt]]:
    """Module body plus each top-level class body — where pytest collects."""
    return [tree.body] + [n.body for n in tree.body if isinstance(n, ast.ClassDef)]


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def test_test_functions_live_in_collectable_files():
    misnamed = [
        _rel(path)
        for path in _test_modules()
        if not path.name.startswith("test_")
        and any(_is_test(n) for s in _scopes(_parse(path)) for n in s)
    ]
    assert misnamed == [], "pytest only collects test_*.py; rename these"


def test_no_test_is_shadowed_by_a_later_definition():
    shadowed = []
    for path in _test_modules():
        for scope in _scopes(_parse(path)):
            seen: dict[str, int] = {}
            for node in scope:
                if not _is_test(node):
                    continue
                if node.name in seen:
                    shadowed.append(f"{_rel(path)}:{seen[node.name]} {node.name}")
                seen[node.name] = node.lineno
    assert shadowed == [], "only the last definition runs; rename the others"


def test_no_test_class_defines_init():
    uncollected = [
        f"{_rel(path)}:{node.lineno} {node.name}"
        for path in _test_modules()
        for node in _parse(path).body
        if isinstance(node, ast.ClassDef)
        and node.name.startswith("Test")
        and any(
            isinstance(m, ast.FunctionDef) and m.name == "__init__" for m in node.body
        )
        and any(_is_test(m) for m in node.body)
    ]
    assert uncollected == [], "pytest won't collect a Test class with __init__"


def test_the_scan_sees_the_whole_tree():
    """Sentinel: a discovery bug must fail loudly, not pass on an empty list."""
    modules = {_rel(p) for p in _test_modules()}
    assert "packages/tests/architecture/test_tests_run.py" in modules
    assert any(m.startswith("src/xylem/tests/") for m in modules)
