"use client";

import { useCallback, useMemo } from "react";
import { useObjectData, useObjectSchema, useWorkspaceObject } from "@/hooks/use-workspace-objects";
import { useDatasetLineage } from "@/hooks/use-dataset-lineage";
import { isDocumentMime } from "@/lib/utils/artifact-mime";
import {
  CHUNK_DOCUMENT_ID_COLUMN,
  CHUNK_IDENTITY_COLUMN,
  EXTRACTION_LINEAGE_DEPTH,
} from "@/lib/documents/chunk-columns";
import { chooseExtraction, extractionsIn } from "@/lib/documents/extraction-trace";
import {
  hasBlockGeometry,
  indexBlocks,
  rowsToHighlights,
} from "@/lib/documents/block-highlights";

/** Where one row sits on the document: which table's row to draw, and on which page. */
export interface BlockTarget {
  /** Extracted-text table that holds the row's geometry. */
  blocksDatasetId: string;
  /** The row's id in that table (as in its Rows tab). */
  blockRowId: string;
  page: number;
}

interface UseBlockSourceReturn {
  /**
   * The table is a document extraction, or derived from one, and its source
   * document is a PDF/PNG/JPEG in the workspace.
   */
  isExtractedText: boolean;
  /** The document the blocks were extracted from; set only when `isExtractedText`. */
  documentId: string | null;
  /** Place a row on the document; null when it has no drawable block. */
  resolveRow: (row: Record<string, unknown>, rowId: string) => BlockTarget | null;
  loading: boolean;
}

function asRows(data: unknown): Record<string, unknown>[] {
  return Array.isArray(data) ? (data as Record<string, unknown>[]) : [];
}

/**
 * Work out whether a table is extracted text that can be drawn on its source
 * document, and where each row goes.
 *
 * Eligibility comes from provenance, not from column names: the table's lineage
 * must contain a dataset the text-extraction tool wrote (its recorded
 * `transformation`), and that extraction's input BLOB, followed through the
 * graph's edges, is the document. That is the same provenance signal
 * `ResolveCitations` trusts, applied more strictly because a viewer must pick
 * one document (see `extractionsIn` for how the two differ). Column names only
 * say HOW to draw once that holds:
 *
 *  - a table with page and bbox columns draws from its own rows;
 *  - a table that kept `block_id` but dropped the geometry looks each block up
 *    in the extraction it came from.
 *
 * A lineage with several extractions (a join of two documents) is ambiguous
 * unless the table's own `document_id` values name exactly one of them; then no
 * action is offered rather than a guess.
 *
 * Known limit: a derived table is resolved against the extraction's rows as
 * `/data` returns them, which Xylem caps (MAX_DATASET_ROWS, 10,000). Blocks past
 * the cap get no action; a lookup route over `read_rows_by_key` would lift it.
 *
 * Lineage and rows are only fetched once the schema shows a shape that could
 * qualify, so ordinary datasets pay for nothing.
 */
export function useBlockSource(datasetId: string | null): UseBlockSourceReturn {
  const { data: schema, isLoading: schemaLoading } = useObjectSchema(datasetId);
  const columns = schema?.columns ?? [];
  const hasGeometry = !!schema && hasBlockGeometry(columns);
  const hasDocumentColumn = columns.some((c) => c.name === CHUNK_DOCUMENT_ID_COLUMN);
  const keepsBlockId = columns.some((c) => c.name === CHUNK_IDENTITY_COLUMN);
  const couldQualify = hasGeometry || keepsBlockId;

  const { data: lineage, isLoading: lineageLoading } = useDatasetLineage(
    couldQualify ? datasetId : null,
    { direction: "ancestors", depth: EXTRACTION_LINEAGE_DEPTH },
  );
  const traces = useMemo(() => extractionsIn(lineage), [lineage]);

  // Only a lineage with several extractions needs the table's own document ids.
  const needsOwnRows = hasGeometry && hasDocumentColumn && traces.length > 1;
  const { data: ownData, isLoading: ownLoading } = useObjectData(
    needsOwnRows ? datasetId : null,
  );
  const rowDocumentIds = useMemo(
    () => (needsOwnRows ? rowsToHighlights(asRows(ownData?.data)).documentIds : []),
    [needsOwnRows, ownData],
  );
  const trace = useMemo(
    () => chooseExtraction(traces, rowDocumentIds),
    [traces, rowDocumentIds],
  );

  // A derived table is placed through the extraction it came from.
  const sourceId = !hasGeometry && keepsBlockId && trace ? trace.extractionId : null;
  const { data: sourceData, isLoading: sourceLoading } = useObjectData(sourceId);
  const blockIndex = useMemo(
    () => indexBlocks(asRows(sourceData?.data)),
    [sourceData],
  );

  // The document must exist and be something the viewer renders.
  const { data: documentObject, isLoading: documentLoading } = useWorkspaceObject(
    trace?.documentId ?? null,
  );
  const isDocument =
    !!documentObject &&
    documentObject.structure === "blob" &&
    isDocumentMime(documentObject.mime_type);
  const isExtractedText = !!trace && couldQualify && isDocument;

  const resolveRow = useCallback(
    (row: Record<string, unknown>, rowId: string): BlockTarget | null => {
      if (!isExtractedText || !datasetId) return null;
      if (hasGeometry) {
        const [drawable] = rowsToHighlights([row]).highlights;
        return drawable
          ? { blocksDatasetId: datasetId, blockRowId: rowId, page: drawable.page }
          : null;
      }
      const blockId = row[CHUNK_IDENTITY_COLUMN];
      const hit = typeof blockId === "string" ? blockIndex.get(blockId) : undefined;
      return hit && sourceId
        ? { blocksDatasetId: sourceId, blockRowId: hit.id, page: hit.page }
        : null;
    },
    [isExtractedText, datasetId, hasGeometry, blockIndex, sourceId],
  );

  return {
    isExtractedText,
    documentId: isExtractedText ? trace.documentId : null,
    resolveRow,
    loading:
      schemaLoading || lineageLoading || ownLoading || sourceLoading || documentLoading,
  };
}
