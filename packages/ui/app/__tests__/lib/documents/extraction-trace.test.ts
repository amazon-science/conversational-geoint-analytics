/**
 * Contract for lib/documents/extraction-trace.ts:
 *
 * extractionsIn(graph) finds the document extractions in a lineage graph the way
 * Xylem's citation check does: a DATASET node whose recorded transformation is
 * the text-extraction one, with the BLOB read by its producing invocation,
 * followed through edges (document -> invocation -> extraction). It never picks
 * a blob out of the graph by node order, and an extraction whose document can't
 * be named with certainty (no blob input, or several) is left out.
 *
 * chooseExtraction(traces, rowDocumentIds): one extraction is the answer;
 * several (a join of two documents) are ambiguous unless the rows' document ids
 * name exactly one of them; none, or an unresolved ambiguity, is null.
 */
import type { LineageGraphResponse } from "@fangorn/core";
import { chooseExtraction, extractionsIn } from "@/lib/documents/extraction-trace";
import { TEXT_EXTRACTION_TRANSFORMATION } from "@/lib/documents/chunk-columns";

type Node = LineageGraphResponse["nodes"][number];
const ds = (id: string, extra: Partial<Node> = {}): Node => ({
  id,
  type: "dataset",
  label: id,
  structure: "structured",
  ...extra,
});
const blob = (id: string) => ds(id, { structure: "blob" });
const extraction = (id: string) => ds(id, { transformation: TEXT_EXTRACTION_TRANSFORMATION });
const inv = (id: string): Node => ({ id, type: "invocation", label: "AnalyzeDocument" });
const g = (nodes: Node[], edges: [string, string][]): LineageGraphResponse => ({
  root_id: nodes[0].id,
  nodes,
  edges: edges.map(([source, target]) => ({ source, target })),
});

describe("extractionsIn", () => {
  it("finds an extraction and the blob its invocation read", () => {
    const graph = g(
      [extraction("x"), inv("i"), blob("doc")],
      [["doc", "i"], ["i", "x"]],
    );

    expect(extractionsIn(graph)).toEqual([{ extractionId: "x", documentId: "doc" }]);
  });

  it("is empty without a graph", () => {
    expect(extractionsIn(undefined)).toEqual([]);
  });

  it("ignores a dataset whose transformation is something else, however it looks", () => {
    const graph = g(
      [ds("x", { transformation: "spatial_join" }), inv("i"), blob("doc")],
      [["doc", "i"], ["i", "x"]],
    );

    expect(extractionsIn(graph)).toEqual([]);
  });

  it("ignores an invocation node that happens to carry the transformation", () => {
    const graph = g(
      [{ ...inv("i"), transformation: TEXT_EXTRACTION_TRANSFORMATION }, blob("doc")],
      [["doc", "i"]],
    );

    expect(extractionsIn(graph)).toEqual([]);
  });

  it("follows edges, not node order: an unrelated blob listed first is not the document", () => {
    const graph = g(
      [blob("other"), extraction("x"), inv("i"), blob("doc")],
      [["doc", "i"], ["i", "x"]],
    );

    expect(extractionsIn(graph)).toEqual([{ extractionId: "x", documentId: "doc" }]);
  });

  it("does not take a blob that feeds a different invocation", () => {
    const graph = g(
      [extraction("x"), inv("i"), inv("j"), blob("doc"), blob("elsewhere")],
      [["doc", "i"], ["i", "x"], ["elsewhere", "j"]],
    );

    expect(extractionsIn(graph)).toEqual([{ extractionId: "x", documentId: "doc" }]);
  });

  it("leaves out an extraction with no blob input", () => {
    const graph = g(
      [extraction("x"), inv("i"), ds("table")],
      [["table", "i"], ["i", "x"]],
    );

    expect(extractionsIn(graph)).toEqual([]);
  });

  it("leaves out an extraction that read several blobs", () => {
    const graph = g(
      [extraction("x"), inv("i"), blob("a"), blob("b")],
      [["a", "i"], ["b", "i"], ["i", "x"]],
    );

    expect(extractionsIn(graph)).toEqual([]);
  });

  it("counts one blob once even if it is wired twice", () => {
    const graph = g(
      [extraction("x"), inv("i"), blob("doc")],
      [["doc", "i"], ["doc", "i"], ["i", "x"]],
    );

    expect(extractionsIn(graph)).toEqual([{ extractionId: "x", documentId: "doc" }]);
  });

  it("finds each extraction of a join of two documents", () => {
    const graph = g(
      [ds("t"), extraction("x1"), inv("i1"), blob("d1"), extraction("x2"), inv("i2"), blob("d2")],
      [["d1", "i1"], ["i1", "x1"], ["d2", "i2"], ["i2", "x2"]],
    );

    expect(extractionsIn(graph)).toEqual([
      { extractionId: "x1", documentId: "d1" },
      { extractionId: "x2", documentId: "d2" },
    ]);
  });
});

describe("chooseExtraction", () => {
  const a = { extractionId: "x1", documentId: "d1" };
  const b = { extractionId: "x2", documentId: "d2" };

  it("takes the only extraction, whatever the rows say", () => {
    expect(chooseExtraction([a])).toBe(a);
    expect(chooseExtraction([a], ["d2"])).toBe(a);
  });

  it("is null with no extraction", () => {
    expect(chooseExtraction([], ["d1"])).toBeNull();
  });

  it("settles several extractions by the one document the rows name", () => {
    expect(chooseExtraction([a, b], ["d2"])).toBe(b);
  });

  it("refuses to guess when the rows name none, several, or an unknown document", () => {
    expect(chooseExtraction([a, b])).toBeNull();
    expect(chooseExtraction([a, b], ["d1", "d2"])).toBeNull();
    expect(chooseExtraction([a, b], ["d9"])).toBeNull();
  });

  it("refuses when two extractions read the same document", () => {
    const twin = { extractionId: "x3", documentId: "d1" };
    expect(chooseExtraction([a, twin], ["d1"])).toBeNull();
  });
});
