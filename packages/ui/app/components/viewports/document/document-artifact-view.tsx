"use client";

import { useMemo, useState } from "react";
import { useCitationStore } from "@/lib/store/citation-slice";
import { useSelectionStore } from "@/lib/store/selection-slice";
import { useObjectData } from "@/hooks/use-workspace-objects";
import { indexBlocks, rowsToHighlights } from "@/lib/documents/block-highlights";
import { namespacedFeatureKey, parseNamespacedKey } from "@/lib/map/feature-identity";
import { DocumentViewer } from "./document-viewer";
import type { DocumentHighlight } from "./bbox-overlay";

interface DocumentArtifactViewProps {
  documentId: string;
  mimeType: string;
  title: string;
  /** Citation to focus: its answer's boxes are drawn and its page is opened. */
  citationId?: string;
  /** Explicit page to open; wins over the focused citation's page. */
  page?: number;
  /**
   * Extracted-text table (or a query over one) to draw on the document: every
   * row with a page and bbox becomes a box, and selecting a row in the
   * explorer selects its box and vice versa.
   */
  blocksDatasetId?: string;
  /**
   * Draw only these rows of `blocksDatasetId` (ids as in the explorer's Rows
   * tab) and open on the first one. Without it every row is drawn.
   */
  blockRowIds?: string[];
  /**
   * Like `blockRowIds` but by the table's `block_id` values, which is what an
   * agent knows. Each is looked up in `blocksDatasetId`; unknown ids are
   * ignored. Combined with `blockRowIds` when both are given.
   */
  blockIds?: string[];
  /**
   * Keep the explorer's row selection and the boxes in step: selecting a row
   * moves the box, and clicking a box selects the row. Only meaningful when the
   * explorer is showing `blocksDatasetId` itself (a table with its own
   * geometry). For a derived table the rows on screen belong to a different
   * dataset than the one the boxes come from, so a selection key for the
   * extraction would never match a row, and writing one would replace the
   * reader's selection with a row that isn't on screen. Off unless set.
   */
  syncSelection?: boolean;
  /**
   * Identity of the request that opened this. A new one counts as a new request
   * even when every other value matches, so re-opening the same target brings
   * the reader back to it instead of leaving them where they paged to.
   */
  requestId?: string;
}

/**
 * A source document in the artifacts viewport, outlined with whatever opened
 * it: the focused citation's answer and/or the rows of an extracted-text table
 * (`blocksDatasetId`, limited to `blockRowIds`). With neither, it opens plain
 * on `page` or page 1.
 *
 * - **Citations:** every citation of the focused citation's answer that sits on
 *   this document is drawn, labelled with its reference number; the focused one
 *   is emphasised and scrolled into view.
 * - **Table rows:** each row with a page and bbox is drawn, coloured by block
 *   type. Named `blockRowIds` open on the first row's page with that row
 *   emphasised; without them every row of this document is drawn. With
 *   `syncSelection` (the explorer is showing `blocksDatasetId` itself, i.e. a
 *   table with its own geometry), selecting a row selects its box and clicking a
 *   box selects its row. A table derived from an extraction is not kept in
 *   sync: its rows are a different dataset from the boxes' source.
 * - **Page:** an explicit `page` wins over the first row's or the citation's.
 *   A new `requestId` puts the reader back on the requested target even if
 *   they have paged away since.
 */
