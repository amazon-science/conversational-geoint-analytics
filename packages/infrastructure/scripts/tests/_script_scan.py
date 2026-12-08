"""Shared walk over the deploy scripts for the region/partition literal guards.

:mod:`test_no_region_literals` and :mod:`test_no_partition_literals` scan the
same files for a literal in fallback position; only the pattern differs. The
walk lives here so the two guards cannot silently disagree about what they
cover — a prune-dir or extension added to one would otherwise not apply to the
other.

The scope is the deploy scripts under ``packages/infrastructure/scripts/`` —
the acceptance criterion is coverage of that section, not a repo-wide coupling
that drifts as the tree grows. Other areas that want the same guarantee (CDK,
for example) should carry their own test rather than widen this walk.

Test-case files (``test_*.py``, ``*.test.ts``, ``conftest.py``) are skipped by
name so the guards' own literal fixtures do not count as offenders.

It also carries :func:`extract_function`, which several suites use to run a
function out of a shipped script rather than a paraphrase of it. That belongs
here for the same reason the walk does: it is the one piece of machinery those
suites agree on, so a fix to it (braces inside a single-quoted string or a
heredoc, which the counter miscounts) must not have to land in several copies.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]

EXTENSIONS = frozenset({
    ".sh",
    ".yaml",
    ".yml",
    ".tpl",
    ".ts",
    ".tsx",
    ".cjs",
    ".js",
    ".mjs",
    ".py",
})

# Never walked: generated and cache trees.
PRUNE_DIRS = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
})


def extract_function(script: Path, name: str) -> str:
    """The body of shell function `name` in `script`, braces balanced.

    Lets a test drive the shipped function instead of a copy of it. These scripts
    call `main "$@"` at the bottom, so they cannot simply be sourced.
    """
    text = script.read_text()
    start = text.index(f"{name}() {{")
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    raise AssertionError(f"unbalanced braces extracting {name} from {script.name}")


def _is_test_file(name: str) -> bool:
    return (
        name.startswith("test_")
        or name.endswith((
            "_test.py",
            ".test.ts",
            ".test.tsx",
            ".test.js",
            ".spec.ts",
            ".spec.tsx",
        ))
        or name == "conftest.py"
    )


def candidates() -> list[Path]:
    files: list[Path] = []
    for root, dirs, names in os.walk(SCRIPTS):
        dirs[:] = [d for d in dirs if d not in PRUNE_DIRS]
        for name in names:
            if Path(name).suffix not in EXTENSIONS or _is_test_file(name):
                continue
            files.append(Path(root) / name)
    return files


def offenders(pattern: re.Pattern[str]) -> list[str]:
    hits: list[str] = []
    for path in candidates():
        try:
            text = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        lines = text.splitlines()
        for match in pattern.finditer(text):
            number = text.count("\n", 0, match.start()) + 1
            line = lines[number - 1] if number - 1 < len(lines) else ""
            if line.lstrip().startswith(("#", "//", "*")):
                continue
            hits.append(f"{path.relative_to(SCRIPTS)}:{number}: {line.strip()}")
    return hits
