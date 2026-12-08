"""Nothing names a Python package from before the ``fangorn`` namespace rename.

Every first-party package moved under one PEP 420 namespace
(docs/adrs/2026/q4/fangorn-namespace-packages.md): ``heartwood`` became
``fangorn.heartwood``, ``roots`` became ``fangorn.roots.core``, ``roots_<domain>``
became ``fangorn.roots.<domain>`` and ``fangorn_science`` became
``fangorn.roots.geospatial.science``. No module re-exports an old path, so an old
import fails at import time; this covers what an import cannot (``mock.patch``
targets, uvicorn factory strings, reload directories, Dockerfiles, docs, CI) and
the old names themselves:

- ``roots_<domain>`` and ``fangorn_science`` as whole words;
- in-package paths ``src/<x>/<x>`` and ``packages/roots/<domain>/roots_*``;
- ``import x`` / ``from x import`` statements of the old top-level names;
- quoted or factory-style dotted paths (``"xylem.api.x"``, ``xylem.api.main:app``)
  that name a real module of the old package.

Bare ``heartwood``/``xylem``/``entmoot``/``warden``/``roots`` stay legal: they are
also service, route, Helm and SQL schema names.

Dated records are exempt: ADRs, investigations, the codemod that did the rename,
eval audit snapshots, the fine-tune decision log and applied SQL migrations
describe the tree as it was.
"""

from __future__ import annotations

import pathlib
import re
import subprocess  # nosec B404

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[3]

#: Old top-level import name -> where its code lives now.
_RENAMED = {
    "heartwood": "src/heartwood/fangorn/heartwood",
    "warden": "src/warden/fangorn/warden",
    "xylem": "src/xylem/fangorn/xylem",
    "entmoot": "src/entmoot/fangorn/entmoot",
    "roots": "src/roots/fangorn/roots/core",
}
_OLD = "|".join(_RENAMED)
_DOMAINS = "platform|connectors|text|geospatial|mlops"

#: ``roots_mlops`` / ``fangorn_science`` as a whole word (not ``roots_mlops_url``,
#: ``require_roots_mlops`` or ``fangorn_roots_mlops.egg-info``).
_OLD_IDENTIFIER = re.compile(
    rf"(?<![\w-])(?:roots_(?:{_DOMAINS})|fangorn_science)(?![\w-])"
)
#: ``src/xylem/xylem`` (also ``/app/src/xylem/xylem``) and
#: ``packages/roots/mlops/roots_mlops``.
_OLD_PATH = re.compile(
    rf"(?<![\w-])src/({_OLD})/\1(?![\w-])|packages/roots/[\w-]+/roots_\w"
)
#: ``import xylem``, ``from heartwood.config import`` at the start of a line or of
#: a ``python -c`` string (``"import xylem"``, ``; import roots``).
_OLD_IMPORT = re.compile(
    rf"(?:^|[;\"'])\s*(?:from\s+(?:{_OLD})(?:\.\w+)*\s+import\b"
    rf"|import\s+(?:{_OLD})(?![\w-]))"
)
#: A dotted path of an old package as a string or a factory target:
#: ``"xylem.api.routes"``, ``'heartwood.config.base.X'``, ``xylem.api.main:app``.
#: Code like ``xylem.client.get`` (a variable named ``xylem``) is neither.
_OLD_DOTTED = re.compile(
    rf"(?:(?<=[\"'`])({_OLD})((?:\.\w+)+)|(?<![\w./$-])({_OLD})((?:\.\w+)+)(?=:\w))"
)

_EXEMPT = (
    "docs/adrs/",
    "docs/investigations/",
    "scripts/codemods/",
    "packages/tests/eval/audits/",
    # Applied migrations are never edited; their comments name the code of the day.
    "packages/infrastructure/helm/fangorn/db/migrations/",
    "uv.lock",
    "packages/tests/architecture/test_no_pre_namespace_names.py",
    "packages/tests/architecture/test_roots_no_pre_split_paths.py",
)

#: The integration suite keys services by ``roots_<server>`` (``roots_mlops``,
#: ``roots_kserve``, ``roots_stac``), and two servers share a domain's name. A
#: whole quoted string there is a service key, not the old import name.
_SERVICE_KEY = re.compile(rf"[\"']roots_(?:{_DOMAINS})[\"']")
_SERVICE_KEY_DIR = "packages/tests/integration/"


