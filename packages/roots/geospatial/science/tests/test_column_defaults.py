"""Column defaults must not contradict each other or ``TrackSchema``.

Default column names in this package follow more than one convention — OMTAD's
upper-case ``LAT``/``LON``/``TIMESTAMP`` in the movement and density code,
lower-case ``latitude``/``longitude``/``timestamp`` in ``features`` and
``spatial.correlation`` (#738). That is deliberate rather than resolved: the
``roots`` tool layer standardised on lower-case and passes columns explicitly on
essentially every call, so unifying the package would have meant rewriting 69
call sites to remove defaults that the platform already never relies on. The
measurement is recorded on #738.

Two narrower properties *are* worth holding, because both are self-contradiction
rather than a convention choice:

* **No module disagrees with itself.** ``spatial/correlation.py`` used to default
  ``spacetime_correlate`` to ``LAT``/``LON``/``TIMESTAMP`` and
  ``pairwise_cooccurrence`` to ``latitude``/``longitude``/``timestamp`` — so an
  agent holding one frame got a success from one function and a ``KeyError`` from
  its neighbour. Resolution is case-insensitive but never semantic, so
  ``latitude`` does not find ``LAT``.
* **``bearing_col`` agrees with ``TrackSchema.bearing``.** It was ``BEARING`` in
  two modules and ``COURSE`` in two others while the schema said ``COURSE``.
  This is the one case that can silently analyse the *wrong real column* rather
  than failing: a frame can carry both ``course`` and ``bearing`` and they differ
  — course over ground versus heading — so the answer would depend on which
  module you called. ``BEARING`` also matched no dataset in use; OMTAD's column
  is ``COURSE``.

If a new default disagrees, the fix is to make it agree, not to widen this test.

The third property here is about *how* columns are specified rather than what
they default to: there is one mechanism, the ``*_col`` strings. Three functions
used to also accept a ``schema=TrackSchema(...)`` object, implemented three
different ways, and only one of them honoured all six roles (#736). Nothing
outside this package's tests ever passed it.
"""

from __future__ import annotations

import ast
import collections
import pathlib
import re

import pandas as pd
import pytest

from fangorn.roots.geospatial.science.schema import TrackSchema, resolve_col

_PACKAGE_ROOT = (
    pathlib.Path(__file__).resolve().parents[1]
    / "fangorn"
    / "roots"
    / "geospatial"
    / "science"
)

_Func = ast.FunctionDef | ast.AsyncFunctionDef


def _column_defaults() -> dict[str, dict[str, set[str]]]:
    """``{module: {parameter: {default values seen}}}`` for ``*_col`` parameters."""
    found: dict[str, dict[str, set[str]]] = collections.defaultdict(
        lambda: collections.defaultdict(set)
    )
    for path in sorted(_PACKAGE_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        module = str(path.relative_to(_PACKAGE_ROOT))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, _Func):
                continue
            args = node.args
            positional = [*args.posonlyargs, *args.args]
            defaults = [None] * (len(positional) - len(args.defaults)) + list(
                args.defaults
            )
            pairs = [
                *zip(positional, defaults, strict=True),
                *zip(args.kwonlyargs, args.kw_defaults, strict=True),
            ]
            for arg, default in pairs:
                if not arg.arg.endswith("_col"):
                    continue
                if isinstance(default, ast.Constant) and isinstance(default.value, str):
                    found[module][arg.arg].add(default.value)
    return found


_DEFAULTS = _column_defaults()


def test_the_scan_found_column_defaults():
    """Guard the guard: a bad scan would make both checks below vacuous."""
    assert len(_DEFAULTS) >= 5, f"expected several modules, got {list(_DEFAULTS)}"
    assert any("lat_col" in params for params in _DEFAULTS.values())


