"""SDK ``artifacts`` namespace — author, validate, and persist documents.

An artifact is a finished document YOU author — a report or dashboard (HTML), a
diagram (SVG), notes (markdown), or source (code) — persisted as a workspace
object the UI renders. The verbs form a lifecycle:

  artifacts.write(title, content, ...) → persist the document YOU authored
  artifacts.get(artifact)            → read a saved artifact's content back
  artifacts.update(artifact, ...)    → replace a saved artifact's content in place
  artifacts.delete(artifact)         → remove a saved artifact

None of them generate content — YOU author it, grounded in the figures you
already computed, and these verbs only persist / read / manage it. ``write``
validates the content as it saves and returns an error to fix if it's
malformed, so there is no separate pre-flight verb.

An artifact IS a data object: it persists through roots-platform-artifacts and is
catalogued by Xylem as a DOCUMENT workspace object — the same data-plane path as
a dataset from ``data.sources``/``analytics``, with S3 storage, workspace
isolation, and lineage. So it belongs to the workspace-object family, not to the
agent-orchestration verbs: you FIND a saved one the same way you find any
dataset — ``workspace.find("q3 report")`` — which is why there is no
``artifacts.list``. Prefer ``artifacts.update`` over a fresh ``write`` when
revising one you already saved (same id, no duplicate).

Maps to (agent never types these — it uses artifacts.*):
    artifacts.write(...)   → roots-platform-artifacts_SaveArtifact
    artifacts.get(...)     → roots-platform-artifacts_GetArtifact
    artifacts.update(...)  → roots-platform-artifacts_UpdateArtifact
    artifacts.delete(...)  → roots-platform-artifacts_DeleteArtifact
"""

from __future__ import annotations

from typing import Any

from fangorn.entmoot.infrastructure.sandbox.sdk._refs import resolve_id
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)

_SAVE_TOOL = "roots-platform-artifacts_SaveArtifact"
_GET_TOOL = "roots-platform-artifacts_GetArtifact"
_UPDATE_TOOL = "roots-platform-artifacts_UpdateArtifact"
_DELETE_TOOL = "roots-platform-artifacts_DeleteArtifact"


def _extract_id(artifact: Any) -> str:
    """Pull an artifact id from a handle, ref dict, or bare id string.

    ``artifacts.write`` returns the saved artifact's WorkspaceObject handle;
    ``get``/``update``/``delete`` take that handle back. Accept the object the
    agent is holding — a handle with ``.id``, a ref dict with ``["id"]``, or a
    bare id string — so the agent never hand-transcribes an id. Thin wrapper over
    the shared ``_refs.resolve_id`` (the one handle→id resolver every namespace
    reuses; only the caller-facing guidance differs).
    """
    return resolve_id(
        artifact,
        prefix="Pass the artifact handle you got back from artifacts.write (or its id).",
    )


class ArtifactsNamespace(SandboxNamespace):
    """SDK artifacts.* namespace — author, validate, and persist documents."""

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker

    def write(
        self,
        title: str,
        content: str,
        *,
        artifact_type: str = "html",
        language: str | None = None,
    ) -> dict[str, Any]:
        """Persist a document YOU authored as a workspace artifact.

        You author the full document — report HTML, SVG diagram, markdown, or
        code — and pass the finished bytes as ``content``. This does NOT generate
        content: the point is that YOU are grounded in the conversation and the
        figures you computed, so there are no second-hand hallucinated numbers.
        The server validates the structure, stores it, and returns a handle the
        UI renders. See the ``artifact-authoring`` skill for how to build the
        content (self-contained HTML, grounding rules, charts).

        For an artifact that ALREADY exists use ``artifacts.update`` instead:
        every ``write`` mints a NEW artifact, so re-writing one leaves a duplicate
        in the user's workspace. Find an existing one with ``workspace.find``.

        Lineage (which datasets this artifact drew from) is recorded
        automatically by the platform from the data your analysis actually read
        anywhere in this conversation — you do NOT pass dataset ids, and they
        never come from you.

        Args:
            title: Title for the artifact.
            content: The finished artifact content you authored (raw — no
                markdown code fences).
            artifact_type: "html" (default), "markdown", "code", or "svg".
            language: Programming language when ``artifact_type="code"``.

        Returns:
            A ``WorkspaceObject`` handle for the saved artifact — pass it (or its
            id) straight to ``artifacts.update`` / ``artifacts.get``.
        """
        arguments: dict[str, Any] = {
            "title": title,
            "content": content,
            "artifact_type": artifact_type,
        }
        if language is not None:
            arguments["language"] = language

        result = self._invoker.invoke(_SAVE_TOOL, arguments)
        # Record lineage AFTER the save: parents are the objects this
        # conversation actually read (all turns), recorded platform-side as each
        # call handed data back — never from the LLM. Best-effort — a lineage
        # failure must not break the save.
        self._invoker.record_artifact_lineage(result)
        return result

    def get(self, artifact: Any) -> dict[str, Any]:
        """Read a saved artifact's content back by handle or id.

        Use this to inspect or quote a document you (or an earlier turn) saved —
        e.g. before ``artifacts.update`` to see the current content.
        """
        return self._invoker.invoke(
            _GET_TOOL,
            {"artifact_id": _extract_id(artifact)},
        )

    def update(
        self,
        artifact: Any,
        content: str,
        *,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Replace an existing artifact's content in place (same id).

        Use this to refine/extend/correct an artifact you already saved —
        reusing its identity — instead of minting a new one. Re-author the FULL
        document with the revision applied; the saved bytes ARE the document.

        Args:
            artifact: The saved artifact's handle or id (from ``artifacts.write``).
            content: The new, complete artifact content you authored.
            title: Optional new title (keeps the existing one if omitted).

        Returns:
            A ``WorkspaceObject`` handle for the updated artifact.
        """
        arguments: dict[str, Any] = {
            "artifact_id": _extract_id(artifact),
            "content": content,
        }
        if title is not None:
            arguments["title"] = title
        result = self._invoker.invoke(_UPDATE_TOOL, arguments)
        # Re-record lineage on update — the revised content may draw from a
        # different set of datasets. Same id, so edges upsert.
        self._invoker.record_artifact_lineage(result)
        return result

    def delete(self, artifact: Any) -> dict[str, Any]:
        """Delete a saved artifact by handle or id."""
        return self._invoker.invoke(
            _DELETE_TOOL,
            {"artifact_id": _extract_id(artifact)},
        )
