"""The column vocabulary is public API and must stay reachable by a public path.

``TrackSchema``, ``resolve_col``, ``resolve_cols`` and ``parse_timestamps`` are
the package's shared vocabulary for naming and resolving the columns of an
observation frame. They are not an implementation detail: ``resolve_col``'s
no-semantic-matching stance is a design position that downstream packages depend
on, and ``roots`` calls these helpers directly from four production modules.

They used to live in a module called ``_util``, whose name said "safe to change
freely" while four production files said otherwise, and only ``TrackSchema`` was
re-exported — so ``resolve_col`` and ``resolve_cols`` had no public path at all
(#735).

This module is the guard on the public path. The complementary guard — that no
downstream package reaches into a private ``fangorn.roots.geospatial.science`` module — lives in
``roots``, next to the code that would violate it.
"""

from __future__ import annotations

import pytest

import fangorn.roots.geospatial.science
from fangorn.roots.geospatial.science import schema

# The vocabulary, and where each name must be reachable from.
_COLUMN_API = ("TrackSchema", "resolve_col", "resolve_cols")


class TestPublicModule:
    """The module holding the vocabulary is public and complete."""

    def test_module_name_is_public(self):
        """A private name here is what caused the layering violation."""
        assert not schema.__name__.rsplit(".", 1)[-1].startswith("_")

    @pytest.mark.parametrize("name", (*_COLUMN_API, "parse_timestamps"))
    def test_module_defines_the_vocabulary(self, name):
        assert hasattr(schema, name), (
            f"{name} is missing from {schema.__name__}. If it moved, update the "
            f"package re-exports and the roots imports with it."
        )


class TestPackageReExport:
    """``fangorn.roots.geospatial.science`` re-exports the vocabulary, and the re-export is the same object."""

    @pytest.mark.parametrize("name", _COLUMN_API)
    def test_name_is_exported(self, name):
        assert name in fangorn.roots.geospatial.science.__all__
        assert hasattr(fangorn.roots.geospatial.science, name)

    @pytest.mark.parametrize("name", _COLUMN_API)
    def test_re_export_is_not_a_copy(self, name):
        """Identity, not equality: a shadowing copy would drift silently."""
        assert getattr(fangorn.roots.geospatial.science, name) is getattr(schema, name)

    def test_every_exported_name_resolves(self):
        """``__all__`` entries that do not exist break ``from ... import *`` late.

        Cheap to assert here, and it catches the general case of a rename that
        updates the module but not the export list.
        """
        missing = [
            name
            for name in fangorn.roots.geospatial.science.__all__
            if not hasattr(fangorn.roots.geospatial.science, name)
        ]
        assert not missing, f"__all__ names nothing importable: {missing}"
