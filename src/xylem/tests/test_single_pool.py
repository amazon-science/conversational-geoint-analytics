"""Static guard: xylem builds its PostgreSQL pool in exactly one place.

The persistence stores take an injected pool; only ``fangorn.xylem.api.resources``
creates it, through :func:`fangorn.heartwood.db.build_pool`. A store that opened its own
pool again would bypass the factory's timeouts and jsonb codec and double the
connections xylem holds against the RDS Proxy (#18).
"""

import re
from pathlib import Path

import fangorn.xylem
from fangorn.xylem.infrastructure.persistence.lineage_queries import (
    PostgresLineageStore,
)

XYLEM_ROOT = Path(fangorn.xylem.__file__).parent
PERSISTENCE = XYLEM_ROOT / "infrastructure" / "persistence"

_FORBIDDEN_IN_STORES = re.compile(r"\b(create_pool|build_pool_kwargs|build_pool\()")
_BUILD_POOL_CALL = re.compile(r"\bbuild_pool\(")
_CREATE_POOL_CALL = re.compile(r"\bcreate_pool\(")
_STALE_POOL_OWNER_DOC = re.compile(
    r"(store that owns the pool|installed by the metadata store)"
)


def _sources(root: Path) -> dict[Path, str]:
    return {p: p.read_text() for p in sorted(root.rglob("*.py"))}


class TestSinglePool:
    def test_stores_never_build_a_pool(self):
        offenders = [
            f"{path.relative_to(XYLEM_ROOT)}:{n}: {line.strip()}"
            for path, text in _sources(PERSISTENCE).items()
            for n, line in enumerate(text.splitlines(), start=1)
            if _FORBIDDEN_IN_STORES.search(line)
        ]
        assert offenders == []

    def test_xylem_never_calls_asyncpg_create_pool(self):
        offenders = [
            str(path.relative_to(XYLEM_ROOT))
            for path, text in _sources(XYLEM_ROOT).items()
            if _CREATE_POOL_CALL.search(text)
        ]
        assert offenders == []

    def test_build_pool_called_only_in_resources(self):
        callers = {
            str(path.relative_to(XYLEM_ROOT)): len(_BUILD_POOL_CALL.findall(text))
            for path, text in _sources(XYLEM_ROOT).items()
            if _BUILD_POOL_CALL.search(text)
        }
        assert callers == {"api/resources.py": 1}

    def test_store_docs_do_not_claim_a_store_owns_the_pool(self):
        offenders = [
            f"{path.relative_to(XYLEM_ROOT)}:{n}"
            for path, text in _sources(PERSISTENCE).items()
            for n, line in enumerate(text.splitlines(), start=1)
            if _STALE_POOL_OWNER_DOC.search(line)
        ]
        assert offenders == []

    def test_lineage_doc_names_build_pool_as_codec_source(self):
        doc = PostgresLineageStore.record_invocation.__doc__ or ""
        assert "build_pool" in doc
