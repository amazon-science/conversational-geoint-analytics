"""A FROM line can read only the ARGs declared before the first FROM.

An ARG declared after a FROM belongs to that stage, so a later FROM that names
it gets an empty value and the build dies on `invalid reference format`.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_dockerfile_base_args.py
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
_ARG = re.compile(r"^ARG\s+([A-Za-z_][A-Za-z0-9_]*)")
_FROM = re.compile(r"^FROM\s+(.*)$", re.I)
_REF = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")


def _dockerfiles() -> list[Path]:
    out = subprocess.run(  # nosec B603 B607
        ["git", "ls-files", "*Dockerfile*"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [REPO / line for line in out.splitlines()]


def unscoped_from_args(text: str) -> list[str]:
    """The ARGs a FROM line names that no ARG before the first FROM declares."""
    declared: set[str] = set()
    seen_from = False
    missing = []
    for line in text.splitlines():
        line = line.strip()
        if not seen_from and (arg := _ARG.match(line)):
            declared.add(arg.group(1))
        if base := _FROM.match(line):
            seen_from = True
            missing += [n for n in _REF.findall(base.group(1)) if n not in declared]
    return missing


class TestTheFromLinesArgs:
    def test_an_arg_declared_after_the_first_from_is_caught(self):
        text = "ARG A=1\nFROM a:${A} AS a\nARG B=2\nFROM b:${B} AS b\nFROM c:$B AS c\n"
        assert unscoped_from_args(text) == ["B", "B"]

    def test_the_repository_has_dockerfiles(self):
        assert any(p.parts[-2:] == ("dev", "Dockerfile") for p in _dockerfiles())

    @pytest.mark.parametrize(
        "dockerfile", _dockerfiles(), ids=lambda p: str(p.relative_to(REPO))
    )
    def test_every_from_line_reads_a_global_arg(self, dockerfile: Path):
        assert unscoped_from_args(dockerfile.read_text()) == []
