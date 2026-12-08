"""The Document Upload pane accepts exactly the formats text analysis extracts.

``DOCUMENT_MIME_TYPES`` (``packages/ui/app/hooks/use-documents.ts``) configures
the dropzone; ``SUPPORTED_MIME_TYPES``
(``packages/roots/text/fangorn/roots/text/documents/services/documents.py``) is what the
text-analysis tools hand to Textract. Nothing else ties them together — Xylem
carries mime types as plain strings, so codegen cannot — and each drift fails
silently in a different direction: a format added on the roots side is refused
by the pane, and one dropped there is uploaded by the pane and then refused by
the agent at extraction time.

Both files are parsed, not imported, so this needs no Node, no roots runtime and
no cluster.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.static

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_HOOK = REPO_ROOT / "packages/ui/app/hooks/use-documents.ts"
ROOTS_DOCUMENTS = (
    REPO_ROOT / "packages/roots/text/fangorn/roots/text/documents/services/documents.py"
)

# The object literal assigned to DOCUMENT_MIME_TYPES, up to its closing `};`.
_UI_LITERAL = re.compile(
    r"export const DOCUMENT_MIME_TYPES\b[^=]*=\s*\{(?P<body>.*?)\n\};",
    re.DOTALL,
)
_UI_KEY = re.compile(r'^\s*"(?P<mime>[^"]+)"\s*:', re.MULTILINE)


def _ui_mime_types() -> set[str]:
    match = _UI_LITERAL.search(UI_HOOK.read_text())
    assert match, (
        f"DOCUMENT_MIME_TYPES object literal not found in {UI_HOOK} — "
        "update this test's parser"
    )
    keys = set(_UI_KEY.findall(match.group("body")))
    assert keys, f"DOCUMENT_MIME_TYPES in {UI_HOOK} parsed to no mime types"
    return keys


def _roots_mime_types() -> set[str]:
    tree = ast.parse(ROOTS_DOCUMENTS.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "SUPPORTED_MIME_TYPES"
            for t in node.targets
        ):
            values = ast.literal_eval(node.value.args[0])  # frozenset({...})
            return set(values)
    raise AssertionError(
        f"SUPPORTED_MIME_TYPES assignment not found in {ROOTS_DOCUMENTS} — "
        "update this test's parser"
    )


def test_upload_pane_accepts_exactly_what_text_analysis_supports() -> None:
    """Both directions of drift are named, so the failure says which side moved."""
    ui = _ui_mime_types()
    roots = _roots_mime_types()

    assert not roots - ui, (
        f"Text analysis supports {sorted(roots - ui)} but the Document Upload "
        f"pane refuses them — add them to DOCUMENT_MIME_TYPES in {UI_HOOK.name}"
    )
    assert not ui - roots, (
        f"The Document Upload pane accepts {sorted(ui - roots)} but text "
        f"analysis cannot extract them — remove them from DOCUMENT_MIME_TYPES "
        f"in {UI_HOOK.name}"
    )
