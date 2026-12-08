"""Tool result persistence.

After a roots tool returns, its result may carry content worth persisting
to the catalogue. This service owns that single concern — inspecting the
result's content and routing it:

1. **Labeled WorkspaceObject** (``label="dataset"``): already written to S3
   by the roots server; register its metadata in the catalogue.
2. **Mime-typed content**: persist as a DOCUMENT blob.
3. **Everything else**: nothing to persist.

It returns a :class:`ToolResultPersistence` describing what was stored, so
the invocation flow can enrich the tool response and record lineage.
"""

from __future__ import annotations

import base64
import json
import uuid
from typing import TYPE_CHECKING

from fangorn.heartwood.enums import ContentLabels
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import ToolCallMeta, WorkspaceObject
from fangorn.xylem.domain.exceptions import (
    ObjectOverwriteDeniedException,
    ResultRegistrationError,
)
from fangorn.xylem.domain.models import (
    DatasetReceipt,
    ToolResultPersistence,
    build_dataset_summary,
)

if TYPE_CHECKING:
    from fangorn.xylem.domain.interfaces import OverwriteCheck
    from fangorn.xylem.domain.services.catalogue import ObjectCatalogueService

# Backstop against a tool that labels an oversized block as a PREVIEW — see
# _collect_preview_blocks for the selection rules. Overridable at deploy time
# via XYLEM_MAX_PREVIEW_CHARS.
_DEFAULT_MAX_PREVIEW_CHARS = 4000


