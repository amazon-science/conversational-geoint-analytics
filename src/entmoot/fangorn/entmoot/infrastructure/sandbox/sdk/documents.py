"""SDK ``documents`` namespace: extract uploaded source documents and cite them.

``documents.analyze`` extracts an uploaded document into a chunk dataset (one
row per text block, via ``AnalyzeDocument``). The model answers from those rows
and cites the block ids it used with ``documents.cite``. It never writes page
numbers or coordinates: this namespace sends the dataset handle and block ids to
Xylem's ``ResolveCitations``, which checks them against that dataset and the
caller's workspace and reads page and bounding box from the rows. Only the
citations Xylem returns are published as ``CitationEvent``s, which the chat
persists, so a reload restores the markers and boxes.

"Documents" here are *source* documents the user uploaded, not the
agent-authored artifacts that ``artifacts`` manages.

A call that cited nothing raises :class:`CitationRejected` rather than returning
a report the model could narrate as success, the same contract as
``ui.UIActionRejected``.
"""

from __future__ import annotations

from typing import Any

from fangorn.entmoot.infrastructure.sandbox.sdk._refs import resolve_id
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import CitationResolution

_ANALYZE_DOCUMENT_TOOL = "roots-text-documents_AnalyzeDocument"
_RESOLVE_CITATIONS_TOOL = "xylem-workspace_ResolveCitations"
_NOT_DELIVERED = (
    "the citation was valid but could not be delivered to the chat, so it was "
    "not recorded. Do not write a marker for it; retry the same call."
)


class CitationRejected(RuntimeError):
    """Raised when none of the block ids the model tried to cite was recorded.

    Surfaced to the model as a tool error so an unverifiable or undelivered
    citation can never be narrated as a real one. Carries the reason for each id.
    """


class DocumentsNamespace(SandboxNamespace):
    """SDK documents.* namespace: extraction and validated, persisted citations."""

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker

    def analyze(self, document: Any, title: str | None = None) -> dict[str, Any]:
        """Extract an uploaded document so you can read and cite it.

        Pass the uploaded document (a PDF, TIFF, PNG or JPEG): its handle from
        ``workspace.find(...)``, or its id. Returns the chunk dataset, one row
        per text block with ``block_id``, ``page`` and ``text``. Query it with
        ``analytics.sql(...)``, then cite the ``block_id`` values you used with
        ``documents.cite(chunks, block_ids)``.

        Args:
            document: The uploaded document's handle or id.
            title: Name for the chunk dataset (default: the document's title).

        Returns:
            A WorkspaceObject handle for the chunk dataset.
        """
        ref = self._invoker.coerce_ref(document)
        name = _title_of(document) or (ref if isinstance(ref, str) else ref["id"])
        return self._invoker.invoke(
            _ANALYZE_DOCUMENT_TOOL,
            {"document": ref, "output_title": title or f"{name} blocks"},
        )

    def cite(self, dataset: Any, block_ids: list[str] | str) -> dict[str, Any]:
        """Cite blocks of an extracted document in your answer.

        Pass the chunk dataset the rows came from (the handle returned by
        ``documents.analyze`` or ``workspace.find``) and the ``block_id`` values
        you actually used, exactly as the query returned them. Xylem validates
        each id and supplies the document, page, and bounding box; never write
        coordinates yourself. Accepted citations appear in the chat as numbered
        sources that open the document with the region outlined, and are kept
        when the chat is reloaded. Ids that could not be cited come back under
        ``rejected`` with the reason (Xylem refused them, or the citation could
        not be delivered to the chat); only cite what is under ``cited``, and
        never retry a refused id with guesses.

        Args:
            dataset: Chunk dataset handle (a WorkspaceObject).
            block_ids: One block id or a list, from a query over ``dataset``.

        Returns:
            ``{"cited": [{reference_number, block_id, document_id,
            document_title, page, text}], "rejected": [{block_id, reason}]}``.

        Raises:
            CitationRejected: If none of the block ids could be recorded.
        """
        dataset_id = resolve_id(
            dataset,
            prefix="`dataset` must be the chunk dataset the block ids came from.",
            suffix=(
                "Pass the handle from documents.analyze or workspace.find(...); "
                "do not transcribe an id."
            ),
        )
        ids = [block_ids] if isinstance(block_ids, str) else list(block_ids)
        if not ids or not all(isinstance(b, str) and b.strip() for b in ids):
            raise ValueError(
                "`block_ids` must be a non-empty list of block_id strings taken "
                "from a query over the chunk dataset."
            )

        raw = self._invoker.invoke(
            _RESOLVE_CITATIONS_TOOL,
            {"dataset_id": dataset_id, "block_ids": ids},
        )
        resolution = _parse_resolution(raw)

        cited: list[dict[str, Any]] = []
        rejected = [r.model_dump() for r in resolution.rejected]
        for citation in resolution.citations:
            number = self._invoker.emit_citation(citation)
            if number is None:
                # Xylem vouched for it, but it never reached the chat, so there
                # is no persisted citation for a `[n]` marker to point at.
                rejected.append({
                    "block_id": citation.block_id,
                    "reason": _NOT_DELIVERED,
                })
                continue
            cited.append({
                "reference_number": number,
                "block_id": citation.block_id,
                "document_id": citation.document_id,
                "document_title": citation.document_title,
                "page": citation.page,
                "text": citation.text,
            })

        if rejected:
            logger.warning(
                "Xylem rejected citations",
                requested=len(ids),
                cited=len(cited),
                rejected=rejected,
            )
        if not cited:
            reasons = "\n".join(f"- {r['block_id']}: {r['reason']}" for r in rejected)
            raise CitationRejected(
                "No citation was recorded. Do not tell the user the answer is "
                f"cited.\n{reasons}"
            )
        return {"cited": cited, "rejected": rejected}


def _title_of(document: Any) -> str | None:
    """The title a document handle or ref dict carries, if any."""
    title = getattr(document, "title", None)
    if title is None and isinstance(document, dict):
        title = document.get("title")
    return title if isinstance(title, str) and title else None


def _parse_resolution(raw: Any) -> CitationResolution:
    """Validate Xylem's ResolveCitations payload.

    Raises:
        RuntimeError: If the payload is not a citation resolution. A malformed
            reply must not be mistaken for "nothing to cite" or, worse, cited.
    """
    if isinstance(raw, dict) and "citations" in raw:
        return CitationResolution.model_validate(raw)
    raise RuntimeError(
        "ResolveCitations returned an unexpected payload; no citation was "
        f"recorded. Got: {str(raw)[:200]}"
    )


__all__ = ["CitationRejected", "DocumentsNamespace"]
