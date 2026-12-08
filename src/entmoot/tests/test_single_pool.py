"""Static guard: entmoot's stores never open their own asyncpg pool.

Each entmoot process builds exactly one pool, in its entrypoint, through
``fangorn.heartwood.db.build_pool`` and injects it into every store. A store that calls
``asyncpg.create_pool`` (or assembles pool kwargs itself) quietly reopens a
private pool: more RDS Proxy connections, and none of the factory's timeouts.
"""

import re
from pathlib import Path

import pytest

PERSISTENCE_DIR = (
    Path(__file__).resolve().parents[1]
    / "fangorn"
    / "entmoot"
    / "infrastructure"
    / "persistence"
)
FORBIDDEN = re.compile(r"\b(create_pool|build_pool_kwargs|build_pool)\b")


def _sources() -> list[Path]:
    return sorted(PERSISTENCE_DIR.rglob("*.py"))


class TestSinglePool:
    def test_persistence_package_is_scanned(self) -> None:
        assert len(_sources()) >= 7

    @pytest.mark.parametrize("path", _sources(), ids=lambda p: p.name)
    def test_store_does_not_create_a_pool(self, path: Path) -> None:
        hits = [
            f"{path.name}:{n}: {line.strip()}"
            for n, line in enumerate(path.read_text().splitlines(), start=1)
            if FORBIDDEN.search(line)
        ]
        assert not hits, (
            "entmoot stores take the process's shared pool; build pools only "
            "in the entrypoints:\n" + "\n".join(hits)
        )