export function DocumentArtifactView({
  documentId,
  mimeType,
  title,
  citationId,
  page,
  blocksDatasetId,
  blockRowIds,
  blockIds,
  syncSelection = false,
  requestId,
}: DocumentArtifactViewProps) {
  const citations = useCitationStore((s) => s.citations);
  const { data: blocksData } = useObjectData(blocksDatasetId ?? null);
  const selectedKeys = useSelectionStore((s) => s.selectedFeatureIds);
  const setSelection = useSelectionStore((s) => s.setSelection);

  const blockHighlights = useMemo<DocumentHighlight[]>(() => {
    const rows = Array.isArray(blocksData?.data)
      ? (blocksData!.data as Record<string, unknown>[])
      : [];
    const all = rowsToHighlights(rows, documentId).highlights;
    if (!blockRowIds && !blockIds) return all;
    const wanted = new Set(blockRowIds);
    if (blockIds) {
      const index = indexBlocks(rows);
      for (const blockId of blockIds) {
        const hit = index.get(blockId);
        if (hit) wanted.add(hit.id);
      }
    }
    return all.filter((h) => wanted.has(h.id));
  }, [blocksData, documentId, blockRowIds, blockIds]);
  // When opened for specific blocks, the first one is the emphasised box.
  const rowFocus = blockRowIds || blockIds ? blockHighlights[0] : undefined;

  // The explorer row selected for this table, if any: its box is the active
  // one and its page is the one to show.
  const selectedBlockId = useMemo(() => {
    if (!blocksDatasetId || !syncSelection) return null;
    for (const key of selectedKeys) {
      const parsed = parseNamespacedKey(key);
      if (parsed?.datasetId === blocksDatasetId) return parsed.featureId;
    }
    return null;
  }, [selectedKeys, blocksDatasetId, syncSelection]);
  const selectedBlock = blockHighlights.find((h) => h.id === selectedBlockId);

  const focused = citationId ? citations[citationId] : undefined;
  const requestedPage = page ?? focused?.page ?? rowFocus?.page ?? 1;
  const requestedActive = citationId ?? rowFocus?.id ?? null;

  const citationHighlights = useMemo<DocumentHighlight[]>(() => {
    if (!focused) return [];
    return Object.values(citations)
      .filter(
        (c) =>
          c.response_id === focused.response_id &&
          c.document_id === documentId &&
          c.bbox !== undefined &&
          c.page !== undefined,
      )
      .sort((a, b) => (a.reference_number ?? 0) - (b.reference_number ?? 0))
      .map((c) => ({
        id: c.citation_id,
        page: c.page!,
        bbox: c.bbox!,
        label: c.reference_number,
      }));
  }, [citations, focused, documentId]);
  const highlights = useMemo(
    () => [...blockHighlights, ...citationHighlights],
    [blockHighlights, citationHighlights],
  );

  // Follow the request when a new citation (or page) is pushed into the
  // viewport, while leaving the reader's own paging alone in between.
  // Adjusted during render, React's documented way to reset state on a prop
  // change; an effect would paint one frame on the stale page first.
  const requestKey = `${requestId ?? ""}|${documentId}|${citationId ?? ""}|${page ?? ""}|${requestedPage}|${requestedActive ?? ""}`;
  const [seenKey, setSeenKey] = useState(requestKey);
  const [currentPage, setCurrentPage] = useState(requestedPage);
  const [activeId, setActiveId] = useState<string | null>(requestedActive);
  if (seenKey !== requestKey) {
    setSeenKey(requestKey);
    setCurrentPage(requestedPage);
    setActiveId(requestedActive);
  }

  // A newly selected explorer row takes the reader to its box. Clearing the
  // selection leaves the page and emphasis where they are.
  const [seenSelected, setSeenSelected] = useState<string | null>(selectedBlockId);
  if (seenSelected !== selectedBlockId) {
    setSeenSelected(selectedBlockId);
    if (selectedBlock) {
      setCurrentPage(selectedBlock.page);
      setActiveId(selectedBlock.id);
    }
  }

  // Clicking a block box selects its row in the explorer when that table is the
  // one on screen; citation boxes, and boxes of a derived table's extraction,
  // only move the local emphasis.
  const handleSelect = (id: string) => {
    setActiveId(id);
    if (syncSelection && blocksDatasetId && blockHighlights.some((h) => h.id === id)) {
      setSelection([namespacedFeatureKey(blocksDatasetId, id)]);
    }
  };

  return (
    <DocumentViewer
      documentId={documentId}
      mimeType={mimeType}
      title={title}
      page={currentPage}
      onPageChange={setCurrentPage}
      highlights={highlights}
      activeHighlightId={activeId}
      onSelectHighlight={handleSelect}
    />
  );
}
