import type { LineageGraphResponse } from "@fangorn/core";
import { TEXT_EXTRACTION_TRANSFORMATION } from "./chunk-columns";

/** A document extraction found in a lineage graph, and the file it read. */
export interface ExtractionTrace {
  /** The dataset a document-extraction tool wrote. */
  extractionId: string;
  /** The uploaded file it was extracted from: the extraction's input blob. */
  documentId: string;
}

/**
 * The document extractions in a lineage graph, each with its source document.
 *
 * It follows the same provenance signal Xylem uses to validate a citation: an
 * extraction is a dataset whose recorded transformation is the text-extraction
 * one. The two are not the same algorithm, and are deliberately not aligned:
 *
 * - Xylem's `_trace_to_extraction` walks `parent_dataset_ids` from the cited
 *   dataset, accepts SEVERAL extractions behind it, and takes each block's
 *   document from its `document_id` column, because a citation may name blocks
 *   of many documents.
 * - This walks the lineage graph's EDGES, takes the document as the BLOB the
 *   extraction's producing invocation read, and leaves out an extraction whose
 *   document cannot be named with certainty (no blob input, or several). A
 *   viewer has to open exactly one document, so being stricter than citations is
 *   right here. Do not "fix" one side to match the other.
 */
export function extractionsIn(graph: LineageGraphResponse | undefined): ExtractionTrace[] {
  if (!graph) return [];
  const nodes = new Map(graph.nodes.map((n) => [n.id, n]));
  const traces: ExtractionTrace[] = [];

  for (const node of graph.nodes) {
    if (node.type !== "dataset" || node.transformation !== TEXT_EXTRACTION_TRANSFORMATION) {
      continue;
    }
    // invocation -> extraction (output edge), then dataset -> invocation (inputs)
    const producers = graph.edges
      .filter((e) => e.target === node.id && nodes.get(e.source)?.type === "invocation")
      .map((e) => e.source);
    const blobs = new Set(
      graph.edges
        .filter((e) => producers.includes(e.target))
        .map((e) => nodes.get(e.source))
        .filter((n) => n?.type === "dataset" && n.structure === "blob")
        .map((n) => n!.id),
    );
    if (blobs.size === 1) {
      traces.push({ extractionId: node.id, documentId: [...blobs][0] });
    }
  }
  return traces;
}

/**
 * Pick the extraction a table belongs to.
 *
 * One extraction in the lineage is the answer. Several (a join of two
 * extracted documents) is ambiguous: the table's own `document_id` values may
 * settle it, but only when they name exactly one of the documents. Otherwise
 * nothing is chosen, so no action is offered rather than the wrong document.
 *
 * @param traces Extractions found in the table's lineage.
 * @param rowDocumentIds Distinct `document_id` values in the table's rows, when known.
 */
export function chooseExtraction(
  traces: ExtractionTrace[],
  rowDocumentIds: readonly string[] = [],
): ExtractionTrace | null {
  if (traces.length === 1) return traces[0];
  if (traces.length === 0 || rowDocumentIds.length !== 1) return null;
  const matching = traces.filter((t) => t.documentId === rowDocumentIds[0]);
  return matching.length === 1 ? matching[0] : null;
}
