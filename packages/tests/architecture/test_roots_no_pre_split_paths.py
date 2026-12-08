"""Nothing names a Roots path from before the domain split, and nothing shims one.

Roots servers moved from ``src/roots/roots/<server>`` (``roots.<server>``) into
one package per domain (today ``fangorn.roots.<domain>.<server>``, in
``packages/roots/<domain>/``), and ``roots.common.*`` became the contracts' own
modules or moved into a domain (docs/adrs/2026/q4/roots-domain-packages.md). The
move ships no re-export modules, so an old import fails at import time; this test
covers what an import cannot — uvicorn factory paths, reload directories,
Dockerfiles, docs and test paths that still name the old layout — and checks the
contracts package holds no server.

Dated records are exempt: ADRs, investigations, eval audit snapshots and the
fine-tune decision log describe the tree as it was. Names from before the later
``fangorn`` namespace rename are rejected by ``test_no_pre_namespace_names``.
"""

from __future__ import annotations

import pathlib
import re
import subprocess  # nosec B404
import tomllib

_REPO = pathlib.Path(__file__).resolve().parents[3]

_OLD_SERVERS = (
    "analytics|artifacts|openapi|opensearch|text_analysis|spatial_analytics|"
    "geospatial|ogc|esri|stac|location|mlops|kserve|capabilities|predictor|"
    "nyctransit"
)
#: A pre-split module reference: ``roots.common``, an import of ``roots.<server>``,
#: or ``roots.<server>`` followed by a module of the server or a ``:`` factory
#: target. A bare ``roots.<server>`` is also how the Helm values (``roots.esri``,
#: ``.Values.roots.stac``) and tool ids (``roots.esri.buffer``) are spelled, so it
#: is not flagged on its own; an import of it fails at import time anyway.
_SERVER_MODULES = (
    "server|app|tools|services|clients|models|config|context|common|_dynamic|"
    "store|harness|spec|utils|filters|domain|schemas|naming|release"
)
_OLD_MODULE = re.compile(
    r"(?<![\w.$])roots\.common\b"
    rf"|(?<![\w.$])roots\.(?:{_OLD_SERVERS})(?:\.(?:{_SERVER_MODULES})\b|:)"
    rf"|\b(?:from|import)\s+roots\.(?:{_OLD_SERVERS})\b"
)
_OLD_PATH = re.compile(
    rf"src/roots/(?:roots|tests)/(?:common|architecture|{_OLD_SERVERS})\b"
    r"|src/fangorn_science\b"
)
_EXEMPT = (
    "docs/adrs/",
    "docs/investigations/",
    "packages/tests/eval/audits/",
    "uv.lock",
    "packages/tests/architecture/test_roots_no_pre_split_paths.py",
)


def _tracked_text_files() -> list[pathlib.Path]:
    out = subprocess.run(  # nosec B603 B607
        ["git", "ls-files", "-z"], cwd=_REPO, capture_output=True, check=True
    ).stdout.decode()
    return [
        _REPO / f
        for f in out.split("\0")
        if f and not f.startswith(_EXEMPT) and (_REPO / f).is_file()
    ]


def _hits(pattern: re.Pattern[str]) -> list[str]:
    hits = []
    for path in _tracked_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                hits.append(f"{path.relative_to(_REPO)}:{number}: {line.strip()[:120]}")
    return hits


class TestNoPreSplitReferences:
    def test_no_pre_split_module_paths(self) -> None:
        hits = _hits(_OLD_MODULE)
        assert not hits, (
            "these name a pre-split Roots module (roots.<server> / roots.common); "
            "use fangorn.roots.<domain>.<server> or the contracts module:\n  "
            + "\n  ".join(hits)
        )

    def test_no_pre_split_source_paths(self) -> None:
        hits = _hits(_OLD_PATH)
        assert not hits, (
            "these name a pre-split Roots source path; use packages/roots/<domain>/ "
            "or the contracts' src/roots/fangorn/roots/core/<module>:\n  "
            + "\n  ".join(hits)
        )


class TestContractsHoldNoServer:
    def test_no_server_module_in_the_contracts(self) -> None:
        package = _REPO / "src/roots/fangorn/roots/core"
        servers = sorted(
            str(p.relative_to(_REPO))
            for name in ("server.py", "app.py")
            for p in package.rglob(name)
        )
        assert not servers, f"src/roots holds server modules: {servers}"

    def test_no_entry_points_in_the_contracts(self) -> None:
        project = tomllib.loads((_REPO / "src/roots/pyproject.toml").read_text())
        assert "scripts" not in project["project"]

    def test_no_old_package_directories_remain(self) -> None:
        tracked = {str(p.relative_to(_REPO)) for p in _tracked_text_files()}
        prefixes = [
            f"src/roots/{tree}/{d}/"
            for tree in ("roots", "tests")
            for d in ("common", "architecture", *_OLD_SERVERS.split("|"))
        ]
        old = sorted({p for p in prefixes for f in tracked if f.startswith(p)})
        assert not old, f"pre-split directories remain under src/roots: {old}"
