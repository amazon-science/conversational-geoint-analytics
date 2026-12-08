"""Guard: every test in this directory must exercise Fangorn code.

#742 found 11 tests in ``test_corroboration.py`` that asserted nothing about
Fangorn. Four of them were literally ``assert 5 > 2`` and
``assert within_meters >= 0`` — checks on values the test itself had just
written. Two exercised the ``h3`` library. Five constructed a ``WorkspaceObject``
and asserted back the field values passed to the constructor, which tests
Pydantic. All 14 tests in that file could be deleted for zero coverage change,
which is what made them dangerous: they inflated the test count and the
appearance of coverage for ``corroboration.py`` while providing no signal.

This test makes that class of test fail loudly instead of accumulating.

**How it decides.** For each test function it builds a call graph over the
module's own helpers, fixtures and ``self._helper()`` methods, then asks whether
any path reaches a symbol imported from a first-party package. Four things count
as reaching Fangorn:

1. calling an imported first-party function or method;
2. calling a local helper (or consuming a module-level fixture) that does;
3. passing a first-party symbol *into* something, e.g.
   ``inspect.getsource(density)`` or ``hasattr(density, "_guess_entity_col")`` —
   the stdlib call is incidental, production code is the subject;
4. asserting on an attribute of a first-party symbol the test did not itself
   construct, e.g. ``SpatialAnalyticsWorkerConfig.model_config["env_prefix"]``.

Constructing a first-party Pydantic model is deliberately *not* enough on its
own: ``WorkspaceObject(id="x").id == "x"`` restates the test's own literal.

**It is built to under-report.** Every ambiguous case resolves to "reaches
Fangorn", because a meta-test that fails on healthy tests would be deleted
rather than obeyed. It will not catch a weak assertion (``assert result``) or an
oracle derived from the code under test — those need mutation testing, and are
what the pass documented in 506e2b71 was for. It catches only the specific
failure #742 describes: a test that never touches the code it claims to cover.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).parent

# Every first-party package lives under the ``fangorn`` namespace.
FIRST_PARTY = ("fangorn",)

# Types whose construction alone does not constitute exercising Fangorn: the
# test supplies the field values it then asserts.
MODEL_ONLY = frozenset({
    "DataStructure",
    "Dimensions",
    "ErrorCode",
    "ErrorData",
    "ObjectProvenance",
    "SpatialInfo",
    "TemporalInfo",
    "WorkspaceObject",
})

# Tests that legitimately exercise only a third-party library. Each entry needs
# a reason, and the reason has to be about *Fangorn* depending on the behaviour
# being pinned — not merely that the test is nice to have.
ALLOWED: dict[str, str] = {}


def _root_name(node: ast.expr) -> str | None:
    """The leftmost ``Name`` of a possibly-dotted expression."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


