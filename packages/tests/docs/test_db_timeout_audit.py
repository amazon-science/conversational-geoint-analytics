"""The command-timeout audit must cover every SQL site the services ship.

``docs/investigations/db-command-timeout-audit.md`` classifies each query site in
the xylem, entmoot and roots stores as fast-path or potentially-slow, and records
the measured worst case for the slow ones, before ``command_timeout`` becomes a
hard per-statement limit (Fangorn #16). That verdict is only worth something while
it covers the code: a new ``conn.fetch`` added to a store after the audit is
exactly the query nobody measured. So the set of audited sites is held to the set
of functions that issue SQL, in both directions, and every site the note calls
potentially-slow must be one the reproducible audit script actually times.

Run with:
    uv run pytest packages/tests/docs/test_db_timeout_audit.py -v
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from packages.tests.loadtest.db_timeout_audit import SITES

REPO_ROOT = Path(__file__).resolve().parents[3]
AUDIT_DOC = REPO_ROOT / "docs/investigations/db-command-timeout-audit.md"

#: The stores whose pools #17/#18/#19 move onto the timeout-bearing factory.
STORE_GLOBS = (
    "src/xylem/fangorn/xylem/infrastructure/persistence/*.py",
    "src/entmoot/fangorn/entmoot/infrastructure/persistence/*.py",
    "packages/roots/mlops/fangorn/roots/mlops/capabilities/store.py",
)

#: asyncpg calls that send a statement (and so run under command_timeout).
SQL_METHODS = frozenset({"fetch", "fetchrow", "fetchval", "execute", "executemany"})

CLASSES = frozenset({"fast-path", "potentially-slow"})

#: Where entmoot's processes build their stores (and so their pools, #17).
ENTMOOT_SRC = "src/entmoot/fangorn/entmoot"

_HEADING = re.compile(r"^#{2,4} `((?:src|packages/roots)/[^`]+\.py)`\s*$")
_ROW = re.compile(r"^\|\s*`(\w+)`\s*\|\s*([\w-]+)\s*\|")
_POOL_ROW = re.compile(
    r"^\s*\|\s*`(src/entmoot/fangorn/entmoot/[\w/]+\.py)`\s*\|(.*)\|\s*(\d+)\s*\|\s*$"
)
_POOL_ENTRY = re.compile(r"`(Postgres\w+)`\s+(\d+)")
_STORE_CLASS = re.compile(r"^Postgres\w*(Store|Storage)$")


def _store_files() -> list[Path]:
    files: list[Path] = []
    for pattern in STORE_GLOBS:
        files.extend(sorted(REPO_ROOT.glob(pattern)))
    return files


def _sql_sites(path: Path) -> set[str]:
    """Names of the functions in the file at ``path`` that issue SQL."""
    return _sql_sites_in_source(path.read_text())


def _sql_sites_in_source(source: str) -> set[str]:
    """Names of the functions in ``source`` that issue SQL themselves.

    A call is attributed to its innermost enclosing function, so a nested
    helper that runs SQL is its own site and a closure that does not is no site.
    """
    sites: set[str] = set()

    def visit(node: ast.AST, current: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                visit(child, child.name)
                continue
            if (
                current is not None
                and isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and (
                    child.func.attr in SQL_METHODS
                    or child.func.attr.startswith("copy_")
                )
            ):
                sites.add(current)
            visit(child, current)

    visit(ast.parse(source), None)
    return sites


def _doc_sites() -> dict[str, dict[str, str]]:
    """``{file: {function: class}}`` from the audit note's per-file tables."""
    sites: dict[str, dict[str, str]] = {}
    current: str | None = None
    for line in AUDIT_DOC.read_text().splitlines():
        heading = _HEADING.match(line)
        if heading:
            current = heading.group(1)
            sites.setdefault(current, {})
            continue
        if line.startswith("#"):
            current = None
            continue
        row = _ROW.match(line)
        if current is not None and row:
            sites[current][row.group(1)] = row.group(2)
    return sites


