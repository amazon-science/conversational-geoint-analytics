"""Documentation link integrity.

Every relative link and heading anchor in the docs must resolve. These fail on the
same defects `mkdocs build --strict` catches, plus two it doesn't: links from
Markdown that lives outside `docs/` (AGENTS.md, CONTRIBUTING.md, README.md, package
READMEs), and backticked repo paths that no longer exist.

Run with:
    uv run pytest packages/tests/docs/ -v
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]

LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
HEADING_RE = re.compile(r"^#{1,6}\s+(.*?)\s*$", re.MULTILINE)
FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")


def _blank_code(text: str) -> str:
    """Remove code spans while PRESERVING line count, so reported line numbers are
    the real ones. Blanking with `sub("")` deleted the newlines inside fences and
    shifted every subsequent finding (measured 50 lines off on a fence-heavy page)."""
    text = FENCE_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    return INLINE_CODE_RE.sub("", text)


EXTERNAL_RE = re.compile(r"^(https?:|mailto:|tel:|data:|#|\{\{)")

# Deck source material, not documentation (excluded from the built site too).
SKIP_DIRS = ("node_modules", "docs/assets/")


def _tracked_markdown() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "*.md"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return [f for f in out if not any(s in f for s in SKIP_DIRS)]


def _namespace_package_dirs() -> list[Path]:
    """The ``fangorn`` namespace levels and the import packages directly below.

    Every Python distribution puts its code under ``<dist>/fangorn/``, so docs cite
    paths relative to any level of it: ``xylem/api/...`` (below ``fangorn/``),
    ``core/arrow.py`` (below ``fangorn/roots/``), ``spatial_analytics/...`` (below
    a domain's ``fangorn/roots/<domain>/``) or ``infrastructure/...`` (below an
    import package). Namespace levels have no ``__init__.py``; the walk stops at
    the first regular package.
    """
    dirs: list[Path] = []
    pending = [p.parent / "fangorn" for p in REPO_ROOT.glob("src/*/pyproject.toml")]
    pending += [
        p.parent / "fangorn"
        for pattern in (
            "packages/roots/*/pyproject.toml",
            "packages/roots/*/*/pyproject.toml",
        )
        for p in REPO_ROOT.glob(pattern)
    ]
    while pending:
        d = pending.pop()
        if not d.is_dir():
            continue
        dirs.append(d)
        if (d / "__init__.py").exists():
            continue
        pending += [
            c for c in d.iterdir() if c.is_dir() and not c.name.startswith((".", "__"))
        ]
    return dirs


try:  # the real thing mkdocs uses, via markdown (a transitive mkdocs dep)
    from markdown.extensions.toc import slugify as _md_slugify
except ImportError:  # pragma: no cover - fallback keeps the suite runnable

    def _md_slugify(value: str, separator: str) -> str:
        v = re.sub(r"[^\w\s-]", "", value).strip().lower()
        return re.sub(r"[-\s]+", separator, v)


def _slug(heading: str) -> str:
    """Slugify exactly as python-markdown's toc extension does."""
    h = re.sub(r"`", "", heading.strip())
    h = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h)  # link text only
    return _md_slugify(h, "-")


MARKDOWN = _tracked_markdown()


def _anchors(path: Path) -> set[str]:
    text = path.read_text(errors="replace")
    headings = HEADING_RE.findall(text)
    headings += re.findall(r"^(.+)\n[=-]{2,}\s*$", text, re.MULTILINE)  # setext
    slugs: set[str] = set()
    seen: dict[str, int] = {}
    for h in headings:
        base = _slug(h)
        n = seen.get(base, 0)
        slugs.add(base if n == 0 else f"{base}_{n}")
        # mkdocs appends _1, _2 … to repeats; accept either form.
        slugs.add(f"{base}_{n}")
        seen[base] = n + 1
    slugs |= set(re.findall(r'<a\s+(?:name|id)="([^"]+)"', text))
    slugs |= set(re.findall(r"\{#([\w-]+)\}", text))
    return slugs


