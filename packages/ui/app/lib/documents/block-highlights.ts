import type { DocumentHighlight } from "@/components/viewports/document/bbox-overlay";
import {
  CHUNK_BBOX_COLUMNS,
  CHUNK_BLOCK_TYPE_COLUMN,
  CHUNK_DOCUMENT_ID_COLUMN,
  CHUNK_IDENTITY_COLUMN,
  CHUNK_PAGE_COLUMN,
  CHUNK_TEXT_COLUMN,
} from "./chunk-columns";

/** Columns an extracted-text table must carry to be drawable on its source. */
const GEOMETRY_COLUMNS = [CHUNK_PAGE_COLUMN, ...CHUNK_BBOX_COLUMNS] as const;

const [LEFT, TOP, WIDTH, HEIGHT] = CHUNK_BBOX_COLUMNS;

/**
 * True when a table has the per-block page and bounding box columns, i.e. it
 * is `AnalyzeDocument` output or a query that kept those columns.
 */
export function hasBlockGeometry(columns: { name: string }[]): boolean {
  const names = new Set(columns.map((c) => c.name));
  return GEOMETRY_COLUMNS.every((c) => names.has(c));
}

function toNumber(value: unknown): number | null {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string" && value.trim() !== "") {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

/**
 * Row id used by the explorer's Rows tab (`id` column, else the row's position
 * in the dataset). Highlights share it so a selected row and its box are the
 * same selection key.
 */
export function rowId(row: Record<string, unknown>, index: number): string {
  return String(row.id ?? `row-${index}`);
}

export interface BlockRowHighlights {
  highlights: DocumentHighlight[];
  /** Distinct `document_id` values, in first-seen order. */
  documentIds: string[];
}

/**
 * Turn extracted-text rows into page-relative boxes.
 *
 * Rows without a page or a complete bbox (e.g. PAGE blocks, or a query that
 * produced nulls) are skipped. With `documentId`, rows that belong to another
 * document are skipped too; rows with no `document_id` column are kept, since
 * a query may have dropped it.
 */
export function rowsToHighlights(
  rows: Record<string, unknown>[],
  documentId?: string,
): BlockRowHighlights {
  const highlights: DocumentHighlight[] = [];
  const documentIds: string[] = [];
  const seenDocs = new Set<string>();

  rows.forEach((row, index) => {
    const doc =
      typeof row[CHUNK_DOCUMENT_ID_COLUMN] === "string"
        ? (row[CHUNK_DOCUMENT_ID_COLUMN] as string)
        : null;
    if (doc && !seenDocs.has(doc)) {
      seenDocs.add(doc);
      documentIds.push(doc);
    }
    if (documentId && doc && doc !== documentId) return;

    const page = toNumber(row[CHUNK_PAGE_COLUMN]);
    const left = toNumber(row[LEFT]);
    const top = toNumber(row[TOP]);
    const width = toNumber(row[WIDTH]);
    const height = toNumber(row[HEIGHT]);
    if (page === null || left === null || top === null) return;
    if (width === null || height === null) return;

    highlights.push({
      id: rowId(row, index),
      page,
      bbox: { left, top, width, height },
      kind:
        typeof row[CHUNK_BLOCK_TYPE_COLUMN] === "string"
          ? (row[CHUNK_BLOCK_TYPE_COLUMN] as string)
          : undefined,
      text:
        typeof row[CHUNK_TEXT_COLUMN] === "string"
          ? (row[CHUNK_TEXT_COLUMN] as string)
          : undefined,
    });
  });

  return { highlights, documentIds };
}

export interface BlockLocation {
  /** Row id in the extracted-text table (as in the Rows tab). */
  id: string;
  page: number;
}

/**
 * Index an extracted-text table by `block_id`, so rows of a table derived from
 * it can be placed on the document without carrying the geometry themselves.
 * Only blocks that can be drawn are indexed; the first row wins on a repeat.
 */
export function indexBlocks(
  rows: Record<string, unknown>[],
): Map<string, BlockLocation> {
  const index = new Map<string, BlockLocation>();
  rows.forEach((row, i) => {
    const blockId = row[CHUNK_IDENTITY_COLUMN];
    if (typeof blockId !== "string" || index.has(blockId)) return;
    const [drawable] = rowsToHighlights([row]).highlights;
    if (!drawable) return;
    index.set(blockId, { id: rowId(row, i), page: drawable.page });
  });
  return index;
}
