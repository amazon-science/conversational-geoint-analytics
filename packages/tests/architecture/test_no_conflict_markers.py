"""No tracked file carries an unresolved merge-conflict marker.

A marker that survives a merge fails far from the file: ``<<<<<<<`` on its own
line makes a YAML front-matter block unparseable and a Go template unbalanced,
so the error is a skill failing to load at startup or ``helm template`` choking
on an unexpected ``{{end}}``. Skill files and the Makefile have reached a pushed
branch that way.

``git grep`` reads only tracked text files (``-I`` skips binaries), so scratch
files and vendored dependencies never fail the check. A marker is matched only
as git writes one, at the start of a line: ``=======`` alone is also a Markdown
heading underline, and ``<<<`` can sit inside a legitimate string. The pattern
uses POSIX character classes because ``git grep -E`` uses the platform's regex,
which on macOS has no ``\\s``.

Run with:
    uv run pytest packages/tests/architecture/
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

_MARKER = r"^(<{7,8}|>{7,8}|\|{7,8})[[:blank:]]|^={7,8}[[:blank:]]*$"


def _marked_lines(*options: str, cwd: Path = REPO_ROOT) -> list[str]:
    """``path:line:text`` for every conflict-marker line ``git grep`` finds.

    Raises:
        AssertionError: If ``git grep`` errors, rather than reporting no marker.
    """
    result = subprocess.run(  # nosec B603 B607
        ["git", "grep", "-nIE", *options, "-e", _MARKER],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode in (0, 1), result.stderr
    return result.stdout.splitlines()


class TestNoConflictMarkers:
    def test_no_tracked_file_carries_one(self) -> None:
        marked = _marked_lines()
        assert not marked, "unresolved merge-conflict markers:\n" + "\n".join(marked)

    def test_the_check_sees_every_marker_git_writes(self, tmp_path: Path) -> None:
        """An over-narrow pattern would pass the check above vacuously."""
        markers = (
            "<<<<<<< HEAD",
            "<<<<<<<< HEAD:path/to/file",
            ">>>>>>> origin/mainline",
            ">>>>>>>> origin/mainline:path/to/file",
            "||||||| merged common ancestors",
            "=======",
            "========",
        )
        for index, marker in enumerate(markers):
            (tmp_path / f"marked-{index}.txt").write_text(f"before\n{marker}\nafter\n")

        found = _marked_lines("--no-index", cwd=tmp_path)

        assert sorted(line.split(":")[0] for line in found) == sorted(
            f"marked-{index}.txt" for index in range(len(markers))
        )

    def test_the_check_leaves_lookalikes_alone(self, tmp_path: Path) -> None:
        (tmp_path / "benign.txt").write_text(
            "Heading\n=====\nbody\n"
            "a = b == c\n"
            'print("<<<<<<< done")\n'
            "value <= 7 and value >= 3\n"
            "shift = x >> 7\n"
            "=========\n"
            ">>>>>>>>>>\n"
        )

        assert _marked_lines("--no-index", cwd=tmp_path) == []