class ToolResultPersister:
    """Persists tool-result content to the catalogue and describes what was stored.

    Composes the object catalogue (the write authority) for dataset
    registration and document storage — the write-side counterpart to
    DatasetReferenceResolver's read-side resolution.
    """

    def __init__(
        self,
        catalogue: "ObjectCatalogueService",
        max_preview_chars: int = _DEFAULT_MAX_PREVIEW_CHARS,
    ):
        self._catalogue = catalogue
        self._max_preview_chars = max_preview_chars

    async def persist(
        self,
        result,
        tool_name: str,
        server_id: str,
        workspace_id: str,
        tool_call_meta: ToolCallMeta | None = None,
        parent_dataset_ids: list[str] | None = None,
        may_overwrite: OverwriteCheck | None = None,
    ) -> ToolResultPersistence | None:
        """Persist result content if any is a dataset or document.

        Returns the persistence outcome, or None when nothing was stored.
        Persistence is best-effort for documents and unparseable content: that
        failure never breaks the tool response (the caller still holds the raw
        content). Two failures are raised because passing them through would
        hand the agent a dataset id the catalogue cannot resolve: a refused
        overwrite (an authorization decision) and a dataset the catalogue could
        not register.

        Args:
            may_overwrite: Forwarded to ``catalogue.register_output``; decides
                whether a labeled output may replace an existing object.

        Raises:
            ObjectOverwriteDeniedException: If a labeled output names an
                existing object the caller may not write.
            ResultRegistrationError: If a labeled dataset's payload is invalid
                or the catalogue could not register it.
        """
        if not result.content:
            return None

        # The tool's own bounded preview (e.g. sample rows) is kept alongside
        # whatever we persist, so the LLM sees the values it computed and not
        # just a receipt. Collected once here where the full result is in view.
        preview = self._collect_preview_blocks(result)

        labeled_indices: set[int] = set()
        for i, content in enumerate(result.content):
            if ContentLabels.of(content) is not ContentLabels.DATASET:
                continue
            labeled_indices.add(i)
            persisted = await self._persist_labeled_dataset(
                content,
                tool_name=tool_name,
                server_id=server_id,
                workspace_id=workspace_id,
                tool_call_meta=tool_call_meta,
                parent_dataset_ids=parent_dataset_ids,
                may_overwrite=may_overwrite,
            )
            if persisted is not None:
                persisted.preview = preview
                return persisted

        for i, content in enumerate(result.content):
            if i in labeled_indices:
                continue
            persisted = await self._persist_mime_document(
                content,
                tool_name=tool_name,
                server_id=server_id,
                workspace_id=workspace_id,
                tool_call_meta=tool_call_meta,
                parent_dataset_ids=parent_dataset_ids,
            )
            if persisted is not None:
                persisted.preview = preview
                return persisted

        return None

    async def _persist_labeled_dataset(
        self,
        content,
        tool_name: str,
        server_id: str,
        workspace_id: str,
        tool_call_meta: ToolCallMeta | None,
        parent_dataset_ids: list[str] | None,
        may_overwrite: OverwriteCheck | None = None,
    ) -> ToolResultPersistence | None:
        """Register a labeled WorkspaceObject's metadata in the catalogue."""
        text = getattr(content, "text", None)
        if not text:
            return None

        # Best-effort for a parse error or missing fields — the caller already
        # has the data in result.content. The broad catch is deliberate: a
        # narrow (JSONDecodeError, TypeError) handler here let a KeyError
        # escape and surface as an opaque 500. A registration failure is the
        # exception and re-raises below: the content names a dataset id the
        # catalogue never recorded.
        try:
            data = json.loads(text)
            if not self._is_workspace_object(data):
                return None

            declared_parents = (
                data.get("provenance", {}).get("parent_ids") or parent_dataset_ids or []
            )
            output = await self._register_output(
                data, workspace_id, tool_call_meta, declared_parents, may_overwrite
            )

            # The receipt is a projection of the validated WorkspaceObject, not
            # the raw payload: every field comes from a typed attribute, so the
            # same tool output always yields the same receipt regardless of
            # which extra keys a given tool happened to emit.
            return ToolResultPersistence(
                datastore_ref=output.id,
                declared_parents=declared_parents,
                artifact=output.ref.model_dump(),
                result_summary=build_dataset_summary(
                    DatasetReceipt.from_workspace_object(output)
                ),
            )
        except (ObjectOverwriteDeniedException, ResultRegistrationError):
            raise
        except Exception:
            logger.opt(exception=True).warning(
                "Failed to persist labeled dataset content; "
                "returning tool result unpersisted",
                tool_name=tool_name,
                server_id=server_id,
            )
            return None

    async def _persist_mime_document(
        self,
        content,
        tool_name: str,
        server_id: str,
        workspace_id: str,
        tool_call_meta: ToolCallMeta | None,
        parent_dataset_ids: list[str] | None,
    ) -> ToolResultPersistence | None:
        """Persist mime-typed content as a document blob."""
        mime_type = self._content_mime_type(content)
        if not mime_type:
            return None

        raw = self._content_payload(content)
        if raw is None:
            return None

        document_id = f"doc-{server_id}-{tool_name}-{str(uuid.uuid4())[:8]}"
        title = f"Result from {tool_name}"

        # This is the fallback path for raw mime-typed content (e.g. an image
        # blob) — NOT artifacts. Agent-authored artifacts come back as labeled
        # WorkspaceObjects (handled above, keeping their own title) and their
        # lineage is recorded by entmoot's POST /lineage/artifact call, not
        # here. Any parents passed through are still forwarded, same as
        # structured outputs.
        meta = await self._catalogue.put_document(
            workspace_id=workspace_id,
            document_id=document_id,
            source=server_id,
            content=raw,
            title=title,
            mime_type=mime_type,
            parent_dataset_ids=parent_dataset_ids,
            execution_id=(tool_call_meta.execution_id if tool_call_meta else None),
        )

        return ToolResultPersistence(
            datastore_ref=document_id,
            declared_parents=parent_dataset_ids or [],
            artifact={
                "id": document_id,
                "title": title,
                "source": server_id,
                "mime_type": mime_type,
                "size": meta.size,
            },
            result_summary=build_dataset_summary(
                DatasetReceipt(
                    dataset_id=document_id,
                    title=title,
                    size=meta.size,
                    type_label=f"document ({mime_type})",
                )
            ),
        )

    async def _register_output(
        self,
        data: dict,
        workspace_id: str,
        tool_call_meta: ToolCallMeta | None,
        parent_dataset_ids: list[str],
        may_overwrite: OverwriteCheck | None = None,
    ) -> WorkspaceObject:
        """Validate worker output and register it via the catalogue.

        Raises:
            ResultRegistrationError: If validation or registration fails.
        """
        try:
            output = WorkspaceObject.model_validate(data)
        except Exception as e:
            logger.opt(exception=True).error(
                "Worker dataset payload is not a valid WorkspaceObject",
                dataset_id=data.get("id"),
            )
            # Deterministic: re-running the tool reproduces it.
            raise ResultRegistrationError(
                data.get("id"), str(e), ErrorCode.INVOCATION_ERROR
            ) from e
        try:
            await self._catalogue.register_output(
                output,
                workspace_id=workspace_id,
                tool_call_meta=tool_call_meta,
                parent_dataset_ids=parent_dataset_ids,
                may_overwrite=may_overwrite,
            )
            return output
        except ObjectOverwriteDeniedException:
            raise
        except Exception as e:
            logger.opt(exception=True).error(
                "Failed to register worker dataset",
                dataset_id=data.get("id"),
            )
            raise ResultRegistrationError(data.get("id"), str(e)) from e

    def _collect_preview_blocks(self, result) -> list[dict]:
        """Pull PREVIEW-labeled, assistant-facing blocks from a tool result.

        Persisting a result replaces the tool's output with a compact receipt
        so the raw payload never floods the LLM context. A tool keeps a
        bounded view of its result (e.g. a few sample rows) by labeling that
        block PREVIEW — without it the agent has only a receipt and may invent
        values it actually computed.

        Selection is by label, not size: only PREVIEW-labeled text blocks are
        kept, so an unlabeled raw dump is always stripped regardless of size.
        The ``max_preview_chars`` cap is only a backstop against a block that
        is labeled PREVIEW but is unexpectedly large. Returns MCP content dicts.
        """
        previews: list[dict] = []
        for content in result.content or []:
            if getattr(content, "type", None) != "text":
                continue
            text = getattr(content, "text", None)
            if not text:
                continue
            if ContentLabels.of(content) is not ContentLabels.PREVIEW:
                continue
            if len(text) > self._max_preview_chars:
                logger.warning(
                    "Dropping oversized PREVIEW block ({} chars > {} cap)",
                    len(text),
                    self._max_preview_chars,
                )
                continue
            previews.append({"type": "text", "text": text})
        return previews

    @staticmethod
    def _content_mime_type(content) -> str | None:
        annotations = getattr(content, "annotations", None)
        return getattr(annotations, "mime_type", None) if annotations else None

    @staticmethod
    def _content_payload(content) -> str | bytes | None:
        """Extract the raw payload from text or base64 ``data`` content."""
        text = getattr(content, "text", None)
        if text:
            return text
        encoded = getattr(content, "data", None)
        if encoded:
            return base64.b64decode(encoded)
        return None

    @staticmethod
    def _is_workspace_object(data: object) -> bool:
        """Check a parsed payload is a WorkspaceObject from a worker."""
        return (
            isinstance(data, dict)
            and "structure" in data
            and "id" in data
            and "workspace_id" in data
        )


__all__ = ["ToolResultPersister"]
