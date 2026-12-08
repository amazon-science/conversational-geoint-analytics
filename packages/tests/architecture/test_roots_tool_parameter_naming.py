"""The entity-role parameter has one spelling across the agent-facing surface.

Nine spatial-analytics tools take a column naming the thing that moves — the
column that decides which observations belong to the same vessel, aircraft or
device. Four called it ``entity_col`` and five ``entity_id_col`` (#731), and the
sandbox SDK mirrored the split, so an agent walking the ordinary pipeline —
SegmentTracks, TagVisits, BuildKDE, DetectCycles, BuildTransitionTable — had to
alternate spellings four times for one role.

The skill that teaches the pipeline taught both: ``spatial-analytics/SKILL.md``
used ``entity_col`` for segment_tracks/tag_visits/score_pattern/detect_cycles and
``entity_id_col`` for the rest. So the documentation an agent reads to learn the
surface was itself the source of the wrong guess.

``entity_id_col`` won on weight of use and because the two tools #715 had already
corrected use it. This test keeps the surface from splitting again. It reads the
sandbox SDK's source as text — a naming convention, not an import — so a rename in
one package cannot silently diverge from the other.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[3]
_TOOLS = (
    _REPO / "packages/roots/geospatial/fangorn/roots/geospatial/spatial_analytics/tools"
)
_SDK = _REPO / "src/entmoot/fangorn/entmoot/infrastructure/sandbox/sdk/spatial.py"

# The chosen spelling, and the spellings that must not reappear for this role.
_CHOSEN = "entity_id_col"
_REJECTED = ("entity_col", "entity", "id_col", "craft_id_col", "mmsi_col")


def _parameters(path: pathlib.Path) -> list[tuple[str, str]]:
    """``(function, parameter)`` for every parameter declared in a module."""
    found: list[tuple[str, str]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            found += [
                (node.name, arg.arg)
                for arg in (
                    *node.args.posonlyargs,
                    *node.args.args,
                    *node.args.kwonlyargs,
                )
            ]
    return found


def _surface() -> list[tuple[pathlib.Path, str, str]]:
    paths = sorted(_TOOLS.glob("*.py")) + ([_SDK] if _SDK.exists() else [])
    return [(p, fn, arg) for p in paths for fn, arg in _parameters(p)]


_SURFACE = _surface()


def test_the_scan_found_the_surface():
    """Guard the guard: a bad path would make the checks below vacuous."""
    assert _SDK.exists(), f"sandbox SDK not found at {_SDK}"
    assert len(_SURFACE) > 100, f"expected the tool surface, found {len(_SURFACE)}"
    assert any(arg == _CHOSEN for _, _, arg in _SURFACE)


@pytest.mark.parametrize("rejected", _REJECTED)
def test_the_entity_role_is_not_spelled_another_way(rejected: str):
    offenders = [
        f"{path.name}::{fn}({arg})" for path, fn, arg in _SURFACE if arg == rejected
    ]
    assert not offenders, (
        f"{rejected!r} names the entity role in {offenders}; this surface uses "
        f"{_CHOSEN!r}. One role, one parameter name — an agent chaining these "
        f"tools should not have to alternate spellings (#731)."
    )


def test_the_tool_and_sdk_layers_agree():
    """A tool taking the entity role must be reachable with the same name in the SDK."""
    tools = {
        fn.removesuffix("_tool")
        for path, fn, arg in _SURFACE
        if arg == _CHOSEN and path != _SDK and not fn.startswith("_")
    }
    sdk = {fn for path, fn, arg in _SURFACE if arg == _CHOSEN and path == _SDK}
    # The SDK exposes a subset of the tools; every SDK method that takes the role
    # must correspond to a tool that takes it under the same name.
    orphans = sorted(sdk - tools)
    assert not orphans, (
        f"SDK methods take {_CHOSEN} but the matching tool does not: {orphans}"
    )
