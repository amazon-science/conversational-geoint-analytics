"""The public surface is generated, not hand-listed.

The package used to present a 45-name flat ``__all__`` *as* the discovery
surface: agents were told it was the complete list, `catalog()` was derived from
it, and prompts cited names out of it. Three copies of one list, none derived
from the others — so it drifted. When this was measured, 22 names that `roots`
production code imports were missing from it, including every signal analyser,
which is exactly what an agent asked to choose kernels from data needs (#734).

The fix was to stop hand-maintaining the discovery surface:

* **The API is the subject modules.** Each subject's ``__all__`` is its complete
  public surface — no curation, no arbitrary selection.
* **:func:`catalog` is generated** by walking the subjects. Nothing can be
  missing from it, because nothing is listed by hand.
* **The flat re-exports are a convenience**, deliberately not exhaustive, for
  the primitives agent prompts name directly.

This module holds that shape. The tests are in three groups matching those three
statements, and the third group is the one that stops the old failure mode
returning: a name is discoverable because it is exported by its subject, never
because someone remembered to add it to the top level.
"""

from __future__ import annotations

import ast
import importlib
import pathlib

import pytest

import fangorn.roots.geospatial.science

_PACKAGE_ROOT = pathlib.Path(fangorn.roots.geospatial.science.__file__).parent

# Subjects, discovered the same way catalog() discovers them.
_SUBJECTS = tuple(
    sorted(
        p.stem if p.suffix == ".py" else p.name
        for p in _PACKAGE_ROOT.iterdir()
        if not p.name.startswith(("_", "."))
        and (p.suffix == ".py" or (p.is_dir() and (p / "__init__.py").exists()))
    )
)


def _defined_publicly(subject: str) -> set[str]:
    """Top-level public functions and classes defined in a subject's own files."""
    paths = (
        sorted((_PACKAGE_ROOT / subject).rglob("*.py"))
        if (_PACKAGE_ROOT / subject).is_dir()
        else [_PACKAGE_ROOT / f"{subject}.py"]
    )
    names: set[str] = set()
    for path in paths:
        if "__pycache__" in path.parts or path.name == "__init__.py":
            continue
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
            ) and not node.name.startswith("_"):
                names.add(node.name)
    return names


def test_subjects_were_discovered():
    """Guard the guard: a bad scan would make everything below vacuous."""
    assert len(_SUBJECTS) >= 10, f"expected the package's subjects, got {_SUBJECTS}"
    assert "signal" in _SUBJECTS and "kde" in _SUBJECTS


class TestSubjectSurfaces:
    """Each subject's ``__all__`` is its complete public surface."""

    @pytest.mark.parametrize("subject", _SUBJECTS)
    def test_all_is_declared(self, subject: str):
        module = importlib.import_module(f"fangorn.roots.geospatial.science.{subject}")
        assert getattr(module, "__all__", None), (
            f"fangorn.roots.geospatial.science.{subject} declares no __all__, so catalog() cannot "
            f"describe it and callers cannot tell API from internals."
        )

    @pytest.mark.parametrize("subject", _SUBJECTS)
    def test_all_is_complete(self, subject: str):
        """A public name left out of ``__all__`` is invisible to discovery.

        This is the check that would have caught the missing signal analysers.
        If a name is genuinely internal, prefix it with an underscore rather
        than omitting it here.
        """
        module = importlib.import_module(f"fangorn.roots.geospatial.science.{subject}")
        undeclared = sorted(_defined_publicly(subject) - set(module.__all__))
        assert not undeclared, (
            f"fangorn.roots.geospatial.science.{subject} defines public names that its __all__ "
            f"omits: {undeclared}. Export them, or make them private."
        )

    @pytest.mark.parametrize("subject", _SUBJECTS)
    def test_all_resolves(self, subject: str):
        module = importlib.import_module(f"fangorn.roots.geospatial.science.{subject}")
        missing = [n for n in module.__all__ if not hasattr(module, n)]
        assert not missing, (
            f"fangorn.roots.geospatial.science.{subject}.__all__ names nothing: {missing}"
        )