def test_every_relative_link_resolves() -> None:
    broken: list[str] = []
    for md in MARKDOWN:
        src = REPO_ROOT / md
        if not src.exists():
            continue
        body = _blank_code(src.read_text(errors="replace"))
        for line_no, line in enumerate(body.splitlines(), 1):
            for label, target in LINK_RE.findall(line):
                target = target.strip("<>")
                if EXTERNAL_RE.match(target):
                    continue
                path_part = target.split("#", 1)[0]
                if not path_part:
                    continue
                resolved = (src.parent / path_part).resolve()
                if not resolved.exists():
                    broken.append(f"{md}:{line_no}: [{label}]({target})")
        for line_no, line in enumerate(body.splitlines(), 1):
            m = re.match(r"^\[([^\]]+)\]:\s*(\S+)", line)
            if not m:
                continue
            label, target = m.group(1), m.group(2).strip("<>")
            if EXTERNAL_RE.match(target):
                continue
            dest = (src.parent / target.split("#", 1)[0]).resolve()
            if not dest.exists():
                broken.append(f"{md}:{line_no}: [{label}]: {target}")
    assert not broken, "Broken relative links:\n  " + "\n  ".join(broken)


def test_every_heading_anchor_resolves() -> None:
    """Catches the double-hyphen trap: '## Foo — bar' anchors as 'foo-bar'."""
    broken: list[str] = []
    cache: dict[Path, set[str]] = {}
    for md in MARKDOWN:
        src = REPO_ROOT / md
        if not src.exists():
            continue
        body = _blank_code(src.read_text(errors="replace"))
        for line_no, line in enumerate(body.splitlines(), 1):
            for label, target in LINK_RE.findall(line):
                target = target.strip("<>")
                if EXTERNAL_RE.match(target) and not target.startswith("#"):
                    continue
                path_part, _, anchor = target.partition("#")
                if not anchor:
                    continue
                dest = src if not path_part else (src.parent / path_part).resolve()
                if not dest.exists() or dest.suffix != ".md":
                    continue
                if dest not in cache:
                    cache[dest] = _anchors(dest)
                if _slug(anchor) not in cache[dest] and anchor not in cache[dest]:
                    broken.append(f"{md}:{line_no}: [{label}]({target})")
    assert not broken, "Links to nonexistent headings:\n  " + "\n  ".join(broken)


