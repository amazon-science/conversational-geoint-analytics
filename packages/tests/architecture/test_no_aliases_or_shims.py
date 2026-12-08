"""One concept, one name — enforced.

`docs/glossary.md` is binding on the code. Two mechanisms let a second name for
one thing creep back in, and ruff can express neither as a general rule:

1. **An aliased first-party import.** `ICN001`'s `banned-aliases` can only name
   aliases one at a time, so it catches the ones we already know about; it cannot
   say "never alias a first-party import". `PLC0414` only catches `import X as X`.
2. **A re-export shim module.** A file whose whole job is to expose something
   under a different name. `xylem/domain/services/datastore.py` existed only to
   re-export `ObjectCatalogueService` as `AgentDataStore`, and the docs then cited
   whichever name the author had met first.

Both checks derive their inputs from the tree, so a new package needs no edit here.

Run with:
    uv run pytest packages/tests/architecture/
"""

from __future__ import annotations

import ast
import subprocess
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _first_party_packages() -> set[str]:
    """The importable top-level names this repo owns.

    Read from the setuptools ``include`` patterns of every workspace member under
    ``src/`` and ``packages/roots/``: ``fangorn.roots.platform*`` makes the top
    ``fangorn``, the namespace every first-party package lives under.
    """
    tops: set[str] = set()
    for pyproject in (
        *REPO_ROOT.glob("src/*/pyproject.toml"),
        *REPO_ROOT.glob("packages/roots/**/pyproject.toml"),
    ):
        setuptools = tomllib.loads(pyproject.read_text()).get("tool", {})
        find = setuptools.get("setuptools", {}).get("packages", {}).get("find", {})
        for pattern in find.get("include", []):
            top = pattern.rstrip("*").split(".")[0]
            assert (pyproject.parent / top).is_dir(), f"{pyproject}: no {top}/"
            tops.add(top)
    assert tops, "Found no first-party packages — update this test"
    return tops


def _tracked_python() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "*.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    # A path can be tracked but absent on disk mid-change (a staged-later
    # deletion), so existence is checked rather than assumed.
    return [
        REPO_ROOT / f
        for f in out
        if "node_modules" not in f and (REPO_ROOT / f).is_file()
    ]


# An alias is legitimate when it disambiguates two things that genuinely collide,
# rather than giving one thing a second name. Each entry needs that reason.
ALLOWED_ALIASES: dict[str, str] = {
    # Router aggregation: several modules each export a symbol named `router`,
    # and one module combines them. The alias names which is which.
    "servers_router": "one of several routers combined in one module",
    "tools_router": "one of several routers combined in one module",
    "invoke_router": "one of several routers combined in one module",
    "audit_router": "one of several routers combined in one module",
    # The alias states which context source is meant; the module also deals with
    # an MCP-session context, so the bare name would be ambiguous at the call site.
    "get_http_request_context": "distinguishes the HTTP context from the MCP one",
}


def test_no_aliased_first_party_imports() -> None:
    """A first-party import must use the name the definition uses.

    Renaming on import is how `AgentDataStore`, `WorkspaceOutput`,
    `InvokeToolResponse`, `EC`, `compute_ade`, `compute_bearing` and `_resolve_col`
    each became a second name for something that already had one.
    """
    first_party = _first_party_packages()
    offenders: list[str] = []

    for path in _tracked_python():
        rel = path.relative_to(REPO_ROOT).as_posix()
        # Production code only. A test that does `import x.y as mod` to monkeypatch
        # a module attribute is the idiom for that job, not a second name for a
        # concept — and there are ~30 of them.
        if (
            "/tests/" in rel
            or rel.startswith("tests/")
            or path.name.startswith("test_")
        ):
            continue
        try:
            tree = ast.parse(path.read_text(errors="replace"))
        except SyntaxError:
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                root = (node.module or "").split(".")[0]
            elif isinstance(node, ast.Import):
                root = None
            else:
                continue

            for alias in node.names:
                if alias.asname is None or alias.asname in ALLOWED_ALIASES:
                    continue
                module_root = root if root is not None else alias.name.split(".")[0]
                if module_root not in first_party:
                    continue  # third-party conventions (np, pd, pa) are fine
                offenders.append(
                    f"{rel}:{node.lineno}: `{alias.name} as {alias.asname}` "
                    f"— use `{alias.name}`, or add a reason to ALLOWED_ALIASES"
                )

    assert not offenders, (
        "Aliased first-party imports (one concept, one name):\n  "
        + "\n  ".join(offenders)
    )


def test_no_reexport_shim_modules() -> None:
    """A non-`__init__` module must define something, not just rename imports.

    `__init__.py` is exempt: re-exporting a package's public API is its job, and
    the repo standard asks for an explicit `__all__` there.
    """
    offenders: list[str] = []

    for path in _tracked_python():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if path.name == "__init__.py" or "/tests/" in rel or rel.startswith("tests/"):
            continue
        try:
            tree = ast.parse(path.read_text(errors="replace"))
        except SyntaxError:
            continue

        defines = any(
            isinstance(
                n,
                (
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                    ast.ClassDef,
                    # A module-level binding is a definition too: routes/gateway.py
                    # builds a `router` and mounts three others onto it.
                    ast.Assign,
                    ast.AnnAssign,
                ),
            )
            for n in tree.body
            # `__all__` alone does not make a module more than a re-export.
            if not (
                isinstance(n, ast.Assign)
                and any(
                    isinstance(tg, ast.Name) and tg.id == "__all__" for tg in n.targets
                )
            )
        )
        if defines:
            continue

        imports = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        if not imports:
            continue

        # Only assignments are __all__ / constants; nothing is defined here. If it
        # also re-exports under a new name, it exists solely to rename.
        renames = [
            a.asname
            for n in imports
            for a in n.names
            if a.asname is not None and a.asname != a.name
        ]
        if renames:
            offenders.append(
                f"{rel}: re-exports {renames} under new names and defines nothing "
                f"— import from the defining module instead"
            )

    assert not offenders, "Re-export shim modules:\n  " + "\n  ".join(offenders)


def test_first_party_is_the_fangorn_namespace() -> None:
    """Guard against a vacuous pass: every first-party package is ``fangorn.*``."""
    assert _first_party_packages() == {"fangorn"}
