"""Move every first-party Python package under the ``fangorn`` namespace.

See ``docs/adrs/2026/q4/fangorn-namespace-packages.md``. Run from the repository
root with ``python3 scripts/codemods/fangorn_namespace.py``. It is idempotent: a
branch cut before the rename can rerun it to move its own new files and rewrite
its own new references instead of resolving conflicts by hand.

Phases:

1. Move each package's files one level deeper (``src/xylem/xylem/`` becomes
   ``src/xylem/fangorn/xylem/``) and drop the ``__init__.py`` files that would
   sit at a namespace level.
2. Rewrite references in tracked text files: in-package paths, ``import`` and
   ``from`` statements, dotted module paths that resolve to a real module, the
   unambiguous ``roots_<domain>`` and ``fangorn_science`` names, and
   distribution names where a distribution is meant (``[project] name``,
   dependency lists, ``[tool.uv.sources]``, ``--package``).

Bare ``heartwood``/``xylem``/``entmoot``/``warden``/``roots`` words are left
alone: they are also service, route, Helm and SQL schema names.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
import tokenize
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

# (distribution directory, old package directory name, new package path, old
# import name, new import name, old distribution, new distribution)
PACKAGES = [
    ("src/heartwood", "heartwood", "fangorn/heartwood", "heartwood",
     "fangorn.heartwood", "heartwood", "fangorn-heartwood"),
    ("src/warden", "warden", "fangorn/warden", "warden",
     "fangorn.warden", "warden", "fangorn-warden"),
    ("src/xylem", "xylem", "fangorn/xylem", "xylem",
     "fangorn.xylem", "xylem", "fangorn-xylem"),
    ("src/entmoot", "entmoot", "fangorn/entmoot", "entmoot",
     "fangorn.entmoot", "entmoot", "fangorn-entmoot"),
    ("src/roots", "roots", "fangorn/roots/core", "roots",
     "fangorn.roots.core", "roots", "fangorn-roots-core"),
    ("packages/roots/platform", "roots_platform", "fangorn/roots/platform",
     "roots_platform", "fangorn.roots.platform", "roots-platform",
     "fangorn-roots-platform"),
    ("packages/roots/connectors", "roots_connectors", "fangorn/roots/connectors",
     "roots_connectors", "fangorn.roots.connectors", "roots-connectors",
     "fangorn-roots-connectors"),
    ("packages/roots/text", "roots_text", "fangorn/roots/text",
     "roots_text", "fangorn.roots.text", "roots-text", "fangorn-roots-text"),
    ("packages/roots/geospatial", "roots_geospatial", "fangorn/roots/geospatial",
     "roots_geospatial", "fangorn.roots.geospatial", "roots-geospatial",
     "fangorn-roots-geospatial"),
    ("packages/roots/mlops", "roots_mlops", "fangorn/roots/mlops",
     "roots_mlops", "fangorn.roots.mlops", "roots-mlops", "fangorn-roots-mlops"),
]  # fmt: skip

# The science library also changes distribution directory.
SCIENCE_OLD_DIST_DIR = "packages/roots/geospatial/fangorn_science"
SCIENCE_NEW_DIST_DIR = "packages/roots/geospatial/science"
SCIENCE = (
    SCIENCE_NEW_DIST_DIR, "fangorn_science", "fangorn/roots/geospatial/science",
    "fangorn_science", "fangorn.roots.geospatial.science", "fangorn-science",
    "fangorn-roots-geospatial-science",
)  # fmt: skip

# Directories that become namespace levels: an ``__init__.py`` here would hide
# every other distribution contributing to the namespace.
NAMESPACE_INIT_DIRS = [
    f"{dist_dir}/fangorn/roots/{domain}"
    for dist_dir, _, path, *_ in PACKAGES
    if path.startswith("fangorn/roots/") and (domain := path.split("/")[2]) != "core"
]

# Dated records keep the names they were written with; generated files are
# regenerated, not rewritten.
EXCLUDED_PREFIXES = (
    # Files that spell pre-rename names on purpose: dated records and the
    # tests and tools that check or replay them.
    "packages/tests/architecture/test_no_pre_namespace_names.py",
    "packages/tests/architecture/test_roots_no_pre_split_paths.py",
    "packages/tests/migrations/test_retire_pre_namespace_rate_limit_keys.py",
    "packages/tests/migrations/test_retire_pre_namespace_server_ids.py",
    "docs/adrs/",
    "docs/investigations/",
    "scripts/codemods/",
    "Fangorn-baseline-check/",
)
EXCLUDED_NAMES = {
    "uv.lock",
    "package-lock.json",
    "CHANGELOG.md",
    "CHANGELOG.archive.md",
}
EXCLUDED_SUFFIXES = (".sql", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf",
                     ".parquet", ".zip", ".gz", ".whl", ".pkl", ".woff", ".woff2")  # fmt: skip


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout


# --------------------------------------------------------------------------
# Phase 1: moves
# --------------------------------------------------------------------------


def _move_tree(old: str, new: str) -> None:
    """``git mv`` every tracked file under ``old`` to the same place under ``new``."""
    files = [f for f in _git("ls-files", "-z", "--", old).split("\0") if f]
    for src in files:
        dst = new + src[len(old) :]
        (REPO / dst).parent.mkdir(parents=True, exist_ok=True)
        _git("mv", "-k", src, dst)


def _remove_build_leftovers(directory: Path) -> None:
    """Delete a moved-out directory left holding only caches and ``egg-info``.

    Left in place, ``src/entmoot/entmoot/__pycache__`` makes ``entmoot`` import
    as an empty namespace package.
    """
    if not directory.is_dir():
        return
    leftovers = [
        f
        for f in directory.rglob("*")
        if f.is_file()
        and "__pycache__" not in f.parts
        and not any(part.endswith(".egg-info") for part in f.parts)
    ]
    if leftovers:
        print(f"keeping {directory}: {len(leftovers)} non-build files", file=sys.stderr)
        return
    shutil.rmtree(directory)


def move_packages() -> None:
    if (REPO / SCIENCE_OLD_DIST_DIR).exists():
        _move_tree(SCIENCE_OLD_DIST_DIR + "/", SCIENCE_NEW_DIST_DIR + "/")
    for dist_dir, old_dir, new_path, *_ in [*PACKAGES, SCIENCE]:
        _move_tree(f"{dist_dir}/{old_dir}/", f"{dist_dir}/{new_path}/")
    for dist_dir, old_dir, *_ in [*PACKAGES, SCIENCE]:
        _remove_build_leftovers(REPO / dist_dir / old_dir)
        _remove_build_leftovers(REPO / dist_dir / f"{old_dir}.egg-info")
    _remove_build_leftovers(REPO / SCIENCE_OLD_DIST_DIR)
    for directory in NAMESPACE_INIT_DIRS:
        init = REPO / directory / "__init__.py"
        if init.exists():
            _git("rm", "-q", "-f", str(init.relative_to(REPO)))


# --------------------------------------------------------------------------
# Phase 2: references
# --------------------------------------------------------------------------


def _top_level_names(package_dir: Path) -> set[str]:
    """Submodules, subpackages and public names a dotted path may continue with."""
    names = {p.stem for p in package_dir.glob("*.py") if p.stem != "__init__"}
    names |= {p.name for p in package_dir.iterdir() if p.is_dir() and _is_package(p)}
    init = package_dir / "__init__.py"
    if init.exists():
        text = init.read_text()
        names |= set(re.findall(r"^(?:def|class|async def) (\w+)", text, re.M))
        names |= set(re.findall(r"^(\w+)\s*[:=]", text, re.M))
        names |= set(re.findall(r"^\s+\"(\w+)\",?$", text, re.M))
        names |= set(re.findall(r"import (?:\(\s*)?([\w ,\n]+)\)?", text))
        names = {n.strip() for chunk in names for n in chunk.split(",")}
    names = {n for n in names if n.isidentifier() and not n.startswith("__")}
    # ``import xylem`` becomes ``import fangorn.xylem``, which binds ``fangorn``,
    # so module attributes read off the bare name must be rewritten too.
    return names | {"__file__", "__path__", "__name__", "__version__", "__all__"}


PACKAGE_DIRS: dict[str, Path] = {}


def _is_package(directory: Path) -> bool:
    """A directory is code if it holds Python, not only data (``entmoot/skills``)."""
    return (directory / "__init__.py").exists() or any(directory.glob("*.py"))


def _resolves(package: Path, chain: list[str], exported: set[str]) -> bool:
    """Whether ``<package>.<chain>`` names real code rather than a same-word use.

    Walks the chain through subpackages and modules; whatever follows a module is
    an attribute. ``entmoot.skills`` (a SQL table, and a data directory) and
    ``entmoot.skills.seed_builtins`` (a lock key) do not resolve.
    """
    current = package
    for index, segment in enumerate(chain):
        if (current / segment).is_dir() and _is_package(current / segment):
            current = current / segment
            continue
        if (current / f"{segment}.py").exists():
            return True
        if index == 0:
            return segment in exported
        return (current / "__init__.py").exists()
    return _is_package(current)


def _build_rules() -> tuple[list[tuple[re.Pattern[str], str]], dict, dict]:
    path_rules: list[tuple[re.Pattern[str], str]] = []
    # The science distribution directory first, so its inner path rule sees the
    # new directory name.
    path_rules.append((
        re.compile(rf"(?<![\w/]){re.escape(SCIENCE_OLD_DIST_DIR)}/fangorn_science\b"),
        f"{SCIENCE_NEW_DIST_DIR}/fangorn/roots/geospatial/science",
    ))
    path_rules.append((
        re.compile(rf"(?<![\w/]){re.escape(SCIENCE_OLD_DIST_DIR)}\b"),
        SCIENCE_NEW_DIST_DIR,
    ))
    for dist_dir, old_dir, new_path, *_ in PACKAGES:
        # ``src/xylem/xylem`` (also inside ``/app/src/xylem/xylem``).
        path_rules.append((
            re.compile(rf"(?<![\w-]){re.escape(dist_dir)}/{old_dir}(?![\w-])"),
            f"{dist_dir}/{new_path}",
        ))

    continuations: dict[str, set[str]] = {}
    new_names: dict[str, str] = {}
    for dist_dir, _, new_path, old_name, new_name, *_ in [*PACKAGES, SCIENCE]:
        continuations[old_name] = _top_level_names(REPO / dist_dir / new_path)
        PACKAGE_DIRS[old_name] = REPO / dist_dir / new_path
        new_names[old_name] = new_name
    return path_rules, continuations, new_names


_UNAMBIGUOUS = (
    "roots_platform",
    "roots_connectors",
    "roots_text",
    "roots_geospatial",
    "roots_mlops",
    "fangorn_science",
)


def _string_and_comment_spans(text: str) -> list[tuple[int, int]] | None:
    """Character spans of string literals and comments, or None if untokenizable.

    None means "treat everything as prose", the pre-tokenizer behaviour.
    """
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    kinds = {tokenize.STRING, tokenize.COMMENT}
    kinds |= {getattr(tokenize, "FSTRING_MIDDLE", tokenize.STRING)}
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return None
    return [
        (offsets[t.start[0] - 1] + t.start[1], offsets[t.end[0] - 1] + t.end[1])
        for t in tokens
        if t.type in kinds
    ]


def rewrite_text(
    text: str,
    path_rules: list[tuple[re.Pattern[str], str]],
    continuations: dict[str, set[str]],
    new_names: dict[str, str],
    *,
    is_python: bool,
    keep_quoted_names: bool = False,
) -> str:
    for pattern, replacement in path_rules:
        text = pattern.sub(replacement, text)

    names = sorted(new_names, key=len, reverse=True)
    alternation = "|".join(map(re.escape, names))

    # Names bound by a plain ``import x`` (or ``import x.y``): only in files that
    # bind them can a bare ``x.y`` in code be the module rather than a local
    # variable (``xylem.client.get`` on a fixture named ``xylem``).
    plain_imports = (
        set(
            re.findall(
                rf"^\s*import\s+({'|'.join(map(re.escape, new_names))})\b(?!\s+as)",
                text,
                re.M,
            )
        )
        if is_python
        else set()
    )

    # ``import x`` / ``import x.y`` / ``from x import`` / ``from x.y import``.
    if is_python:
        text = re.sub(
            rf"^(\s*(?:from|import)\s+)({alternation})(?=[\s.,;]|$)",
            lambda m: m.group(1) + new_names[m.group(2)],
            text,
            flags=re.M,
        )

    # ``x.y`` where ``y`` really continues package ``x``. Not preceded by a word
    # character, ``.``, ``/``, ``-`` or ``$`` (so ``foo.xylem.api``,
    # ``/xylem.api``, ``roots-mlops.x`` and already-rewritten paths are left).
    prose = _string_and_comment_spans(text) if is_python else None

    def dotted(match: re.Match[str]) -> str:
        old, chain = match.group(1), match.group(2).split(".")[1:]
        in_code = prose is not None and not any(
            start <= match.start() < end for start, end in prose
        )
        if in_code and old not in plain_imports and old not in _UNAMBIGUOUS:
            return match.group(0)
        if old in _UNAMBIGUOUS or _resolves(
            PACKAGE_DIRS[old], chain, continuations[old]
        ):
            return f"{new_names[old]}{match.group(2)}"
        return match.group(0)

    text = re.sub(
        rf"(?<![\w./$-])({alternation})((?:\.[A-Za-z_]\w*)+)",
        dotted,
        text,
    )

    # The unambiguous names alone (``"roots_mlops"``, ``fangorn_science``). A
    # name quoted on its own is a service key in the integration fixtures
    # (``require_roots_mlops`` is generated from it), not a module.
    quoted_is_key = keep_quoted_names

    def bare(match: re.Match[str]) -> str:
        before, after = text[match.start() - 1 : match.start()], text[match.end() :][:1]
        if quoted_is_key and before in "\"'" and before and after == before:
            return match.group(0)
        if after == "/":
            # A path into the package (``fangorn_science/kde/``), not a module.
            return new_names[match.group(1)].replace(".", "/")
        return new_names[match.group(1)]

    text = re.sub(
        rf"(?<![\w./$-])({'|'.join(_UNAMBIGUOUS)})(?![\w-])",
        bare,
        text,
    )
    return text


def rewrite_distribution_names(text: str, path: str) -> str:
    renames = {old: new for *_, old, new in [*PACKAGES, SCIENCE]}
    alternation = "|".join(map(re.escape, sorted(renames, key=len, reverse=True)))
    # ``--package xylem`` on any command line.
    text = re.sub(
        rf"(--package[ =])({alternation})(?![\w-])",
        lambda m: m.group(1) + renames[m.group(2)],
        text,
    )
    if not path.endswith("pyproject.toml"):
        return text
    # ``name = "xylem"`` in ``[project]``.
    text = re.sub(
        rf'^(name\s*=\s*")({alternation})(")',
        lambda m: m.group(1) + renames[m.group(2)] + m.group(3),
        text,
        flags=re.M,
    )
    # ``xylem = { workspace = true }`` in ``[tool.uv.sources]``.
    text = re.sub(
        rf"^({alternation})(\s*=\s*\{{\s*workspace\s*=\s*true\s*\}})",
        lambda m: renames[m.group(1)] + m.group(2),
        text,
        flags=re.M,
    )
    # ``"heartwood[mcp,aws]"``, ``"roots"``, ``"fangorn-science"`` as
    # requirements: only inside a requirement list, never in an import-linter
    # ``root_packages`` list, which names modules.
    requirement = re.compile(
        rf'^(\s*")({alternation})((?:\[[\w,\s-]*\])?(?:\s*[<>=!~;][^"]*)?")'
    )
    imports = {old: new for *_, old, new, _, _ in [*PACKAGES, SCIENCE]}
    modules = "|".join(map(re.escape, sorted(imports, key=len, reverse=True)))
    out, section, in_requirements = [], "", False
    for line in text.splitlines(keepends=True):
        header = re.match(r"^\[([^\]]+)\]\s*$", line)
        if header:
            section, in_requirements = header.group(1), False
        elif re.match(r"^\s*[\w.-]+\s*=\s*\[", line):
            key = line.split("=", 1)[0].strip()
            in_requirements = (section == "project" and key == "dependencies") or (
                section in ("project.optional-dependencies", "dependency-groups")
            )
        if section == "tool.setuptools.packages.find":
            # ``include = ["xylem*"]`` names import packages.
            line = re.sub(
                rf'"({modules})(\*?)"',
                lambda m: f'"{imports[m.group(1)]}{m.group(2)}"',
                line,
            )
        if section == "tool.setuptools.package-data":
            line = re.sub(
                rf'^"({modules})"(\s*=)',
                lambda m: f'"{imports[m.group(1)]}"{m.group(2)}',
                line,
            )
        if in_requirements:
            line = requirement.sub(
                lambda m: m.group(1) + renames[m.group(2)] + m.group(3), line
            )
            line = re.sub(
                rf'(\[\s*|,\s*)"({alternation})((?:\[[\w,\s-]*\])?)"',
                lambda m: f'{m.group(1)}"{renames[m.group(2)]}{m.group(3)}"',
                line,
            )
        if re.match(r"^\s*\]", line):
            in_requirements = False
        out.append(line)
    return "".join(out)


def rewrite_references() -> list[str]:
    path_rules, continuations, new_names = _build_rules()
    changed = []
    for rel in _git("ls-files", "-z").split("\0"):
        if not rel or rel.startswith(EXCLUDED_PREFIXES):
            continue
        if Path(rel).name in EXCLUDED_NAMES or rel.endswith(EXCLUDED_SUFFIXES):
            continue
        path = REPO / rel
        if path.is_symlink() or not path.is_file():
            continue
        try:
            original = path.read_text()
        except UnicodeDecodeError:
            continue
        text = rewrite_text(
            original,
            path_rules,
            continuations,
            new_names,
            is_python=rel.endswith((".py", ".pyi")),
            keep_quoted_names=rel.startswith("packages/tests/integration/"),
        )
        text = rewrite_distribution_names(text, rel)
        if text != original:
            path.write_text(text)
            changed.append(rel)
    return changed


def main() -> int:
    move_packages()
    changed = rewrite_references()
    print(f"rewrote {len(changed)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
