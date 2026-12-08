"""Tests for the artifacts namespace — author/persist documents.

The artifacts.* verbs are the agent-facing surface for document authoring: the
agent writes the content, and write/get/update/delete persist / read / manage
it. They map onto the roots-platform-artifacts tools by qualified name (the agent never
types those), take a saved-artifact handle back — not a hand-typed id (the #468
failure mode) — and record lineage after a save so provenance is recorded
platform-side, never from the model. Content is validated inline by
``SaveArtifact`` on write, so there is no separate check verb.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from fangorn.entmoot.infrastructure.sandbox.sdk.artifacts import (
    ArtifactsNamespace,
    _extract_id,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker


def _ns(invoke_return=None):
    inv = MagicMock(spec=SDKToolInvoker)
    inv.invoke = MagicMock(
        return_value=invoke_return or {"id": "doc-1", "title": "Report"}
    )
    return ArtifactsNamespace(inv), inv


class _Handle:
    """Stand-in for a saved-artifact handle: exposes ``.id``."""

    def __init__(self, id):
        self.id = id


class TestWrite:
    def test_maps_to_save_artifact_tool(self):
        a, inv = _ns()
        a.write("Quake Report", "<html><body>hi</body></html>")
        name, args = inv.invoke.call_args[0]
        assert name == "roots-platform-artifacts_SaveArtifact"
        assert args["title"] == "Quake Report"
        assert args["content"] == "<html><body>hi</body></html>"
        assert args["artifact_type"] == "html"
        # Never a dataset_ids param — lineage is platform-derived.
        assert "dataset_ids" not in args
        assert "language" not in args

    def test_type_and_language_forwarded(self):
        a, inv = _ns()
        a.write("Code", "print(1)", artifact_type="code", language="python")
        args = inv.invoke.call_args[0][1]
        assert args["artifact_type"] == "code"
        assert args["language"] == "python"

    def test_records_lineage_after_persist(self):
        """The save result (handle) is handed to the lineage hook — the invoker
        posts only its id and Xylem derives the parents."""
        a, inv = _ns({"id": "doc-1", "title": "Quakes"})
        a.write("Quakes", "<html>hi</html>")
        inv.record_artifact_lineage.assert_called_once_with({
            "id": "doc-1",
            "title": "Quakes",
        })


class TestUpdate:
    def test_forwards_id_and_content(self):
        a, inv = _ns()
        a.update(_Handle("doc-1"), "<html>v2</html>", title="v2")
        name, args = inv.invoke.call_args[0]
        assert name == "roots-platform-artifacts_UpdateArtifact"
        assert args == {
            "artifact_id": "doc-1",
            "content": "<html>v2</html>",
            "title": "v2",
        }

    def test_records_lineage_after_persist(self):
        a, inv = _ns({"id": "doc-1", "title": "v2"})
        a.update("doc-1", "<html>v2</html>")
        inv.record_artifact_lineage.assert_called_once_with({
            "id": "doc-1",
            "title": "v2",
        })


class TestGetDelete:
    def test_get_forwards_id(self):
        a, inv = _ns()
        a.get("doc-9")
        name, args = inv.invoke.call_args[0]
        assert name == "roots-platform-artifacts_GetArtifact"
        assert args == {"artifact_id": "doc-9"}

    def test_delete_forwards_id(self):
        a, inv = _ns()
        a.delete("doc-5")
        name, args = inv.invoke.call_args[0]
        assert name == "roots-platform-artifacts_DeleteArtifact"
        assert args == {"artifact_id": "doc-5"}

    def test_get_accepts_a_handle(self):
        a, inv = _ns()
        a.get(_Handle("doc-7"))
        args = inv.invoke.call_args[0][1]
        assert args == {"artifact_id": "doc-7"}


class TestExtractId:
    def test_accepts_bare_id_handle_and_ref_dict(self):
        assert _extract_id("doc-1") == "doc-1"
        assert _extract_id(_Handle("doc-2")) == "doc-2"
        assert _extract_id({"id": "doc-3"}) == "doc-3"

    def test_rejects_unusable_value_with_guidance(self):
        import pytest

        with pytest.raises(ValueError, match="artifacts.write"):
            _extract_id({"no": "id"})