@pytest.mark.parametrize("module", sorted(_DEFAULTS))
def test_no_module_contradicts_itself(module: str):
    """Two functions in one file must not default the same role differently."""
    conflicts = {
        param: sorted(values)
        for param, values in _DEFAULTS[module].items()
        if len(values) > 1
    }
    assert not conflicts, (
        f"{module} defaults the same column role to different names: {conflicts}. "
        f"Neighbouring functions disagreeing means one call succeeds and the next "
        f"fails on the same frame."
    )


def test_bearing_defaults_agree_with_the_schema():
    """``TrackSchema`` is the package's declared vocabulary; defaults follow it."""
    expected = TrackSchema().bearing
    disagreeing = {
        module: sorted(params["bearing_col"])
        for module, params in _DEFAULTS.items()
        if "bearing_col" in params and params["bearing_col"] != {expected}
    }
    assert not disagreeing, (
        f"bearing_col defaults disagree with TrackSchema.bearing ({expected!r}): "
        f"{disagreeing}. A frame can carry both course and bearing, and they are "
        f"different measurements, so this one silently analyses the wrong column."
    )


def _public_functions() -> list[tuple[str, _Func]]:
    """Module-level functions and methods that are not underscore-prefixed."""
    found: list[tuple[str, _Func]] = []
    for path in sorted(_PACKAGE_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        where = path.relative_to(_PACKAGE_ROOT)
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, _Func) and not node.name.startswith("_"):
                found.append((f"{where}::{node.name}", node))
            elif isinstance(node, ast.ClassDef):
                found += [
                    (f"{where}::{node.name}.{child.name}", child)
                    for child in node.body
                    if isinstance(child, _Func) and not child.name.startswith("_")
                ]
    return found


def test_columns_are_specified_one_way():
    """No public function takes a ``schema`` object alongside its ``*_col`` strings.

    Two mechanisms for one job drifted apart: ``evaluate_route_deviations``
    honoured all six schema fields, ``profile_entity`` two of them, and
    ``score_entity_population`` one — while all three advertised the same
    parameter (#736). The caller states the mapping with ``*_col`` strings;
    ``TrackSchema`` holds the defaults those fall back to and is not a parameter.
    """
    offenders = [
        where
        for where, func in _public_functions()
        if any(
            arg.arg == "schema"
            for arg in (
                *func.args.posonlyargs,
                *func.args.args,
                *func.args.kwonlyargs,
            )
        )
    ]
    assert not offenders, (
        f"public functions accepting a schema= object: {offenders}. Columns are "
        f"specified with *_col strings — one mechanism, stated by the caller."
    )


def test_the_recovery_hint_names_parameters_that_exist():
    """``resolve_col``'s error is the highest-traffic recovery path in the package.

    It told callers to "Pass the matching *_col parameter (e.g. the
    lat_col/lon_col/time_col/entity_col argument)" — and no function in the
    package took ``entity_col`` under that name except one feature builder, so an
    agent following the advice retried with an invalid keyword (#731). It is the
    one string an agent reads when a column mismatch occurs; naming a parameter
    that does not exist turns a one-step recovery into a loop.

    The names it cites must therefore be real parameters somewhere in the
    package. It cites *examples* rather than the specific failing role — a
    dynamic hint would mean threading the parameter name through ~40 call sites —
    so this checks existence, and the one-role-one-spelling invariant is enforced
    on the agent-facing surface in
    ``roots/tests/architecture/test_tool_parameter_naming.py``.
    """
    df = pd.DataFrame({"present": [1.0]})
    with pytest.raises(KeyError) as excinfo:
        resolve_col(df, "absent")
    hint = str(excinfo.value)

    cited = set(re.findall(r"\b([a-z_]+_col)\b", hint))
    assert cited, f"no *_col parameter names found in the hint: {hint}"

    declared = {
        arg.arg
        for _, func in _public_functions()
        for arg in (*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs)
    }
    invented = sorted(cited - declared)
    assert not invented, (
        f"the recovery hint names parameters no function accepts: {invented}. "
        f"An agent that follows it retries with an invalid keyword."
    )