def test_sql_site_scan_attributes_calls_to_the_innermost_function() -> None:
    source = (
        "class S:\n"
        "    async def outer(self):\n"
        "        async def _apply(meta):\n"
        "            return meta\n"
        "        return await self.helper(_apply)\n"
        "    async def helper(self, fn):\n"
        "        async def _run(conn):\n"
        "            await conn.fetchrow('SELECT 1')\n"
        "        await self._embeddings.embed_batch([])\n"
        "        return _run\n"
        "    async def bulk(self, conn):\n"
        "        await conn.copy_records_to_table('t', records=[])\n"
    )
    assert _sql_sites_in_source(source) == {"_run", "bulk"}


def test_every_store_query_site_is_audited() -> None:
    documented = _doc_sites()
    missing: list[str] = []
    stale: list[str] = []
    for path in _store_files():
        rel = str(path.relative_to(REPO_ROOT))
        in_code = _sql_sites(path)
        in_doc = set(documented.get(rel, {}))
        missing += [f"{rel}:{fn}" for fn in sorted(in_code - in_doc)]
        stale += [f"{rel}:{fn}" for fn in sorted(in_doc - in_code)]
    assert not missing, (
        "SQL sites with no command-timeout verdict in "
        f"{AUDIT_DOC.relative_to(REPO_ROOT)} (classify and, if slow, measure "
        f"them with packages/tests/loadtest/db_timeout_audit.py): {missing}"
    )
    assert not stale, f"Audited sites that no longer issue SQL: {stale}"


def test_audit_documents_only_store_files() -> None:
    known = {str(p.relative_to(REPO_ROOT)) for p in _store_files()}
    assert set(_doc_sites()) <= known


def test_every_site_has_a_known_class() -> None:
    bad = {
        f"{rel}:{fn}": cls
        for rel, rows in _doc_sites().items()
        for fn, cls in rows.items()
        if cls not in CLASSES
    }
    assert not bad, f"Classes must be one of {sorted(CLASSES)}: {bad}"


def test_every_potentially_slow_site_is_measured_by_the_script() -> None:
    slow = {
        (rel, fn)
        for rel, rows in _doc_sites().items()
        for fn, cls in rows.items()
        if cls == "potentially-slow"
    }
    measured = {(site.file, site.function) for site in SITES}
    assert slow, "the audit lists no potentially-slow site"
    assert slow <= measured, (
        f"potentially-slow sites the audit script does not time: {sorted(slow - measured)}"
    )
    # And the script times nothing the note does not report on.
    documented = {(rel, fn) for rel, rows in _doc_sites().items() for fn in rows}
    assert measured <= documented, sorted(measured - documented)


def _store_constructions(path: Path) -> set[str]:
    """Postgres store classes instantiated in the file at ``path``."""
    return {
        node.func.id
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and _STORE_CLASS.match(node.func.id)
    }


def _documented_entmoot_pools() -> dict[str, tuple[dict[str, int], int]]:
    """``{entrypoint: ({store class: max_size}, total)}`` from the #17 table."""
    pools: dict[str, tuple[dict[str, int], int]] = {}
    for line in AUDIT_DOC.read_text().splitlines():
        row = _POOL_ROW.match(line)
        if row:
            entries = {cls: int(n) for cls, n in _POOL_ENTRY.findall(row.group(2))}
            pools[row.group(1)] = (entries, int(row.group(3)))
    return pools


def test_entmoot_pool_inventory_matches_each_entrypoint() -> None:
    """#17's scope is every entmoot process's pools, as the code builds them."""
    persistence = REPO_ROOT / ENTMOOT_SRC / "infrastructure"
    in_code = {
        str(path.relative_to(REPO_ROOT)): stores
        for path in sorted((REPO_ROOT / ENTMOOT_SRC).rglob("*.py"))
        if persistence not in path.parents and "tests" not in path.parts
        for stores in [_store_constructions(path)]
        if stores
    }
    documented = _documented_entmoot_pools()
    assert in_code, "found no entmoot entrypoint that builds a Postgres store"
    assert set(documented) == set(in_code), (
        "the #17 pool table must list exactly the entmoot files that build "
        f"Postgres stores: documented {sorted(documented)}, code {sorted(in_code)}"
    )
    for rel, (entries, total) in documented.items():
        assert set(entries) == in_code[rel], (rel, sorted(entries), in_code[rel])
        assert sum(entries.values()) == total, (rel, entries, total)
