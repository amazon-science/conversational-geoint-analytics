"""Modules sit in a subpackage matching their subject, and the graph stays a DAG.

The package used to nest everything under ``product_kde`` — a name that described
12 of its 79 public functions — and several modules had drifted away from their
subject: 1,000 lines of signal analysis lived in ``core`` without touching a
kernel, per-cell time-series construction lived in ``spatial`` beside
``haversine``, a function that builds a ``ProductKDE`` lived in
``spatial/kinematic.py``, and two unrelated modules were both called ``metrics``
(#737).

Layout was corrected by subject. This module keeps it that way, because the drift
that caused #737 was silent: nothing failed when a module grew past its
subpackage's remit.

Three properties are enforced:

* **Declared dependencies.** ``_ALLOWED`` states, per subject, which other
  subjects it may import. An undeclared edge fails, and so does a declaration
  nothing uses — so the map cannot rot into a rubber stamp. Each entry carries
  the reason it exists, because the *absence* of an edge is often the point:
  ``spatial`` may not import ``signal``, which is exactly what ``cells.py``
  needed and why it did not belong there.
* **Acyclicity.** The audit behind #737 found zero cycles across 315 internal
  edges. That is a property worth keeping rather than rediscovering.
* **No duplicate public names.** Two subjects exporting the same name means one
  of them is misplaced, misnamed, or a copy.

If a legitimate new dependency fails this test, add the edge with its reason.
If the reason is hard to write, the module is probably in the wrong subpackage.
"""

from __future__ import annotations

import ast
import collections
import importlib
import pathlib

import pytest

_PACKAGE = "fangorn.roots.geospatial.science"
_PACKAGE_ROOT = (
    pathlib.Path(__file__).resolve().parents[1].joinpath(*_PACKAGE.split("."))
)

# Subject -> {dependency: why it is allowed}. Absences are deliberate.
_ALLOWED: dict[str, dict[str, str]] = {
    "schema": {},  # the column vocabulary is the bottom of the graph
    "stats": {},  # two-sample tests over plain arrays
    "kde": {
        "schema": "the cyclic kernel parses a caller-supplied timestamp axis",
        "spatial": "the spatial kernel measures haversine distance, so it needs EARTH_RADIUS_KM",
    },
    "signal": {
        "spatial": "nearest-neighbour and BallTree distances are in km, so EARTH_RADIUS_KM",
    },
    "spatial": {
        "schema": "resolves lat/lon/time column roles before geodesy",
    },
    "cells": {
        "schema": "resolves the cell/time/speed column roles",
        "signal": "detect_cell_cycles runs periodicity detection on the series it builds",
    },
    "density": {
        "kde": "evaluates a fitted estimator over a grid; region profiling fits one",
        "schema": "resolves column roles",
        "signal": "region profiling derives its bandwidth and circular stats from the data",
    },
    "movement": {
        "kde": "corridor extraction weights routes with a spatial kernel",
        "schema": "resolves track column roles",
        "signal": "dwell analysis characterises the dwell distribution",
        "spatial": "haversine/bearing for segmentation, H3 for cell assignment",
    },
    "prediction": {
        "kde": "the transition table samples with kernel weights",
        "schema": "resolves track column roles",
        "spatial": "haversine for displacement and deviation distance",
    },
    "scoring": {
        "kde": "presence scoring evaluates a density",
        "schema": "resolves column roles",
        "signal": "pattern scoring compares against characterised history",
        "spatial": "cell assignment and distance",
    },
    "features": {
        "movement": "kinematic_features derives speed/bearing via compute_kinematics",
        "schema": "parses caller-supplied timestamp columns precision-safely",
    },
    "network": {},  # OD matrices and graph metrics over arrays
    "_experiment": {
        "density": "the Hu protocol ranks grid cells with the shared top-K helper",
    },
}

_SUBJECTS = tuple(_ALLOWED)


def _subject_of(rel: pathlib.Path) -> str:
    """The subject a file belongs to: its subpackage, or its own module name."""
    return rel.parts[0][:-3] if len(rel.parts) == 1 else rel.parts[0]