def test_backticked_repo_paths_exist() -> None:
    """A doc citing `src/foo/bar.py` must cite something real.

    Paths are accepted if they resolve from the repo root, from the doc's own
    directory, or from any directory in between — several docs legitimately use
    paths relative to their package.
    """
    # Derive the accepted path roots from the tree rather than listing them, so a
    # new package or top-level directory is covered without editing this test.
    tracked_roots = {f.split("/", 1)[0] for f in MARKDOWN} | {
        p.name
        for p in REPO_ROOT.iterdir()
        if p.is_dir() and not p.name.startswith(".git")
    }
    tracked_roots |= {p.name for p in REPO_ROOT.glob(".*") if p.is_dir()}

    # Docs also cite paths relative to a package root (`heartwood/models/...`,
    # `helm/fangorn/...`), so every package dir is both a valid first segment and a
    # base to resolve against. Discovered, not enumerated.
    package_roots = [
        d
        for parent in (REPO_ROOT / "src", REPO_ROOT / "packages")
        if parent.is_dir()
        for d in parent.iterdir()
        if d.is_dir() and not d.name.startswith((".", "__"))
    ]
    package_roots += [
        d
        for parent in package_roots[:]
        for d in parent.iterdir()
        if d.is_dir() and not d.name.startswith((".", "__"))
    ]
    # Roots projects sit deeper (packages/roots/<domain>, and the science library
    # inside the geospatial domain); each is a package root too, as is every
    # level of the ``fangorn`` namespace inside a project.
    package_roots += [
        p.parent for p in REPO_ROOT.glob("packages/roots/*/*/pyproject.toml")
    ]
    package_roots += _namespace_package_dirs()
    top_level = tracked_roots | {d.name for d in package_roots}

    path_re = re.compile(r"`([A-Za-z0-9_.\-/]+/[A-Za-z0-9_.\-/*]+)`")

    def _gitignored(candidates: set[str]) -> set[str]:
        """Paths git ignores are runtime artifacts (generated dirs, personal
        overlays); a doc may reference them even though they aren't in the tree.
        Asking git scales — an allow-list would need editing forever."""
        if not candidates:
            return set()
        proc = subprocess.run(
            ["git", "check-ignore", "--stdin"],
            cwd=REPO_ROOT,
            input="\n".join(sorted(candidates)),
            capture_output=True,
            text=True,
        )
        return {line.strip() for line in proc.stdout.splitlines() if line.strip()}

    # `src/...` is a literal ellipsis placeholder; `xylem/data` is an S3 key prefix
    # that happens to look like a path.
    allow = {"src/...", "xylem/data"}
    illustrative = re.compile(r"\bmy-region\b|CHANGE-ME|<[a-z-]+>")

    dead: list[str] = []
    for md in MARKDOWN:
        # Dated records: an ADR or investigation cites the tree as it was.
        if md.startswith(("docs/adrs/", "docs/investigations/")):
            continue
        src = REPO_ROOT / md
        if not src.exists():
            continue
        for line_no, line in enumerate(src.read_text(errors="replace").splitlines(), 1):
            for cand in path_re.findall(line):
                if cand in allow or cand.split("/")[0] not in top_level:
                    continue
                if illustrative.search(cand):
                    continue
                if "*" in cand:
                    # A glob must actually match something. Each base is drained
                    # explicitly: `any(b.glob(...) for b in bases)` is vacuously
                    # true, because a generator object is itself truthy.
                    globbed = [REPO_ROOT, *package_roots]
                    if not any(True for b in globbed for _ in b.glob(cand)):
                        dead.append(f"{md}:{line_no}: `{cand}` (glob matches nothing)")
                    continue
                probe = cand.rstrip("/")
                if not probe:
                    continue
                bases = [REPO_ROOT, *package_roots]
                d = Path(md).parent
                while str(d) != ".":
                    bases.append(REPO_ROOT / d)
                    d = d.parent
                if not any((b / probe).exists() for b in bases):
                    dead.append(f"{md}:{line_no}: `{cand}`")
    # Check both the bare candidate and its doc-relative form, since a doc may cite
    # a gitignored path relative to its own directory.
    probes: set[str] = set()
    for d in dead:
        if "`" not in d:
            continue
        cand = d.split("`")[1]
        probes.add(cand)
        probes.add(f"{Path(d.split(':')[0]).parent}/{cand}")
    ignored = _gitignored(probes)
    dead = [
        d
        for d in dead
        if "`" in d
        and d.split("`")[1] not in ignored
        and f"{Path(d.split(':')[0]).parent}/{d.split('`')[1]}" not in ignored
    ]
    assert not dead, "Docs cite paths that do not exist:\n  " + "\n  ".join(dead)


