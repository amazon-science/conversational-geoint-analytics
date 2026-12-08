"""No function accepts a parameter it never reads.

``profile_entity`` took ``bearing_col`` and ``time_col``, and
``score_entity_population`` took ``time_col``, and all three were documented as
working overrides and never read (#732). A caller passing one to work around a
differently-named column got no error and no effect — worse than a rejection,
because the parameter looks like the documented remedy. The `roots`
``ProfileEntity`` tool then advertised both to agents and passed them straight
through, so the dead parameters reached the agent-facing surface.

That class of defect is invisible: nothing fails, the call just does something
other than what the caller asked for. This module makes it fail.

**The exemption is interface conformance, not convenience.** A parameter may go
unread when the function is an abstract stub (a body of ``...``), or when it
overrides a stub of the same name from a base class — ``SpatialKernel.weights``
ignores ``observations`` and ``obs_idx`` because it holds fitted data, but
``Kernel.weights`` defines the signature every kernel must accept. Both are
derived from the code, so neither needs an allowlist: delete the ABC and the
exemption disappears with it.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

_PACKAGE_ROOT = (
    pathlib.Path(__file__).resolve().parents[1]
    / "fangorn"
    / "roots"
    / "geospatial"
    / "science"
)

_Func = ast.FunctionDef | ast.AsyncFunctionDef


def _sources() -> dict[pathlib.Path, ast.Module]:
    return {
        path: ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(_PACKAGE_ROOT.rglob("*.py"))
        if "__pycache__" not in path.parts
    }


_SOURCES = _sources()


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _is_stub(func: _Func) -> bool:
    """A body of ``...``, ``pass``, or ``raise NotImplementedError``."""
    body = [n for n in func.body if not _is_docstring(n)]
    if len(body) != 1:
        return False
    only = body[0]
    if isinstance(only, ast.Pass):
        return True
    if (
        isinstance(only, ast.Expr)
        and isinstance(only.value, ast.Constant)
        and only.value.value is Ellipsis
    ):
        return True
    return isinstance(only, ast.Raise) and "NotImplementedError" in ast.dump(only)


def _interface_methods() -> set[str]:
    """Method names declared as stubs on some class — i.e. required signatures."""
    names: set[str] = set()
    for tree in _SOURCES.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                names |= {
                    child.name
                    for child in node.body
                    if isinstance(child, _Func) and _is_stub(child)
                }
    return names


_INTERFACE_METHODS = _interface_methods()


def _functions() -> list[tuple[str, _Func, bool]]:
    """Every module-level function and method: (location, node, is_method)."""
    found: list[tuple[str, _Func, bool]] = []
    for path, tree in _SOURCES.items():
        where = path.relative_to(_PACKAGE_ROOT)
        for node in tree.body:
            if isinstance(node, _Func):
                found.append((f"{where}::{node.name}", node, False))
            elif isinstance(node, ast.ClassDef):
                found += [
                    (f"{where}::{node.name}.{child.name}", child, True)
                    for child in node.body
                    if isinstance(child, _Func)
                ]
    return found


_FUNCTIONS = _functions()


def _unread_parameters(func: _Func) -> list[str]:
    args = func.args
    declared = [
        a.arg
        for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)
        if a.arg not in ("self", "cls")
    ]
    read = {n.id for n in ast.walk(func) if isinstance(n, ast.Name)}
    return [name for name in declared if name not in read]


def test_the_scan_found_the_package():
    """Guard the guard: a bad path would make the check below vacuous."""
    assert len(_FUNCTIONS) >= 100, f"expected the package, found {len(_FUNCTIONS)}"
    assert _INTERFACE_METHODS, (
        "no interface stubs found — the exemption logic is broken"
    )


@pytest.mark.parametrize(
    ("where", "func", "is_method"), _FUNCTIONS, ids=[w for w, _, _ in _FUNCTIONS]
)
def test_no_parameter_is_accepted_and_ignored(where: str, func: _Func, is_method: bool):
    unread = _unread_parameters(func)
    if not unread:
        return
    if _is_stub(func):
        return  # an abstract signature; the implementations read these
    if is_method and func.name in _INTERFACE_METHODS:
        return  # conforming to a base class's signature
    pytest.fail(
        f"{where} accepts {unread} and never reads {'them' if len(unread) > 1 else 'it'}. "
        f"Honour the parameter or remove it — a silently ignored parameter is worse "
        f"than a rejected one, because it looks like the documented remedy (#732)."
    )


# The same defect read from the other end: a docstring that documents a parameter the
# signature does not accept. ``TransitionTableCache.cache_key`` documented
# ``sampling_interval_min`` and ``max_transitions`` — neither a parameter, neither in the
# key — so a caller would believe the resampling interval and a transition cap changed
# cache identity. It also named ``dataset_path`` for ``dataset_location``, which is the
# spelling a caller would then pass as a keyword and get a TypeError for.

_ARG_ENTRY = re.compile(
    r"^(?P<indent>[ \t]+)(?P<name>\*{0,2}\w+)\s*(?:\([^)]*\))?:", re.M
)

_ARG_BLOCK_ENDS = (
    "Returns:",
    "Raises:",
    "Yields:",
    "Attributes:",
    "Examples:",
    "Example:",
    "Notes:",
    "Note:",
    "References:",
)


def _documented_parameters(func: _Func) -> list[str]:
    """Names the docstring's ``Args:`` block claims the function accepts."""
    doc = ast.get_docstring(func)
    if not doc or "Args:" not in doc:
        return []
    block = doc.split("Args:", 1)[1]
    for end in _ARG_BLOCK_ENDS:
        block = block.split(f"\n{end}", 1)[0]
    entries = list(_ARG_ENTRY.finditer(block))
    if not entries:
        return []
    # Entries share one indent; anything deeper is a continuation line that happens to
    # contain a colon, not a second parameter.
    top = min(len(m["indent"]) for m in entries)
    return [m["name"].lstrip("*") for m in entries if len(m["indent"]) == top]


def _declared_parameters(func: _Func) -> set[str]:
    args = func.args
    names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names | {"self", "cls"}


def test_the_scan_parsed_documented_parameters():
    """Guard the guard: a parser that returns nothing would make the check vacuous."""
    with_args = sum(1 for _, func, _ in _FUNCTIONS if _documented_parameters(func))
    assert with_args >= 50, f"expected many Args: blocks, parsed {with_args}"


@pytest.mark.parametrize(
    ("where", "func"),
    [(where, func) for where, func, _ in _FUNCTIONS],
    ids=[where for where, _, _ in _FUNCTIONS],
)
def test_no_documented_parameter_is_absent(where: str, func: _Func):
    real = _declared_parameters(func)
    phantom = [name for name in _documented_parameters(func) if name not in real]
    if not phantom:
        return
    pytest.fail(
        f"{where} documents {phantom} under Args:, which its signature does not accept "
        f"(real parameters: {sorted(real - {'self', 'cls'})}). Document the parameters the "
        f"function has, or add the ones it claims — a documented parameter that does not "
        f"exist advertises a knob the caller cannot turn."
    )
