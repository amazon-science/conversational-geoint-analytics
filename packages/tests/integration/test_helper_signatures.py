"""Static consistency checks over the integration suite's own helpers.

These are pure AST checks — no cluster, no marker — because they guard a class of
bug that only shows up minutes into a live run and reads like an infrastructure
problem when it does.

All three were real during the scripts/alerts move to entmoot, where helper
signatures gained an ``entmoot_url`` parameter:

1. a positional ``xylem_url`` passed where the callee now expects ``entmoot_url``
   — both are valid identifiers, so ruff sees nothing, and the test fails with a
   bare ``404 Not Found`` from a service that no longer serves the route;
2. a parameter inserted BEFORE ``self`` on a test method — pytest then treats
   ``self`` as a fixture request and errors with ``fixture 'self' not found``;
3. a parameter added to a nested closure that already captured the value, breaking
   every call site with ``missing 1 required positional argument``.

Signatures are matched by name, so a ``@pytest.fixture`` is left out: pytest
refuses a direct call to one, and a test calling a name that is a fixture is
calling the value the fixture yielded (a factory closure), not the fixture.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.static

INTEGRATION_ROOT = Path(__file__).parent


def _python_files() -> list[Path]:
    return sorted(
        p for p in INTEGRATION_ROOT.rglob("*.py") if "__pycache__" not in p.parts
    )


def _is_fixture(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether ``node`` is decorated ``@pytest.fixture`` (called or bare)."""
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = (
            target.attr
            if isinstance(target, ast.Attribute)
            else getattr(target, "id", None)
        )
        if name == "fixture":
            return True
    return False


def _helper_defs(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Every function a call site can name directly — fixtures excluded."""
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not _is_fixture(n)
    ]


def test_self_is_the_first_parameter_of_every_test_method() -> None:
    """A parameter before ``self`` makes pytest look for a ``self`` fixture."""
    offenders: list[str] = []
    for path in _python_files():
        tree = ast.parse(path.read_text())
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            for member in cls.body:
                if not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                names = [a.arg for a in member.args.args]
                if "self" in names and names[0] != "self":
                    offenders.append(
                        f"{path.name}:{member.lineno} {cls.name}.{member.name} "
                        f"-> {names[:3]}"
                    )
    assert not offenders, (
        "`self` must be the first parameter; pytest reads a preceding one as a "
        "fixture request and errors with \"fixture 'self' not found\":\n  "
        + "\n  ".join(offenders)
    )


def test_no_call_passes_the_wrong_service_url_positionally() -> None:
    """``xylem_url`` where the callee wants ``entmoot_url`` is a silent 404."""
    offenders: list[str] = []
    for path in _python_files():
        tree = ast.parse(path.read_text())
        signatures = {n.name: [a.arg for a in n.args.args] for n in _helper_defs(tree)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = (
                node.func.attr
                if isinstance(node.func, ast.Attribute)
                else getattr(node.func, "id", None)
            )
            params = signatures.get(name)
            if not params:
                continue
            for index, arg in enumerate(node.args):
                if not isinstance(arg, ast.Name) or index >= len(params):
                    continue
                want = params[index]
                # Only flag a genuine SERVICE mismatch. A caller may legitimately
                # narrow a generic parameter (`caps_mcp_url` -> `mcp_url`); what is
                # never right is handing one service's base URL to a parameter
                # named for a different service.
                services = {"xylem", "entmoot", "warden"}
                arg_svc = {s for s in services if s in arg.id}
                want_svc = {s for s in services if s in want}
                if arg_svc and want_svc and arg_svc != want_svc:
                    offenders.append(
                        f"{path.name}:{node.lineno} {name}(arg{index}={arg.id}, "
                        f"expects {want})"
                    )
    assert not offenders, (
        "a positional service-URL argument does not match the callee's parameter "
        "— the call reaches the wrong service:\n  " + "\n  ".join(offenders)
    )


def test_local_helper_calls_supply_every_required_argument() -> None:
    """Catches a parameter added to a helper without updating its callers."""
    offenders: list[str] = []
    for path in _python_files():
        tree = ast.parse(path.read_text())
        signatures = {
            n.name: (len(n.args.args), len(n.args.defaults)) for n in _helper_defs(tree)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None)
            if name not in signatures:
                continue
            total, defaulted = signatures[name]
            required = total - defaulted
            supplied = len(node.args) + len(node.keywords)
            # Starred args make the count unknowable — skip rather than guess.
            if any(isinstance(a, ast.Starred) for a in node.args):
                continue
            if supplied < required:
                offenders.append(
                    f"{path.name}:{node.lineno} {name} given {supplied}, "
                    f"needs {required}"
                )
    assert not offenders, (
        "helper called with too few arguments — a signature changed and a caller "
        "did not:\n  " + "\n  ".join(offenders)
    )
