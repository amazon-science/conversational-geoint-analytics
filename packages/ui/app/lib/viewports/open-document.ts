import { findViewportByType, useViewportStore } from "@/lib/store/viewport-slice";
import { nextRequestId } from "./request-id";

export interface OpenDocumentRequest {
  /** Source document (BLOB) to render. */
  documentId: string;
  /** Page to open on. */
  page?: number;
  /** Extracted-text table whose rows are drawn on the document. */
  blocksDatasetId?: string;
  /** Draw only these rows of `blocksDatasetId`; all rows when omitted. */
  blockRowIds?: string[];
  /**
   * Draw only the rows of `blocksDatasetId` with these `block_id` values, which
   * is what an agent knows. Combined with `blockRowIds` when both are given.
   */
  blockIds?: string[];
  /**
   * The explorer is showing `blocksDatasetId` itself, so its row selection and
   * the boxes can be kept in step. False for a table derived from the
   * extraction, whose rows are a different dataset than the boxes' source.
   */
  syncSelection?: boolean;
}

/**
 * Show a source document in the artifacts viewport, with extracted-text rows
 * outlined on it.
 *
 * This is the one writer of that pane's request state, for the explorer's row
 * action and the agent's `open_document` alike, so the state shape and what a
 * new request clears live in one place. The state merges into the pane's
 * existing state, so every key is written, undefined when unused: an omitted
 * key would keep the previous request's value. A stale `blockIds` or
 * `blockRowIds` would be outlined beside the new target and could become the
 * emphasised box, showing the analyst the wrong source.
 *
 * Reuses an open artifacts pane (clicking row after row must not stack panes);
 * otherwise splits one beside `fromViewportId`. The agent has no source
 * viewport: it ensures the pane exists first and passes `null`.
 *
 * Every call carries a new `requestId`. The other values alone cannot tell
 * "the same request again" from "no new request", so without it, re-opening
 * the same row after paging away would leave the reader where they were, and
 * re-opening the same document after going Back to the list would leave the
 * pane on the list: nothing in the state would have changed.
 */
export function openDocumentInArtifacts(
  fromViewportId: string | null,
  request: OpenDocumentRequest,
): void {
  const state = {
    requestId: nextRequestId(),
    objectId: request.documentId,
    page: request.page,
    blocksDatasetId: request.blocksDatasetId,
    blockRowIds: request.blockRowIds,
    blockIds: request.blockIds,
    syncSelection: request.syncSelection ?? false,
    citationId: undefined,
  };
  const store = useViewportStore.getState();
  if (findViewportByType(store.layout, "artifacts")) {
    store.setViewportStateByType("artifacts", state);
  } else if (fromViewportId) {
    store.splitViewportAs(fromViewportId, "horizontal", "artifacts", state);
  } else {
    console.error(
      "[openDocumentInArtifacts] no artifacts pane to reuse and no source viewport to split",
    );
  }
}