class TestCatalog:
    """``catalog()`` is generated from the subjects and cannot omit anything."""

    def test_covers_every_subject(self):
        assert sorted(fangorn.roots.geospatial.science.catalog()) == sorted(_SUBJECTS)

    @pytest.mark.parametrize("subject", _SUBJECTS)
    def test_covers_every_exported_name(self, subject: str):
        module = importlib.import_module(f"fangorn.roots.geospatial.science.{subject}")
        described = fangorn.roots.geospatial.science.catalog(subject)
        assert sorted(described) == sorted(module.__all__)

    def test_summaries_are_present(self):
        """An entry with no summary is a name an agent cannot choose between."""
        undocumented = [
            f"{subject}.{name}"
            for subject, names in fangorn.roots.geospatial.science.catalog().items()
            for name, summary in names.items()
            if not summary
        ]
        assert not undocumented, f"catalog entries without a summary: {undocumented}"

    def test_single_subject_returns_that_subject(self):
        assert (
            fangorn.roots.geospatial.science.catalog("signal")
            == fangorn.roots.geospatial.science.catalog()["signal"]
        )

    def test_unknown_subject_lists_the_real_ones(self):
        """The error has to be actionable in one step, like resolve_col's."""
        with pytest.raises(KeyError) as excinfo:
            fangorn.roots.geospatial.science.catalog("periodicity")
        message = str(excinfo.value)
        assert "signal" in message and "density" in message

    def test_internal_subjects_are_not_advertised(self):
        """``_experiment`` is research scaffolding, so catalog() must not list it.

        Its absence from the wheel is a separate guarantee, pinned by
        tests/test_wheel_contents.py.
        """
        assert not [
            s for s in fangorn.roots.geospatial.science.catalog() if s.startswith("_")
        ]


class TestFlatConvenienceSurface:
    """The flat re-exports are a convenience over the subjects, never a second API."""

    def test_every_flat_name_comes_from_a_subject(self):
        """A flat name that no subject exports would be a surface of its own."""
        owned = {
            name
            for subject in _SUBJECTS
            for name in importlib.import_module(
                f"fangorn.roots.geospatial.science.{subject}"
            ).__all__
        }
        orphans = [
            n
            for n in fangorn.roots.geospatial.science.__all__
            if n != "catalog" and n not in owned
        ]
        assert not orphans, (
            f"flat re-exports that no subject exports: {orphans}. Export them from "
            f"their subject so catalog() can describe them."
        )

    def test_flat_names_are_the_same_objects(self):
        """Identity, not equality: a copy here would drift from the subject's."""
        for subject, names in fangorn.roots.geospatial.science.catalog().items():
            module = importlib.import_module(
                f"fangorn.roots.geospatial.science.{subject}"
            )
            for name in names:
                if (
                    hasattr(fangorn.roots.geospatial.science, name)
                    and name in fangorn.roots.geospatial.science.__all__
                ):
                    assert getattr(fangorn.roots.geospatial.science, name) is getattr(
                        module, name
                    ), (
                        f"fangorn.roots.geospatial.science.{name} is not fangorn.roots.geospatial.science.{subject}.{name}"
                    )

    def test_flat_surface_is_not_expected_to_be_complete(self):
        """Documents the contract by asserting it.

        If someone "fixes" the flat surface by mirroring every subject into it,
        this fails — and the fix is to delete the additions, not this test.
        Discovery is catalog()'s job precisely so the top level does not have to
        grow without bound.
        """
        total = sum(
            len(names) for names in fangorn.roots.geospatial.science.catalog().values()
        )
        assert len(fangorn.roots.geospatial.science.__all__) < total, (
            "the flat surface has grown to mirror the subjects; it is meant to "
            "carry only the primitives prompts name directly"
        )