def test_directory_trees_match_the_filesystem() -> None:
    """Every entry in a filesystem-tree diagram must exist.

    Trees are the least-verified thing in the docs — nothing checked them before,
    and the sweep that added this found six dead entries across four files
    (a nonexistent `app/packages/`, a renamed migration, and three modules cited in
    the wrong package). Bases are discovered, so a new package needs no edit here.
    """
    fence = re.compile(r"```[a-z]*\n(.*?)```", re.DOTALL)
    entry = re.compile(
        r"^(?P<indent>[\s\u2502]*)(?:\u251c\u2500\u2500|\u2514\u2500\u2500)\s*(?P<name>[^\s#]+)"
    )

    bases = [REPO_ROOT]
    for parent in (REPO_ROOT / "src", REPO_ROOT / "packages"):
        if parent.is_dir():
            for d in parent.iterdir():
                if d.is_dir() and not d.name.startswith((".", "__")):
                    bases.append(d)
                    bases += [
                        s
                        for s in d.iterdir()
                        if s.is_dir() and not s.name.startswith((".", "__"))
                    ]
    # Roots projects sit deeper (packages/roots/<domain>, the nested science
    # library), and every project's import packages sit under ``fangorn/``.
    bases += [p.parent for p in REPO_ROOT.glob("packages/roots/*/*/pyproject.toml")]
    bases += _namespace_package_dirs()

    missing: list[str] = []
    for md in MARKDOWN:
        if md.startswith(("docs/adrs/", "docs/investigations/")):
            continue
        p = REPO_ROOT / md
        if not p.exists():
            continue
        text = p.read_text(errors="replace")
        for m in fence.finditer(text):
            block = m.group(1)
            lines = block.splitlines()
            if not lines:
                continue
            first = lines[0].strip()
            # Only filesystem trees: header is a path ending in "/". Skips box art
            # and conceptual trees (object fields, decision flows).
            if not re.match(r"^[\w.@/-]+/$", first) or "\u250c" in block:
                continue
            header = first.rstrip("/")
            start = text[: m.start()].count("\n") + 2
            stack: dict[int, str] = {}
            for i, line in enumerate(lines):
                em = entry.match(line)
                if not em:
                    continue
                name = em.group("name").rstrip("/")
                if not re.match(r"^[\w.@+-]+$", name) or name.startswith(".."):
                    continue
                depth = len(em.group("indent").replace("\u2502", " ")) // 4
                stack[depth] = name
                rel = "/".join(stack[d] for d in sorted(stack) if d <= depth)
                cands = [b / rel for b in bases] + [b / header / rel for b in bases]
                if not any(c.exists() for c in cands):
                    # Generated dirs are gitignored, not missing. The trailing
                    # slash matters: a directory-only .gitignore pattern won't
                    # match a bare path when the directory isn't on disk.
                    probe = subprocess.run(
                        ["git", "check-ignore", f"{header}/{rel}/", f"{rel}/"],
                        cwd=REPO_ROOT,
                        capture_output=True,
                        text=True,
                    )
                    if not probe.stdout.strip():
                        missing.append(f"{md}:{start + i}: {rel} (tree root: {header})")
    assert not missing, "Tree diagrams cite paths that do not exist:\n  " + "\n  ".join(
        missing
    )


def test_mermaid_nodes_are_labeled_before_use() -> None:
    """A mermaid node must carry its label on or before its first edge.

    Mermaid renders the first occurrence of a node id, so declaring the label
    later leaves the earlier hop showing a bare id. `concepts/workspaces.md` had
    exactly this: `service` appeared in an edge one line above its `["Service"]`
    label, so the diagram's first hop rendered wrong while the source read fine.
    Nothing else checks diagrams — `mkdocs --strict` does not parse them.
    """
    block = re.compile(r"```mermaid\n(.*?)```", re.DOTALL)
    label = re.compile(r"\b([A-Za-z_][\w-]*)\s*(?:\[\(|\[|\{\{|\(\()")
    edge = re.compile(
        r"([A-Za-z_][\w-]*)\s*(?:-{2,3}>|={2,3}>|-\.->)\s*(?:\|[^|]*\|)?"
        r"\s*([A-Za-z_][\w-]*)"
    )
    keywords = {
        "graph",
        "flowchart",
        "subgraph",
        "end",
        "LR",
        "TD",
        "RL",
        "BT",
        "TB",
        "style",
        "class",
        "classDef",
        "linkStyle",
        "direction",
        "click",
    }

    findings: list[str] = []
    for md in MARKDOWN:
        if md.startswith(("docs/adrs/", "docs/pdrs/", "docs/investigations/")):
            continue
        path = REPO_ROOT / md
        if not path.exists():
            continue
        text = path.read_text(errors="replace")
        for m in block.finditer(text):
            body = m.group(1)
            if not re.match(r"\s*(?:graph|flowchart)", body):
                continue  # only flowcharts declare nodes this way
            start = text[: m.start()].count("\n") + 2
            lines = body.splitlines()
            labeled: dict[str, int] = {}
            for i, line in enumerate(lines):
                if line.strip().startswith("subgraph"):
                    continue
                for name in label.findall(line):
                    if name not in keywords:
                        labeled.setdefault(name, i)
            for i, line in enumerate(lines):
                if line.strip().startswith(("subgraph", "style", "class")):
                    continue
                for em in edge.finditer(line):
                    for group in (1, 2):
                        name = em.group(group)
                        if name in keywords:
                            continue
                        if name in labeled and i < labeled[name]:
                            findings.append(
                                f"{md}:{start + i}: `{name}` is used in an edge "
                                f"{labeled[name] - i} line(s) before its label"
                            )

    assert not findings, "Mermaid nodes used before their label:\n  " + "\n  ".join(
        sorted(set(findings))
    )
