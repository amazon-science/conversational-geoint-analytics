"""Every public dict-returning function must document the keys it returns.

The package's return contracts live in prose, so they drift: a function gains a
key, or an error path starts returning ``{"error": ...}``, and no docstring
follows. That has already cost real defects elsewhere in this codebase — a tool
advertised ten output columns it never emitted, because the contract was a
sentence rather than a type.

This module is the guard. It walks every public function in ``fangorn.roots.geospatial.science``
whose annotation says it returns a ``dict``, extracts the string keys the body
can actually place in that dict, and requires each one to appear in the
docstring. It intentionally checks for the key *name* rather than a particular
docstring layout, so it constrains the contract without dictating formatting.

Two escape hatches, both deliberately narrow:

* ``_DYNAMIC_KEY_FUNCTIONS`` — functions whose keys are computed from the
  caller's input (a column name, a measure name), so no fixed set exists.
* ``_ALLOWED_UNDOCUMENTED`` — keys that are genuinely internal or obvious. Each
  entry needs a reason; the aim is for this to shrink, not grow.

If this test fails on a function you just changed, document the new key rather
than adding it to the allowlist.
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

# Keys are derived from caller-supplied names, so there is no fixed contract to
# document. The docstring must still describe the shape in prose.
_DYNAMIC_KEY_FUNCTIONS = frozenset({
    "catalog",  # one entry per exported symbol
    "resolve_cols",  # one entry per requested column role
    "build_grid",  # documented, but keys mirror the grid axes
})

# {function: {key: reason}} — every exemption must carry a justification.
_ALLOWED_UNDOCUMENTED: dict[str, dict[str, str]] = {}


def _iter_public_functions():
    """Yield (relative_path, ast node) for every public top-level function."""
    for path in sorted(_PACKAGE_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("_"):
                continue
            yield path.relative_to(_PACKAGE_ROOT), node


def _returned_dict_names(fn: ast.AST) -> set[str]:
    """Names of local variables that are returned from ``fn``."""
    names = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Name):
            names.add(node.value.id)
    return names


def dict_keys_returned(fn: ast.AST) -> set[str]:
    """String keys the function can place in the dict it returns.

    Covers the three shapes used in this package: a dict literal returned
    directly, a dict literal bound to a name that is later returned, and
    ``name["key"] = ...`` assignments into such a name.

    Args:
        fn: Function definition node to inspect.

    Returns:
        Set of literal string keys. Computed keys are not included, since they
        cannot be checked against a docstring.
    """
    keys: set[str] = set()
    returned = _returned_dict_names(fn)

    for node in ast.walk(fn):
        # return {...}
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
            keys |= _literal_keys(node.value)
        # name = {...}  where name is returned
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in returned:
                    keys |= _literal_keys(node.value)
        # name["key"] = ...  where name is returned
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id in returned
                    and isinstance(target.slice, ast.Constant)
                    and isinstance(target.slice.value, str)
                ):
                    keys.add(target.slice.value)
    return keys


def _literal_keys(node: ast.Dict) -> set[str]:
    return {
        k.value
        for k in node.keys
        if isinstance(k, ast.Constant) and isinstance(k.value, str)
    }


def _dict_returning_functions():
    """Public functions annotated as returning a dict, with their keys."""
    out = []
    for rel, fn in _iter_public_functions():
        if fn.returns is None:
            continue
        if "dict" not in ast.unparse(fn.returns):
            continue
        if fn.name in _DYNAMIC_KEY_FUNCTIONS:
            continue
        keys = dict_keys_returned(fn)
        if keys:
            out.append((str(rel), fn.name, fn, keys))
    return out


_CASES = _dict_returning_functions()
_IDS = [f"{rel}::{name}" for rel, name, _fn, _keys in _CASES]


def test_the_survey_finds_functions_to_check():
    """Guard against the AST walk silently matching nothing."""
    assert len(_CASES) >= 20, (
        f"expected to find many dict-returning functions, found {len(_CASES)}"
    )


@pytest.mark.parametrize(("rel", "name", "fn", "keys"), _CASES, ids=_IDS)
def test_every_returned_key_appears_in_the_docstring(rel, name, fn, keys):
    doc = ast.get_docstring(fn) or ""
    allowed = set(_ALLOWED_UNDOCUMENTED.get(name, {}))
    undocumented = sorted(
        key
        for key in keys - allowed
        if not re.search(rf"(?<![\w-]){re.escape(key)}(?![\w-])", doc)
    )
    assert not undocumented, (
        f"{rel}::{name} returns keys absent from its docstring: {undocumented}. "
        f"Document them in the Returns: section rather than exempting them."
    )


@pytest.mark.parametrize(("rel", "name", "fn", "keys"), _CASES, ids=_IDS)
def test_dict_returning_functions_have_a_returns_section(rel, name, fn, keys):
    doc = ast.get_docstring(fn) or ""
    assert "Returns:" in doc, (
        f"{rel}::{name} returns a dict with {len(keys)} known keys but has no "
        f"Returns: section, so a caller must read the body to learn the contract"
    )


def test_in_band_error_returns_are_documented():
    """A function returning ``{"error": ...}`` must say so.

    Thirteen functions signal failure this way while their docstrings mention
    only the success shape, so a caller has no reason to check for it. Callers in
    the ``roots`` package do branch on the key, which makes it part of the
    contract whether or not it is written down.
    """
    offenders = []
    for rel, fn in _iter_public_functions():
        keys = dict_keys_returned(fn)
        if "error" not in keys:
            continue
        doc = ast.get_docstring(fn) or ""
        if "error" not in doc.lower():
            offenders.append(f"{rel}::{fn.name}")
    assert not offenders, (
        "these functions can return an in-band error that their docstring does "
        f"not mention: {sorted(offenders)}"
    )