def _tracked_text_files() -> list[tuple[str, str]]:
    """``(path, text)`` of every tracked, non-exempt UTF-8 file."""
    out = subprocess.run(  # nosec B603 B607
        ["git", "ls-files", "-z"], cwd=_REPO, capture_output=True, check=True
    ).stdout.decode()
    files = []
    for rel in out.split("\0"):
        path = _REPO / rel
        if not rel or rel.startswith(_EXEMPT) or path.is_symlink():
            continue
        if not path.is_file():
            continue
        try:
            files.append((rel, path.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    return files


def _resolves(old: str, chain: str) -> bool:
    """Whether ``<old><chain>`` names a real module of the renamed package.

    Only the first segment is checked: ``xylem.api`` is code (the ``api``
    subpackage), ``roots.esri`` (a Helm values key) is not, and neither is
    ``entmoot.skills`` (a SQL table, and a directory of SKILL.md data with no
    Python in it).
    """
    package = _REPO / _RENAMED[old]
    first = chain.split(".")[1]
    directory = package / first
    is_code_dir = directory.is_dir() and (
        (directory / "__init__.py").is_file() or any(directory.glob("*.py"))
    )
    return is_code_dir or (package / f"{first}.py").is_file()


def _line_hits(rel: str, line: str) -> list[str]:
    """What on one line names a pre-rename package."""
    found: list[str] = []
    scrubbed = (
        _SERVICE_KEY.sub('""', line) if rel.startswith(_SERVICE_KEY_DIR) else line
    )
    found += [m.group(0) for m in _OLD_IDENTIFIER.finditer(scrubbed)]
    found += [m.group(0) for m in _OLD_PATH.finditer(line)]
    found += [m.group(0).strip(" ;\"'") for m in _OLD_IMPORT.finditer(line)]
    for m in _OLD_DOTTED.finditer(line):
        old, chain = (
            (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        )
        if _resolves(old, chain):
            found.append(old + chain)
    return found


def _hits(files: list[tuple[str, str]]) -> list[str]:
    return [
        f"{rel}:{number}: {hit}  <- {line.strip()[:100]}"
        for rel, text in files
        for number, line in enumerate(text.splitlines(), 1)
        for hit in _line_hits(rel, line)
    ]


class TestNoPreNamespaceNames:
    def test_no_pre_rename_names_in_tracked_files(self) -> None:
        hits = _hits(_tracked_text_files())
        assert not hits, (
            "these name a Python package from before the fangorn namespace "
            "rename; use fangorn.heartwood / fangorn.roots.core / "
            "fangorn.roots.<domain> / fangorn.roots.geospatial.science and the "
            "src/<x>/fangorn/<x> paths:\n  " + "\n  ".join(hits)
        )

    def test_the_scan_sees_the_tree(self) -> None:
        """Guard the guard: an empty file list would pass for the wrong reason."""
        files = dict(_tracked_text_files())
        assert len(files) > 1000
        assert "src/xylem/pyproject.toml" in files
        assert all((_REPO / path).is_dir() for path in _RENAMED.values())


class TestTheRulesCatchEachOldName:
    """Each rule rejects its old spelling and leaves the legitimate ones alone."""

    @pytest.mark.parametrize(
        "line",
        [
            "from roots_mlops.mlops import server",
            "see roots_geospatial.ogc for the adapter",
            'packages = ["fangorn_science"]',
            "COPY src/xylem/xylem /app/src/xylem/xylem",
            "--reload-dir /app/src/heartwood/heartwood",
            "packages/roots/text/roots_text/text_analysis/server.py",
            "from heartwood.config.base import BaseLoadableSettings",
            "import roots",
            "    import entmoot.api.main",
            'python -c "import xylem; print(1)"',
            'mock.patch("xylem.api.routes.gateway.get_client")',
            "uvicorn xylem.api.rest.main:create_app --factory",
            "`roots.geometry.transform_crs` converts CRSes",
        ],
    )
    def test_an_old_name_is_caught(self, line: str) -> None:
        assert _line_hits("docs/example.md", line)

    @pytest.mark.parametrize(
        "line",
        [
            "from fangorn.roots.mlops.mlops import server",
            "COPY src/xylem/fangorn/xylem /app/src/xylem/fangorn/xylem",
            "fangorn_roots_mlops.egg-info",
            "def require_roots_mlops(roots_mlops_url: str) -> None:",
            "{{ .Values.xylem.image }} and .Values.roots.stac",
            "xylem.client.get = AsyncMock()",
            "the roots-mlops server, the roots.esri values key",
            'tool id "roots.esri.buffer"',
            "Xylem and Roots import heartwood only through fangorn.heartwood",
            "SELECT revision FROM entmoot.skills WHERE name = $1",
            '_SEED_LOCK_KEY = "entmoot.skills.seed_builtins"',
        ],
    )
    def test_a_legitimate_use_is_not(self, line: str) -> None:
        assert not _line_hits("docs/example.md", line)

    def test_a_service_key_is_legitimate_only_in_the_integration_suite(self) -> None:
        line = '    "roots_mlops": ServiceConfig('
        assert not _line_hits("packages/tests/integration/fixtures/services.py", line)
        assert _line_hits("src/xylem/fangorn/xylem/config.py", line)