def _actual_edges() -> dict[str, set[str]]:
    """Internal subject-to-subject imports, read from the source."""
    edges: dict[str, set[str]] = collections.defaultdict(set)
    for path in sorted(_PACKAGE_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(_PACKAGE_ROOT)
        source = _subject_of(rel)
        if source == "__init__":
            continue  # the flat re-export surface imports from everywhere by design
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.level:
                    # Resolve "from ..density.metrics import x" to its absolute
                    # form. Without this the scan sees nothing and any relative
                    # import silently bypasses every check below. level 1 is the
                    # file's own package, so each extra level drops one component.
                    package = [*_PACKAGE.split("."), *rel.parts[:-1]]
                    base = package[: len(package) - (node.level - 1)]
                    modules = [".".join([*base, node.module])]
                else:
                    modules = [node.module]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            for module in modules:
                if not module.startswith(f"{_PACKAGE}."):
                    continue
                subject = module.removeprefix(f"{_PACKAGE}.").split(".")[0]
                if subject != source:
                    edges[source].add(subject)
    return edges


_EDGES = _actual_edges()


def test_the_scan_sees_the_package():
    """Guard the guard: a bad path would make every check below vacuous."""
    assert len(_EDGES) >= 6, f"expected the package, found edges for {list(_EDGES)}"
    assert sum(len(v) for v in _EDGES.values()) >= 15


@pytest.mark.parametrize("subject", _SUBJECTS)
def test_no_undeclared_dependencies(subject: str):
    """A module importing outside its subject's remit is usually misplaced."""
    undeclared = sorted(_EDGES.get(subject, set()) - set(_ALLOWED[subject]))
    assert not undeclared, (
        f"fangorn.roots.geospatial.science.{subject} imports {undeclared}, which _ALLOWED does not "
        f"permit. Either the import belongs somewhere else, or add the edge here "
        f"with the reason it exists."
    )


@pytest.mark.parametrize("subject", _SUBJECTS)
def test_no_stale_declarations(subject: str):
    """An unused allowance would let the map drift into a rubber stamp."""
    stale = sorted(set(_ALLOWED[subject]) - _EDGES.get(subject, set()))
    assert not stale, f"_ALLOWED[{subject!r}] permits unused edges: {stale}"


def test_every_subject_is_a_real_module():
    """_ALLOWED must not name a subject that no longer exists."""
    missing = [
        subject
        for subject in _SUBJECTS
        if not (_PACKAGE_ROOT / subject).is_dir()
        and not (_PACKAGE_ROOT / f"{subject}.py").is_file()
    ]
    assert not missing, f"_ALLOWED names subjects that do not exist: {missing}"


def test_the_dependency_graph_is_acyclic():
    """Kahn's algorithm: anything left over is in a cycle."""
    remaining = {s: set(deps) for s, deps in _EDGES.items()}
    for subject in _SUBJECTS:
        remaining.setdefault(subject, set())
    while True:
        ready = [s for s, deps in remaining.items() if not deps]
        if not ready:
            break
        for subject in ready:
            del remaining[subject]
        for deps in remaining.values():
            deps.difference_update(ready)
    assert not remaining, f"import cycle among: {sorted(remaining)}"


def _public_surface(subject: str) -> set[str]:
    """What a subject exports: its ``__all__``, or its own public top-level names."""
    module = importlib.import_module(f"fangorn.roots.geospatial.science.{subject}")
    declared = getattr(module, "__all__", None)
    if declared is not None:
        return set(declared)
    prefix = f"fangorn.roots.geospatial.science.{subject}"
    return {
        name
        for name, obj in vars(module).items()
        if not name.startswith("_")
        and getattr(obj, "__module__", "").startswith(prefix)
    }


def test_no_public_name_is_exported_by_two_subjects():
    """A shared name means one subject is misplaced, misnamed, or a duplicate."""
    owners: dict[str, list[str]] = collections.defaultdict(list)
    for subject in _SUBJECTS:
        if subject.startswith("_"):
            continue
        for name in _public_surface(subject):
            owners[name].append(subject)
    clashes = {name: subjects for name, subjects in owners.items() if len(subjects) > 1}
    assert not clashes, (
        "the same public name is exported by more than one subject:\n  "
        + "\n  ".join(
            f"{name}: {subjects}" for name, subjects in sorted(clashes.items())
        )
    )
