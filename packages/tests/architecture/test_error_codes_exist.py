"""Every ``ErrorCode.<NAME>`` the source references is a real member.

A missing member is an AttributeError at the moment the error is raised, so the
caller gets a crash in place of the error it was meant to see. No type checker
runs over the source in CI, so this scan is what catches one.

Run with:
    uv run pytest packages/tests/architecture/
"""

from __future__ import annotations

import ast
from pathlib import Path

from fangorn.heartwood.exceptions import ErrorCode

REPO_ROOT = Path(__file__).resolve().parents[3]
SOURCE_ROOTS = (REPO_ROOT / "src", REPO_ROOT / "packages/services")


def _references() -> list[tuple[str, int, str]]:
    found = []
    for root in SOURCE_ROOTS:
        for path in root.rglob("*.py"):
            if "/tests/" in path.as_posix():
                continue
            for node in ast.walk(ast.parse(path.read_text(), str(path))):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "ErrorCode"
                    and node.attr.isupper()
                ):
                    found.append((
                        path.relative_to(REPO_ROOT).as_posix(),
                        node.lineno,
                        node.attr,
                    ))
    return found


def test_every_referenced_error_code_exists() -> None:
    references = _references()
    members = set(ErrorCode.__members__)

    missing = [ref for ref in references if ref[2] not in members]

    assert references, "found no ErrorCode references; the scan is broken"
    assert missing == []
