"""Static guard: tests that list ``GET /datasets`` must read ``items``.

The listing returns a ``PaginatedResponse`` whose rows are under ``items``. A
test that reads ``data.get("datasets", [])`` instead always sees an empty list,
so a "dataset X is NOT listed" assertion passes whether or not the workspace
filter works — the test can never fail. Reading ``data["items"]`` directly
fails loudly with a ``KeyError`` if the shape ever changes, which is the point.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.static

INTEGRATION_ROOT = Path(__file__).parent
LISTING_SUFFIX = "/datasets"
STALE_KEY = "datasets"


def _python_files() -> list[Path]:
    return sorted(
        p for p in INTEGRATION_ROOT.rglob("*.py") if "__pycache__" not in p.parts
    )


def _trailing_literal(node: ast.expr) -> str | None:
    """The literal text a URL argument ends with, for f-strings and constants."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values:
        last = node.values[-1]
        if isinstance(last, ast.Constant) and isinstance(last.value, str):
            return last.value
    return None


def _lists_datasets(func: ast.AST) -> bool:
    """Whether ``func`` issues ``<client>.get(".../datasets", ...)``."""
    for node in ast.walk(func):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
        ):
            url = _trailing_literal(node.args[0])
            if url is not None and url.endswith(LISTING_SUFFIX):
                return True
    return False


def _stale_key_reads(func: ast.AST) -> list[int]:
    """Line numbers of ``x.get("datasets", ...)`` and ``x["datasets"]``."""
    lines: list[int] = []
    for node in ast.walk(func):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == STALE_KEY
        ):
            lines.append(node.lineno)
        elif (
            isinstance(node, ast.Subscript)
            and isinstance(node.slice, ast.Constant)
            and node.slice.value == STALE_KEY
        ):
            lines.append(node.lineno)
    return lines


def _offenders(source: str, name: str) -> list[str]:
    tree = ast.parse(source)
    found: list[str] = []
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not _lists_datasets(func):
            continue
        found.extend(f"{name}:{line} {func.name}" for line in _stale_key_reads(func))
    return found


class TestDatasetListingShape:
    def test_no_test_reads_a_datasets_key_from_the_listing(self) -> None:
        """``GET /datasets`` rows live under ``items``, never ``datasets``."""
        offenders: list[str] = []
        for path in _python_files():
            rel = str(path.relative_to(INTEGRATION_ROOT))
            offenders.extend(_offenders(path.read_text(), rel))
        assert not offenders, (
            "GET /datasets returns a PaginatedResponse; read data['items']. A "
            "'datasets' key is always absent, so the test sees an empty list and "
            "a not-listed assertion can never fail:\n  " + "\n  ".join(offenders)
        )

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            (
                "async def t(c, u):\n"
                "    data = (await c.get(f'{u}/datasets')).json()\n"
                "    return data.get('datasets', [])\n",
                1,
            ),
            (
                "async def t(c, u):\n"
                "    data = (await c.get(f'{u}/datasets')).json()\n"
                "    return data['datasets']\n",
                1,
            ),
            (
                "async def t(c, u):\n"
                "    data = (await c.get(f'{u}/datasets')).json()\n"
                "    return data['items']\n",
                0,
            ),
            # Not the listing route: an MCP tool payload may use 'datasets'.
            (
                "async def t(c, u):\n"
                "    data = (await c.get(f'{u}/datasets/abc')).json()\n"
                "    return data.get('datasets', [])\n",
                0,
            ),
        ],
    )
    def test_guard_detects_the_stale_key(self, source: str, expected: int) -> None:
        assert len(_offenders(source, "sample.py")) == expected
