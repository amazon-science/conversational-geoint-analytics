"""The UI's chunk column names must match heartwood's.

``packages/ui/app/lib/documents/chunk-columns.ts`` re-declares the extracted-text
column names and the extraction transformation that
``fangorn.heartwood.models.document`` defines for Xylem's ``ResolveCitations``.
The UI cannot import Python, so the copy is pinned here: a Roots test already
asserts every heartwood name is a field of the persisted record, so together a
rename fails a test instead of silently hiding the "Open Artifact" action in the
explorer.
"""

from __future__ import annotations

import re
from pathlib import Path

from fangorn.heartwood.models import document
from fangorn.heartwood.models.xylem import XylemConfig

CHUNK_COLUMNS_TS = (
    Path(__file__).resolve().parents[3]
    / "packages"
    / "ui"
    / "app"
    / "lib"
    / "documents"
    / "chunk-columns.ts"
)


def _ts_constants() -> dict[str, object]:
    """Read ``export const NAME = "value";`` and ``[...] as const`` declarations."""
    source = CHUNK_COLUMNS_TS.read_text()
    constants: dict[str, object] = {}
    for name, value in re.findall(r'export const (\w+) = "([^"]*)";', source):
        constants[name] = value
    for name, number in re.findall(r"export const (\w+) = (\d+);", source):
        constants[name] = int(number)
    for name, body in re.findall(
        r"export const (\w+) = \[(.*?)\] as const;", source, re.S
    ):
        constants[name] = tuple(re.findall(r'"([^"]*)"', body))
    return constants


def test_the_ui_declares_every_chunk_name_heartwood_does() -> None:
    declared = _ts_constants()
    expected = {
        name: getattr(document, name)
        for name in (
            "CHUNK_IDENTITY_COLUMN",
            "CHUNK_BLOCK_TYPE_COLUMN",
            "CHUNK_DOCUMENT_ID_COLUMN",
            "CHUNK_PAGE_COLUMN",
            "CHUNK_TEXT_COLUMN",
            "CHUNK_BBOX_COLUMNS",
            "TEXT_EXTRACTION_TRANSFORMATION",
        )
    }
    assert {name: declared.get(name) for name in expected} == expected


def test_no_other_chunk_constants_are_declared_only_in_the_ui() -> None:
    declared = {n for n in _ts_constants() if n.startswith("CHUNK_")}
    heartwood = {n for n in dir(document) if n.startswith("CHUNK_")}
    assert declared <= heartwood, (
        "chunk-columns.ts declares names heartwood does not: "
        f"{sorted(declared - heartwood)}"
    )


def test_the_ui_looks_one_step_past_the_citation_limit() -> None:
    """The extraction can be ``max_citation_lineage_depth`` steps away and still be
    cited; its document is one step further, so the UI must ask for one more or a
    table Xylem accepts would get no "Open Artifact"."""
    declared = _ts_constants()
    limit = XylemConfig.model_fields["max_citation_lineage_depth"].default
    assert declared["CITATION_LINEAGE_DEPTH"] == limit
    assert declared["EXTRACTION_LINEAGE_DEPTH"] == limit + 1


ARTIFACT_MIME_TS = CHUNK_COLUMNS_TS.parent.parent / "utils" / "artifact-mime.ts"


def test_the_viewer_renders_exactly_the_types_xylem_accepts_for_open_document() -> None:
    """Xylem's ``open_document`` accepts ``VIEWABLE_DOCUMENT_MIME_TYPES``; the UI's
    ``isDocumentMime`` decides what the viewer renders. If they differ, the agent
    is told a file opened that cannot render, or is refused one that can."""
    source = ARTIFACT_MIME_TS.read_text()
    body = re.search(r"const DOCUMENT_MIME_TYPES = new Set\(\[(.*?)\]\);", source, re.S)
    assert body, f"no DOCUMENT_MIME_TYPES set found in {ARTIFACT_MIME_TS.name}"
    ui_types = set(re.findall(r"['\"]([^'\"]+)['\"]", body.group(1)))

    assert ui_types == set(document.VIEWABLE_DOCUMENT_MIME_TYPES)
    # TIFF is read by Textract but browsers cannot display it.
    assert "image/tiff" not in ui_types
