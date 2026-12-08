"""Guard against MinIO references creeping back into the deploy surface.

Local dev used MinIO once; it now uses real AWS S3 (``S3_BUCKET`` from
``.env``) like every other environment. Stale MinIO notes, markers and probes
sent developers looking for a component that no longer exists. This
test scans the charts, the local cluster values, the deploy scripts, the
Makefile and the agent skills for the word, case-insensitively.
"""

from __future__ import annotations

from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[4]
INFRA_ROOT = REPO_ROOT / "packages" / "infrastructure"

SCANNED_ROOTS = (
    INFRA_ROOT / "helm",
    INFRA_ROOT / "clusters" / "local",
    INFRA_ROOT / "scripts",
    REPO_ROOT / "Makefile",
    REPO_ROOT / ".agents" / "skills",
)

SKIPPED_DIR_NAMES = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    "node_modules",
})

# Repo-relative path -> reason the file may mention MinIO.
ALLOWLIST = {
    "packages/infrastructure/helm/tests/test_duckdb_s3_ssl.py": (
        "uses http://minio:9000 as a sample plain-HTTP S3-compatible endpoint "
        "to prove DuckDB disables SSL for http:// URLs; not a MinIO dependency"
    ),
    "packages/infrastructure/helm/tests/test_no_minio.py": (
        "this guard itself has to spell the word it searches for"
    ),
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _scanned_files() -> list[Path]:
    """Return every regular file under the scanned roots.

    Returns:
        Sorted file paths, skipping tool caches.
    """
    files: list[Path] = []
    for root in SCANNED_ROOTS:
        if root.is_file():
            files.append(root)
            continue
        for path in root.rglob("*"):
            relative_parts = path.relative_to(root).parts
            if any(part in SKIPPED_DIR_NAMES for part in relative_parts):
                continue
            if path.is_file():
                files.append(path)
    return sorted(files)


def _minio_hits(path: Path) -> list[str]:
    """Return ``line:text`` entries for each line mentioning MinIO.

    Args:
        path: File to scan.

    Returns:
        Matching lines; empty for binary or non-UTF-8 files.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return []
    return [
        f"{number}: {line.strip()}"
        for number, line in enumerate(text.splitlines(), start=1)
        if "minio" in line.lower()
    ]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestNoMinio:
    def test_scanned_roots_exist(self) -> None:
        missing = [str(root) for root in SCANNED_ROOTS if not root.exists()]
        assert missing == []

    def test_no_minio_references_outside_allowlist(self) -> None:
        offenders: dict[str, list[str]] = {}
        for path in _scanned_files():
            relative = path.relative_to(REPO_ROOT).as_posix()
            if relative in ALLOWLIST:
                continue
            hits = _minio_hits(path)
            if hits:
                offenders[relative] = hits
        assert offenders == {}, (
            "MinIO is gone; local dev uses real S3. Remove these references or "
            "add an ALLOWLIST entry with a reason."
        )

    @pytest.mark.parametrize("relative", sorted(ALLOWLIST))
    def test_allowlist_entries_are_still_needed(self, relative: str) -> None:
        path = REPO_ROOT / relative
        assert path.is_file()
        assert _minio_hits(path) != []