class _Analyser:
    """Per-module call-graph analysis of which tests reach Fangorn code."""

    def __init__(self, path: Path) -> None:
        self.path = path
        tree = ast.parse(path.read_text())
        self.tree = tree

        self.first_party: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module.split(".")[0] in FIRST_PARTY:
                    for alias in node.names:
                        self.first_party[alias.asname or alias.name] = module
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in FIRST_PARTY:
                        bound = alias.asname or alias.name.split(".")[0]
                        self.first_party[bound] = alias.name

        # Every def reachable by bare name, module-level or on a class.
        self.funcs: dict[str, ast.AST] = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.funcs[node.name] = node
        for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
            for node in cls.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.funcs.setdefault(node.name, node)

        # Module-level ``NAME = helper(...)`` fixtures, built once and shared.
        self.bindings: dict[str, ast.Call] = {
            target.id: node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
            for target in node.targets
            if isinstance(target, ast.Name)
        }

    def _reaches(self, fn: ast.AST, seen: frozenset[str]) -> tuple[bool, bool]:
        """Return ``(calls_fangorn, constructs_fangorn_model_only)``."""
        calls = False
        model = False
        constructed: set[str] = set()
        fixtures: set[str] = set()

        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and node.id in self.bindings:
                fixtures.add(node.id)
            if not isinstance(node, ast.Call):
                continue

            name = _root_name(node.func)

            # self._helper() / cls._helper(): resolve the attribute, not the base.
            if (
                isinstance(node.func, ast.Attribute)
                and name in {"self", "cls"}
                and node.func.attr in self.funcs
                and node.func.attr not in seen
            ):
                sub = self._reaches(self.funcs[node.func.attr], seen | {node.func.attr})
                calls, model = calls or sub[0], model or sub[1]
                continue

            if name is None:
                continue

            # Production code passed *into* a call is the subject of that call.
            for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                if isinstance(arg, (ast.Name, ast.Attribute)):
                    base = _root_name(arg)
                    if base in self.first_party and base not in MODEL_ONLY:
                        calls = True

            if name in self.first_party:
                if name in MODEL_ONLY:
                    model = True
                    constructed.add(name)
                else:
                    calls = True
            elif name in self.funcs and name not in seen:
                sub = self._reaches(self.funcs[name], seen | {name})
                calls, model = calls or sub[0], model or sub[1]

            if isinstance(node.func, ast.Attribute):
                base = _root_name(node.func)
                if base in self.first_party and base not in MODEL_ONLY:
                    calls = True

        for fixture in fixtures - seen:
            sub = self._reaches(self.bindings[fixture], seen | {fixture})
            calls, model = calls or sub[0], model or sub[1]

        # Asserting on an attribute of a first-party symbol the test never
        # constructed is a claim about Fangorn. Restricted to asserts, so an
        # incidental DataStructure.STRUCTURED in a fixture does not count.
        for node in ast.walk(fn):
            if not isinstance(node, ast.Assert):
                continue
            for sub_node in ast.walk(node):
                if isinstance(sub_node, ast.Attribute):
                    base = _root_name(sub_node)
                    if base in self.first_party and base not in constructed:
                        calls = True

        return calls, model

    def tautological_tests(self) -> list[tuple[str, int, bool]]:
        """``(qualified_name, lineno, constructs_a_model)`` per failing test."""
        failures = []
        scopes: list[ast.ClassDef | None] = [
            None,
            *(n for n in self.tree.body if isinstance(n, ast.ClassDef)),
        ]
        for scope in scopes:
            body = self.tree.body if scope is None else scope.body
            prefix = "" if scope is None else f"{scope.name}::"
            for fn in body:
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if not fn.name.startswith("test"):
                    continue
                # A fixture requested by name is part of what the test runs.
                nodes = [
                    fn,
                    *(self.funcs[a.arg] for a in fn.args.args if a.arg in self.funcs),
                ]
                calls = model = False
                for node in nodes:
                    sub = self._reaches(node, frozenset())
                    calls, model = calls or sub[0], model or sub[1]
                if not calls:
                    failures.append((f"{prefix}{fn.name}", fn.lineno, model))
        return failures


#: This module is survey machinery: it reads other tests as source, so it calls
#: no production code by construction and must not survey itself.
_SELF = Path(__file__).name

_TEST_FILES = sorted(p for p in TESTS_DIR.glob("test_*.py") if p.name != _SELF)


def test_the_survey_finds_test_files_to_check():
    """Guard the guard: a bad glob would make every check below vacuous."""
    assert len(_TEST_FILES) >= 10, (
        f"expected the spatial analytics suite, found {len(_TEST_FILES)} files"
    )


@pytest.mark.parametrize("path", _TEST_FILES, ids=lambda p: p.name)
def test_every_test_exercises_fangorn_code(path: Path):
    """No test may assert only about its own literals or a third-party library."""
    offenders = [
        (name, lineno, model)
        for name, lineno, model in _Analyser(path).tautological_tests()
        if f"{path.name}::{name}" not in ALLOWED
    ]
    if not offenders:
        return

    lines = [
        f"{len(offenders)} test(s) in {path.name} never reach Fangorn code, so "
        f"they cannot fail when Fangorn changes:",
        "",
    ]
    for name, lineno, model in offenders:
        why = (
            "constructs a Fangorn model and asserts the values it passed in"
            if model
            else "asserts only about its own literals or a third-party library"
        )
        lines.append(f"  {path.name}:{lineno}  {name}\n      {why}")
    lines += [
        "",
        "Fix by calling the production code the test claims to cover. If the "
        "test legitimately pins third-party behaviour that Fangorn depends on, "
        "add it to ALLOWED in this file with a reason naming that dependency.",
    ]
    pytest.fail("\n".join(lines))


def test_allowlist_entries_are_still_needed():
    """A stale allowlist would silently permit a future tautology under the
    same name, so an entry that no longer trips the check must be removed."""
    flagged = {
        f"{path.name}::{name}"
        for path in _TEST_FILES
        for name, _, _ in _Analyser(path).tautological_tests()
    }
    stale = sorted(set(ALLOWED) - flagged)
    assert not stale, f"remove these obsolete ALLOWED entries: {stale}"


def test_allowlist_entries_state_a_reason():
    for key, reason in ALLOWED.items():
        assert len(reason.split()) >= 10, (
            f"ALLOWED[{key!r}] needs a reason explaining what Fangorn behaviour "
            f"depends on the third-party property being pinned"
        )
